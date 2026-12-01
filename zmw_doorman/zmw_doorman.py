"""Doorbell event handler and notification service."""
import time
import os
import pathlib
from datetime import datetime, timedelta

from apscheduler.jobstores.base import JobLookupError
from flask import jsonify

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger

from door_chimes import DoorChimes
from door_open_scene import DoorOpenScene
from door_snaps import DoorSnaps
from door_stats import DoorStats
from visitor_notifier import VisitorNotifier

log = build_logger("ZmwDoorman")

class ZmwDoorman(ZmwMqttService):
    """Doorbell service handling visitor detection, notifications and door-open night scenes"""

    def __init__(self, cfg, www, sched):
        super().__init__(cfg, "zmw_doorman", scheduler=sched,
                         svc_deps=['ZmwContactmon', 'ZmwReolinkCams', 'ZmwSpeakerAnnounce', 'ZmwSms',
                                   'ZmwUnifiClientmon', 'ZmwVisitorDetect'])
        self._cfg = cfg
        self._sched = sched
        # Ensure required config keys exist
        _ = self._cfg["doorbell_contact_sensor"]
        _ = self._cfg["doorbell_cam_alias"]
        _ = self._cfg["relay_raw_cam_events"]

        self._presence_correlation_window = cfg.get('presence_correlation_window_secs', 60)
        self._last_user_arrived = {}   # {user: timestamp}
        self._last_door_open = None    # timestamp or None

        self._door_open_scene = DoorOpenScene(cfg, self, sched)
        self._door_stats = DoorStats(sched)
        self._door_snaps = DoorSnaps(cfg, self._door_stats, self.message_svc)

        # Set if ZmwReolinkCams doesn't know about our doorbell_cam_alias
        self._doorbell_cam_error = None
        self._last_motion_detected_time = 0

        # Forward ZmwVisitorDetect's events over SMS, instead of the raw camera events. They should be less noisy and
        # with some luck contain face identification.
        self._visitor_notifier = VisitorNotifier(
            cfg, lambda path, text: self._send_sms(path, text, 'door_visitor'),
            self._schedule, lambda session_id, text: self._door_stats.record_visitor(text, session_id),
            send_new_visitor=lambda path, text: self._send_sms(path, text, 'door_new_visitor'))

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        www.serve_url('/get_cams_svc_url', self._get_cams_svc_url)
        www.serve_url('/get_contactmon_svc_url', self._get_contactmon_svc_url)
        www.serve_url('/get_visitor_detect_svc_url', self._get_visitor_detect_svc_url)
        www.serve_url('/stats', self._door_stats.get_stats)
        www.serve_url('/get_last_snap', self._door_snaps.get_last_snap)
        www.serve_url('/request_snap', self._door_snaps.request_from_www, methods=['PUT'])
        public_url_base = www.register_www_dir(www_path)

        # Chimes are served from our www dir, so this needs its public URL (routes take precedence over the www dir's,
        # in any order)
        self._door_chimes = DoorChimes(cfg, www_path, public_url_base, self.message_svc)
        www.serve_url('/chimes_state', self._door_chimes.get_state)
        www.serve_url('/skip_chimes', self._door_chimes.skip, methods=['PUT'])
        www.serve_url('/enable_chimes', self._door_chimes.enable, methods=['PUT'])

    def get_mqtt_description(self):
        return {
            "description": "Door+doorbell manager. Orchestrates door events from a Reolink camera and contact sensor. "\
                           "Plays the doorbell and door open chimes, sends photos over SMS (visitors at the "\
                           "door, with their face when ZmwVisitorDetect has one), manages door-open lights scene",
            "meta": self.get_service_meta(),
            # MQTT data flow; feeds the map in the top-level README (scripts/build_mqtt_map.py).
            # Reads: doorbell/motion/snap events, contact reports, SMS commands, people/faces at the door.
            "reads_mqtt_topic": ["zmw_reolink_cams", "zmw_contactmon", "zmw_sms", "zmw_visitor_detect"],
            # Writes: requests snaps/state, then pushes SMS notifications out.
            "writes_mqtt_topic": ["zmw_reolink_cams", "zmw_contactmon",
                                  "zmw_speaker_announce", "zmw_sms"],
            "commands": {
                "get_stats": {
                    "description": "List of events: doorbell presses, motion, door open, visitors notified. Response on get_stats_reply",
                    "params": {}
                },
                "skip_chimes": {
                    "description": "Temporarily disable/silence/mute the front door's chimes (and, relayed to "
                                   "ZmwContactmon, other contact sensors' chimes). Doorbell rings still play",
                    "params": {"timeout?": "Seconds to skip chimes (5 to 600; out of range values are clamped), "
                                           "defaults to chime_skip_secs"}
                },
                "enable_chimes": {
                    "description": "Re-enable chimes immediately",
                    "params": {}
                },
                "get_chimes_state": {
                    "description": "Are the door chimes being skipped (muted). Response on get_chimes_state_reply",
                    "params": {}
                },
                "get_mqtt_description": {
                    "description": "Service description",
                    "params": {}
                },
            },
            "announcements": {
                "on_doorbell_ring": {
                    "description": "Doorbell button pressed, sent at once; on_doorbell_pressed follows with a snapshot",
                    "payload": {"rtsp_urls": "Stream name (main, sub) -> RTSP URL with credentials; "
                                             "empty if the camera didn't report any"}
                },
                "on_doorbell_pressed": {
                    "description": "Doorbell button pressed, with a snapshot",
                    "payload": {"snap_path?": "Path to camera snapshot"}
                },
                "on_motion_detected": {
                    "description": "Motion detected by door camera",
                    "payload": {"snap_path?": "Path to camera snapshot"}
                },
                "on_motion_cleared": {
                    "description": "No motion at door (vacancy reported or timeout)",
                    "payload": {}
                },
                "on_door_opened": {
                    "description": "Door contact sensor reports open",
                    "payload": {}
                },
                "on_door_closed": {
                    "description": "Door contact sensor reports closed",
                    "payload": {}
                },
                "get_stats_reply": {
                    "description": "Door stats",
                    "payload": {"doorbell_press_count_today": "int", "motion_detection_count_today": "int",
                                "visitor_count_today": "int",
                                "last_snap": "filename or null", "last_snap_time": "epoch or null",
                                "history": "list of event records", "motion_in_progress": "bool",
                                "door_open_in_progress": "bool"}
                },
                "get_chimes_state_reply": {
                    "description": "Chimes state",
                    "payload": {"skipping_chimes": "bool",
                                "skipping_chimes_timeout_secs": "Seconds until chimes play again, or null"}
                },
                "get_mqtt_description_reply": {
                    "description": "Service interface",
                    "payload": {"commands": "...", "announcements": "..."}
                },
            }
        }

    def on_service_received_message(self, subtopic, payload):
        # Ignore self-echo on reply topics and own announcements
        if subtopic.endswith('_reply'):
            return
        if subtopic.startswith('on_'):
            return

        match subtopic:
            case "get_stats":
                self.publish_own_svc_message("get_stats_reply",
                    self._door_stats.get_stats())
            case "skip_chimes":
                self._door_chimes.skip((payload or {}).get('timeout'), 'MQTT')
            case "enable_chimes":
                self._door_chimes.enable('MQTT')
            case "get_chimes_state":
                self.publish_own_svc_message("get_chimes_state_reply", self._door_chimes.get_state())
            case "get_mqtt_description":
                self.publish_own_svc_message("get_mqtt_description_reply",
                    self.get_mqtt_description())
            case _:
                log.error("Ignoring unknown MQTT command '%s'", subtopic)

    def _get_cams_svc_url(self):
        url = self.get_known_services().get("ZmwReolinkCams", {}).get("www")
        return jsonify({"url": url})

    def _get_contactmon_svc_url(self):
        url = self.get_known_services().get("ZmwContactmon", {}).get("www")
        return jsonify({"url": url})

    def _get_visitor_detect_svc_url(self):
        url = self.get_known_services().get("ZmwVisitorDetect", {}).get("www")
        return jsonify({"url": url})

    def get_service_alerts(self):
        alerts = [self._doorbell_cam_error] if self._doorbell_cam_error else []
        return alerts + self._door_chimes.get_alerts()

    def on_service_came_up(self, service_name):
        if service_name == "ZmwSms":
            self._door_snaps.register_sms_command()
        if service_name == "ZmwReolinkCams":
            # Check our cam exists. Delay the request: our subscription to the service may not be ready yet,
            # so asking right away could lose the reply.
            self._sched.add_job(lambda: self.message_svc("ZmwReolinkCams", "ls_cams", {}),
                                trigger='date', run_date=datetime.now() + timedelta(seconds=3))

    def _check_doorbell_cam_exists(self, cams):
        alias = self._cfg["doorbell_cam_alias"]
        cam = next((c for c in cams if c.get("cam_alias") == alias), None)
        if cam is None:
            known = ', '.join(c.get("cam_alias", "?") for c in cams)
            self._doorbell_cam_error = (f"doorbell_cam_alias '{alias}' is not a camera in ZmwReolinkCams "
                                        f"(known cams: {known or 'none'})")
            log.error(self._doorbell_cam_error)
            return
        self._doorbell_cam_error = None
        if cam.get("online"):
            log.info("Doorbell cam '%s' found in ZmwReolinkCams", alias)
        else:
            log.warning("Doorbell cam '%s' found in ZmwReolinkCams, but it's offline", alias)

    def on_dep_published_message(self, svc_name, subtopic, msg):
        match svc_name:
            case 'ZmwContactmon':
                if not subtopic.startswith("publish_state_reply"):
                    self.on_contact_report(subtopic, msg)
            case 'ZmwSpeakerAnnounce':
                pass
            case 'ZmwSms':
                if subtopic.startswith("on_command/"):
                    self._door_snaps.on_sms_cmd(subtopic[len("on_command/"):], msg)
            case 'ZmwReolinkCams':
                if subtopic == "ls_cams_reply":
                    self._check_doorbell_cam_exists(msg)
                    return
                if subtopic == "ls_cams":
                    # Our own request, echoed back
                    return
                if msg.get("cam_alias") != self._cfg["doorbell_cam_alias"]:
                    # Service announced event for camera we don't monitor, ignore
                    return
                match subtopic:
                    case "on_snap_ready":
                        self._door_snaps.on_snap_ready(msg)
                    case "on_doorbell_ring":
                        self.on_doorbell_ring(msg)
                    case "on_doorbell_ring_has_snapshot":
                        self.on_doorbell_ring_has_snapshot(msg)
                    case "on_motion_detected":
                        self.on_door_motion_detected(msg)
                    case "on_motion_cleared":
                        self.on_door_motion_cleared()
                    case "on_motion_timeout":
                        self.on_door_motion_timeout()
                    case _:
                        pass
            case 'ZmwUnifiClientmon':
                if subtopic == "user_home":
                    self._on_user_home(msg)
                elif subtopic == "user_away":
                    self._on_user_away(msg)
            case 'ZmwVisitorDetect':
                if isinstance(msg, dict) and msg.get("cam_alias") == self._cfg["doorbell_cam_alias"]:
                    self._visitor_notifier.on_visitor_event(subtopic, msg)
            case _:
                log.error("Received unexpected message from service %s/%s: %s", svc_name, subtopic, msg)

    def on_contact_report(self, msg_topic, msg):
        if self._cfg["doorbell_contact_sensor"] in msg_topic:
            if msg["entering_non_normal"] == True:
                self._door_chimes.play_door_open()
                self._door_open_scene.maybe_start()
                self._door_stats.record_door_open()
                self.publish_own_svc_message("on_door_opened", {})
                self._correlate_door_open()
            else:
                self._door_stats.record_door_close()
                self.publish_own_svc_message("on_door_closed", {})

    def _on_user_home(self, msg):
        user = msg.get("user", None)
        if not user:
            return
        now = time.time()
        self._last_user_arrived[user] = now
        door_opened_recently = now - (self._last_door_open or 0) <= self._presence_correlation_window
        if door_opened_recently:
            log.info("%s is back and was quick to open the door", user)
            self._last_door_open = None
            self._last_user_arrived.pop(user, None)
            self.message_svc("ZmwSpeakerAnnounce", "tts", {"msg": f"Welcome back, {user}", "lang": "en"})
        else:
            log.info("%s arrived home (device: %s)", user, msg.get("device_hostname", "?"))

    def _on_user_away(self, msg):
        user = msg.get("user", "unknown")
        self._last_user_arrived.pop(user, None)
        log.info("%s left home (device: %s)", user, msg.get("device_hostname", "?"))

    def _correlate_door_open(self):
        now = time.time()
        self._last_door_open = now
        for user, arrived_t in list(self._last_user_arrived.items()):
            if now - arrived_t <= self._presence_correlation_window:
                log.info("%s is back home", user)
                self._last_user_arrived.pop(user, None)
                self._last_door_open = None
                return

    def on_doorbell_ring(self, msg):
        """Handle the doorbell press as soon as it happens, before the camera has a snapshot."""
        self._door_chimes.play_doorbell_ring()

        # The streams are passed on so that viewers (eg homeboards) can show the door without depending on the
        # camera service
        self.publish_own_svc_message("on_doorbell_ring", {"rtsp_urls": msg.get('rtsp_urls') or {}})

    def on_doorbell_ring_has_snapshot(self, msg):
        """Handle doorbell button press event, once the camera has a snapshot of it."""
        snap_path = msg.get('snap_path')
        self._door_stats.record_doorbell_press(snap_path)

        # Announce over own MQTT topic
        self.publish_own_svc_message("on_doorbell_pressed", {"snap_path": snap_path})

        if snap_path is None:
            log.warning("Doorbell button pressed but no snap available")
        else:
            log.info("Send visitor snap from doorbell camera")
            self._send_sms(snap_path, "RING!", 'doorbell')

    def on_door_motion_detected(self, msg):
        """Handle door motion detection event."""
        # Update history and stats (unconditionally, as this doesn't spam messages, the user needs to ask for it)
        snap_path = msg.get('path_to_img')
        self._door_open_scene.pet_timer()
        self._door_stats.record_motion_start(snap_path)

        # Announce over own MQTT topic (before rate limiting, so subscribers always see it)
        self.publish_own_svc_message("on_motion_detected", {"snap_path": snap_path})

        if snap_path:
            self._door_stats.record_snap(snap_path)

        if not self._cfg["relay_raw_cam_events"]:
            # People at the door are sent by the visitor notifier
            return

        # Rate limit (update last motion time unconditionally, so that we extend the rate limit if messages
        # keep spamming)
        dt = time.time() - self._last_motion_detected_time
        self._last_motion_detected_time = time.time()
        if dt < 120:
            log.debug("Motion detected but rate limited (last event %.1fs ago)", dt)
            return

        if snap_path is None:
            log.warning("Door reports motion, but there's no snap to send over SMS")
            return
        log.info("Door reports motion! Sending snap over SMS")
        self._send_sms(snap_path, "Motion detected", 'door_motion')

    def on_door_motion_cleared(self):
        """Handle door motion cleared event."""
        log.info("Door reports motion event cleared")
        self._door_stats.record_motion_end()
        self.publish_own_svc_message("on_motion_cleared", {})

    def on_door_motion_timeout(self):
        """Handle door motion timeout event."""
        log.warning("Motion event timedout, no vacancy reported")
        self._door_stats.record_motion_end()
        self.publish_own_svc_message("on_motion_cleared", {})

    def _send_sms(self, path, text, reason):
        """A photo with a caption, or only the text if there's no photo."""
        payload = {'msg': text, 'msg_source': 'zmw_doorman', 'msg_reason': reason}
        if path:
            self.message_svc("ZmwSms", "send_photo", {**payload, 'path': path})
        else:
            self.message_svc("ZmwSms", "send_text", payload)

    def _schedule(self, delay_secs, callback):
        """Runs callback in delay_secs; returns a function that cancels it."""
        job = self._sched.add_job(callback, trigger='date', run_date=datetime.now() + timedelta(seconds=delay_secs))

        def cancel():
            try:
                job.remove()
            except JobLookupError:
                # Already ran
                pass
        return cancel

service_runner(ZmwDoorman)
