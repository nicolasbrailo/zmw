"""Doorbell event handler and notification service."""
import time
import os
import pathlib
from datetime import datetime, timedelta

from apscheduler.jobstores.base import JobLookupError
from flask import send_file, jsonify

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger
from zzmw_lib.path_allowlist import PathAllowlist

from door_open_scene import DoorOpenScene
from door_stats import DoorStats
from visitor_notifier import VisitorNotifier

log = build_logger("ZmwDoorman")

# Range for skipping chimes. ZmwContactmon's shortest skip is 5s too.
_CHIME_SKIP_MIN_SECS = 5
_CHIME_SKIP_MAX_SECS = 600

class ZmwDoorman(ZmwMqttService):
    """Doorbell service that handles button press events and motion detection."""

    def __init__(self, cfg, www, sched):
        super().__init__(cfg, "zmw_doorman", scheduler=sched,
                         svc_deps=['ZmwSpeakerAnnounce', 'ZmwSms',
                                   'ZmwReolinkCams', 'ZmwContactmon', 'ZmwUnifiClientmon', 'ZmwVisitorDetect'])
        self._cfg = cfg
        self._sched = sched
        # Ensure required config keys exist
        _ = self._cfg["doorbell_announce_volume"]
        _ = self._cfg["doorbell_announce_sound"]
        _ = self._cfg["doorbell_contact_sensor"]
        _ = self._cfg["doorbell_cam_alias"]
        _ = self._cfg["relay_raw_cam_events"]
        _ = self._cfg["door_chime_volume"]

        self._waiting_on_snap_request = None
        # msg_id of the SMS that requested the snap, to send the snap back as a reply to it
        self._snap_request_msg_id = None
        self._snap_request_timeout_secs = 5
        self._cmd_door_snap = 'door_snap'

        self._presence_correlation_window = cfg.get('presence_correlation_window_secs', 60)
        self._last_user_arrived = {}   # {user: timestamp}
        self._last_door_open = None    # timestamp or None

        self._door_open_scene = DoorOpenScene(cfg, self, sched)
        self._door_stats = DoorStats(sched)

        # Set if ZmwReolinkCams doesn't know about our doorbell_cam_alias
        self._doorbell_cam_error = None

        # Chimes are skipped until this time (epoch). We own the door's chimes; skips are relayed to ZmwContactmon, for
        # its other sensors. Doorbell rings are never skipped.
        self._chime_skip_secs = int(cfg['chime_skip_secs'])
        if not _CHIME_SKIP_MIN_SECS <= self._chime_skip_secs <= _CHIME_SKIP_MAX_SECS:
            raise ValueError(f"chime_skip_secs must be between {_CHIME_SKIP_MIN_SECS} and {_CHIME_SKIP_MAX_SECS} "
                             f"seconds, not {self._chime_skip_secs}")
        self._skip_chimes_until = 0
        self._last_motion_detected_time = 0

        # Forward ZmwVisitorDetect's events over SMS, instead of the raw camera events. They should be less noisy and
        # with some luck contain face identification.
        self._visitor_notifier = VisitorNotifier(
            cfg, lambda path, text: self._send_sms(path, text, 'door_visitor'),
            self._schedule, lambda session_id, text: self._door_stats.record_visitor(text, session_id),
            send_new_visitor=lambda path, text: self._send_sms(path, text, 'door_new_visitor'))

        # Snap paths come over MQTT, and we serve files from their dir: only accept those in allowed_paths
        self._snaps_allowlist = PathAllowlist(cfg, "snapshots")

        # Initialize snap directory from persisted last snap path
        last_snap_path = self._allowed_snap(self._door_stats.get_last_snap_path())
        if last_snap_path:
            self._snap_directory = os.path.dirname(last_snap_path)
            log.info("Restored snap directory from persisted state: %s", self._snap_directory)
        else:
            self._snap_directory = None

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        www.serve_url('/get_cams_svc_url', self._get_cams_svc_url)
        www.serve_url('/get_contactmon_svc_url', self._get_contactmon_svc_url)
        www.serve_url('/get_visitor_detect_svc_url', self._get_visitor_detect_svc_url)
        www.serve_url('/chimes_state', self._get_chimes_state)
        www.serve_url('/stats', self._door_stats.get_stats)
        www.serve_url('/get_snap/<filename>', self._get_snap)
        www.serve_url('/request_snap', self._request_snap, methods=['PUT'])
        www.serve_url('/skip_chimes', self._www_skip_chimes, methods=['PUT'])
        www.serve_url('/enable_chimes', self._www_enable_chimes, methods=['PUT'])
        self._public_url_base = www.register_www_dir(www_path)

        # The door's chime (ZmwContactmon doesn't play it: its config has no sound for this sensor). Only on open: the
        # door closes a few seconds later, that's not worth a sound.
        self._door_open_chime_url = self._chime_url(www_path, 'door_open_chime')

    def _chime_url(self, www_path, cfg_key):
        """A chime's public URL: cfg_key is null (no chime), a path in our www dir (eg /chime.mp3) or a full URL"""
        path = self._cfg[cfg_key]
        if path is None or not path.startswith('/'):
            return path
        if not os.path.isfile(os.path.join(www_path, '.' + path)):
            raise ValueError(f"{cfg_key} '{path}' is not a file in {www_path}")
        return self._public_url_base + path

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
                                   "ZmwContactmon, other contact sensors' chimes). Doorbell rings still play. "
                                   "Response on chimes_state_reply",
                    "params": {"timeout?": "Seconds to skip chimes (5 to 600; out of range values are clamped), "
                                           "defaults to chime_skip_secs"}
                },
                "enable_chimes": {
                    "description": "Re-enable chimes immediately. Response on chimes_state_reply",
                    "params": {}
                },
                "get_chimes_state": {
                    "description": "Are chimes being skipped. Response on chimes_state_reply",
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
                "chimes_state_reply": {
                    "description": "Chimes state, after skip_chimes, enable_chimes or get_chimes_state",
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
                timeout = (payload or {}).get('timeout') or self._chime_skip_secs
                try:
                    timeout = int(timeout)
                except (ValueError, TypeError):
                    log.error("Ignoring skip_chimes request with invalid timeout '%s'", timeout)
                    return
                self._skip_chimes(timeout, 'MQTT')
                self.publish_own_svc_message("chimes_state_reply", self._chimes_state())
            case "enable_chimes":
                self._enable_chimes('MQTT')
                self.publish_own_svc_message("chimes_state_reply", self._chimes_state())
            case "get_chimes_state":
                self.publish_own_svc_message("chimes_state_reply", self._chimes_state())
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

    def _skip_chimes_remaining_secs(self):
        return max(self._skip_chimes_until - time.time(), 0)

    def _chimes_state(self):
        remaining = self._skip_chimes_remaining_secs()
        return {'skipping_chimes': remaining > 0,
                'skipping_chimes_timeout_secs': remaining or None}

    def _get_chimes_state(self):
        return jsonify(self._chimes_state())

    def _skip_chimes(self, secs, source):
        clamped = min(max(secs, _CHIME_SKIP_MIN_SECS), _CHIME_SKIP_MAX_SECS)
        if clamped != secs:
            # Still skip: the requester wanted silence, ignoring the request would chime anyway
            log.error("Request (%s) to skip chimes for %d seconds is out of range [%d, %d], skipping for %d seconds",
                      source, secs, _CHIME_SKIP_MIN_SECS, _CHIME_SKIP_MAX_SECS, clamped)
        log.info("Skipping chimes for %ds, requested via %s", clamped, source)
        self._skip_chimes_until = time.time() + clamped
        self.message_svc("ZmwContactmon", "skip_chimes", {'timeout': clamped})

    def _enable_chimes(self, source):
        log.info("Re-enabling chimes, requested via %s", source)
        self._skip_chimes_until = 0
        self.message_svc("ZmwContactmon", "enable_chimes", {})

    def _www_skip_chimes(self):
        self._skip_chimes(self._chime_skip_secs, 'web UI')
        return self._get_chimes_state()

    def _www_enable_chimes(self):
        self._enable_chimes('web UI')
        return self._get_chimes_state()

    def _play_door_open_chime(self):
        url = self._door_open_chime_url
        if url is None:
            return
        if self._skip_chimes_remaining_secs() > 0:
            log.info("Skipping chimes, not playing door open chime")
            return
        log.info("Door open, playing chime '%s'", url)
        self.message_svc("ZmwSpeakerAnnounce", "play_asset", {'vol': self._cfg["door_chime_volume"],
                                                              'public_www': url})

    def get_service_alerts(self):
        alerts = [self._doorbell_cam_error] if self._doorbell_cam_error else []
        if self._skip_chimes_remaining_secs() > 0:
            # The dashboard polls alerts every 30s: a countdown would be stale, the end time isn't
            until = datetime.fromtimestamp(self._skip_chimes_until).strftime('%H:%M:%S')
            alerts.append(f"Skipping door chimes until {until}")
        return alerts

    def on_service_came_up(self, service_name):
        if service_name == "ZmwSms":
            self.message_svc("ZmwSms", "register_command",
                             {'cmd': self._cmd_door_snap,
                              'descr': 'Take and send a doorbell cam picture'})
        if service_name == "ZmwReolinkCams":
            # Check our cam exists. Delay the request: our subscription to the service may not be ready yet,
            # so asking right away could lose the reply.
            self._sched.add_job(lambda: self.message_svc("ZmwReolinkCams", "ls_cams", {}),
                                trigger='date', run_date=datetime.now() + timedelta(seconds=3))
        if service_name == "ZmwContactmon":
            # Contactmon restarted while we were skipping chimes: it lost the skip. Its shortest skip is 5s, so the
            # last few seconds aren't worth relaying.
            remaining = int(self._skip_chimes_remaining_secs())
            if remaining >= _CHIME_SKIP_MIN_SECS:
                self.message_svc("ZmwContactmon", "skip_chimes", {'timeout': remaining})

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
                    self.on_sms_cmd(subtopic[len("on_command/"):], msg)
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
                        self.on_snap_ready(msg)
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
                self._play_door_open_chime()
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

    def on_sms_cmd(self, cmd, msg):
        """Handle SMS commands."""
        if cmd == self._cmd_door_snap:
            log.info("User requested doorbell snap over SMS, requesting snap from camera")
            if self._waiting_on_snap_request is not None:
                log.warning(
                    "A snap request is in progress. Requesting new snap. "
                    "First snap to arrive will be sent, others will be ignored."
                )
            self._waiting_on_snap_request = time.time()
            self._snap_request_msg_id = msg.get('msg_id')
            self.message_svc("ZmwReolinkCams", "snap", {"cam_alias": self._cfg["doorbell_cam_alias"]})

    def _allowed_snap(self, snap_path):
        """snap_path if it's in allowed_paths, None if not (logged by the allowlist) or if there is no snap"""
        if snap_path is None:
            return None
        return snap_path if self._snaps_allowlist.check(snap_path) else None

    def on_snap_ready(self, msg):
        """Handle camera snap ready event."""
        if 'snap_path' not in msg:
            log.error("Bad message format for snap_ready, missing path. Message: %s", msg)
            return
        snap_path = self._allowed_snap(msg['snap_path'])
        if snap_path is None:
            return
        self._update_snap_directory(snap_path)
        self._door_stats.record_snap(snap_path)

        if self._waiting_on_snap_request is None:
            log.debug("Received snap_ready command but it wasn't an SMS request, will not send over msg")
            return

        snap_rq_t = time.time() - self._waiting_on_snap_request
        if snap_rq_t >= self._snap_request_timeout_secs:
            log.warning(
                "Snap was requested %d seconds ago, ignoring (max timeout %d)",
                snap_rq_t, self._snap_request_timeout_secs
            )
            self._waiting_on_snap_request = None
            return

        log.info("Received camera snap, sending over SMS")
        self.message_svc("ZmwSms", "send_photo", {
            'path': snap_path, 'msg_source': 'zmw_doorman', 'msg_reason': 'door_snap',
            'in_reply_to': self._snap_request_msg_id})
        self._waiting_on_snap_request = None

    def on_doorbell_ring(self, msg):
        """Handle the doorbell press as soon as it happens, before the camera has a snapshot."""
        url = self._public_url_base + self._cfg["doorbell_announce_sound"]
        log.info("Doorbell reports button pressed, announce '%s' over speakers", url)
        self.message_svc("ZmwSpeakerAnnounce", "play_asset", {
                            'vol': self._cfg.get("doorbell_announce_volume", "default"),
                            'public_www': url})

        # The streams are passed on so that viewers (eg homeboards) can show the door without depending on the
        # camera service
        self.publish_own_svc_message("on_doorbell_ring", {"rtsp_urls": msg.get('rtsp_urls') or {}})

    def on_doorbell_ring_has_snapshot(self, msg):
        """Handle doorbell button press event, once the camera has a snapshot of it."""
        snap_path = self._allowed_snap(msg.get('snap_path'))
        self._update_snap_directory(snap_path)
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
        snap_path = self._allowed_snap(msg.get('path_to_img'))
        self._door_open_scene.pet_timer()
        self._door_stats.record_motion_start(snap_path)
        self._update_snap_directory(snap_path)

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

    def _update_snap_directory(self, snap_path):
        """Update the snap directory from a full snap path. Follows the latest snap, in case the cam's
        snap directory changed (eg the cam was renamed) since the directory was restored from persisted state."""
        if snap_path is None:
            return
        snap_directory = os.path.dirname(snap_path)
        if snap_directory != self._snap_directory:
            self._snap_directory = snap_directory
            log.info("Snap directory discovered: %s", self._snap_directory)

    def _get_snap(self, filename):
        """Serve a snap file by filename."""
        if self._snap_directory is None:
            return jsonify({'error': 'No snap directory available yet'}), 503

        # Prevent path traversal attacks
        if '/' in filename or '\\' in filename or '..' in filename:
            return jsonify({'error': 'Invalid filename'}), 400

        snap_path = self._snaps_allowlist.check(os.path.join(self._snap_directory, filename))
        if snap_path is None or not os.path.isfile(snap_path):
            return jsonify({'error': 'Snap not found'}), 404

        return send_file(snap_path, mimetype='image/jpeg')

    def _request_snap(self):
        log.info("User requested new snap via web UI")
        self.message_svc("ZmwReolinkCams", "snap", {"cam_alias": self._cfg["doorbell_cam_alias"]})
        return jsonify({'status': 'ok'})

service_runner(ZmwDoorman)
