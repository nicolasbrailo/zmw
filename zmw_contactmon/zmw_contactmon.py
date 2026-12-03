"""Contact sensor monitoring with timeout and curfew alerts."""

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger

from timeout_mon import TimeoutMonitor
from transition_executor import TransitionExecutor
from validate_config import validate_cfg_actions
from z2m_sensor_debouncer import Z2mContactSensorDebouncer

from werkzeug.exceptions import HTTPException

import os
import pathlib

log = build_logger("ZmwContactmon")

class ZmwContactmon(ZmwMqttService):
    """
    Monitors Z2M contact sensors and executes configured actions (notifications,
    announcements) when sensors change state, timeout, or violate curfew.
    """
    def __init__(self, cfg, www, sched):
        super().__init__(cfg, svc_topic='zmw_contactmon', scheduler=sched,
                         svc_deps=['ZmwSpeakerAnnounce', 'ZmwSms'])

        self._sched = sched

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)

        # Last action: connect to z2m once everything is setup
        self._actions_on_sensor_change = validate_cfg_actions(www_path, self._public_url_base, cfg)
        self._exec = TransitionExecutor(cfg, self._sched, self, self._actions_on_sensor_change)
        self._timeouts = TimeoutMonitor(self._sched, self._exec, self._actions_on_sensor_change)

        # Set up curfew monitor
        if 'curfew_hour' in cfg:
            curfew_time = cfg['curfew_hour'].split(':')
            self._sched.add_job(self._curfew, 'cron', hour=int(curfew_time[0]), minute=int(curfew_time[1]))
            log.info("Curfew check scheduled daily at %s", cfg['curfew_hour'])

        www.serve_url('/get_runtime_state', self._get_runtime_state)
        www.serve_url('/skip_chimes', self._exec.skip_chimes_with_timeout)
        www.serve_url('/skip_chimes_with_timeout/<duration_secs>', self._exec.skip_chimes_with_timeout)
        www.serve_url('/enable_chimes', self._exec.enable_chimes)
        www.serve_url('/test_curfew', self._curfew)

        self._z2m = Z2mContactSensorDebouncer(cfg, self,
                                              self._actions_on_sensor_change,
                                              self._on_sensor_change,
                                              self._sched)

    def get_service_alerts(self):
        alerts = []
        for sensor, status in self._timeouts.get_monitoring_sensors().items():
            alerts.append(f"{sensor}: {status}")
        return alerts

    def _build_llm_context_extra(self):
        names = list(self._actions_on_sensor_change.keys())
        if not names:
            return ''
        return "Sensors: " + ', '.join(names)

    def get_mqtt_description(self):
        return {
                "description": "Monitors Zigbee contact sensors (doors, windows). Actions on state change, timeouts, or curfew. "\
                               "Actions: SMS notifications, speaker announcements. Actions can be suppressed.",
            "meta": self.get_service_meta(),
            # MQTT data flow; feeds the map in the top-level README (scripts/build_mqtt_map.py).
            # Reads: contact sensor state only (on_dep_published_message ignores deps).
            "reads_mqtt_topic": ["zigbee2mqtt"],
            # Writes: transition actions push announcements/messages out.
            "writes_mqtt_topic": ["zmw_speaker_announce", "zmw_sms"],
            "sensors": [
                {"name": name, "normal_state": acts["normal_state"]}
                for name, acts in self._actions_on_sensor_change.items()
            ],
            "llm_context_extra": self._build_llm_context_extra(),
            "commands": {
                "skip_chimes": {
                    "description": "Temporarily disable/silence/mute this service's contact sensor chimes. Some "
                                   "doors' chimes may be played by another service (eg ZmwDoorman's front door): "
                                   "use that service's skip_chimes, which also relays to this one. Response on "
                                   "skip_chimes_reply",
                    "params": {"timeout?": "Seconds to skip chimes (clamped to 5..chime_skip_max_secs)"}
                },
                "enable_chimes": {
                    "description": "Re-enable chimes immediately. Response on enable_chimes_reply",
                    "params": {}
                },
                "get_runtime_state": {
                    "description": "Get open/closed state of monitored contact sensors. Response on get_runtime_state_reply",
                    "params": {}
                },
                "get_mqtt_description": {
                    "description": "Service description",
                    "params": {}
                },
            },
            "announcements": {
                "get_runtime_state_reply": {
                    "description": "Service state",
                    "payload": {
                        "sensors": "Dict of sensor_name -> {in_normal_state, contact, ...}",
                        "history": "Recent contact state changes",
                        "skipping_chimes": "true if chimes currently suppressed",
                        "skipping_chimes_timeout_secs?": "Seconds until chimes re-enable"
                    }
                },
                "skip_chimes_reply": {
                    "description": "Chimes are now skipped. Service state, same as get_runtime_state_reply",
                    "payload": "(see get_runtime_state_reply)"
                },
                "enable_chimes_reply": {
                    "description": "Chimes are now enabled. Service state, same as get_runtime_state_reply",
                    "payload": "(see get_runtime_state_reply)"
                },
                "<sensor_name>/contact": {
                    "description": "Published when a contact sensor changes state",
                    "payload": {
                        "sensor": "Name",
                        "contact": "Contact state",
                        "prev_contact": "Previous contact state",
                        "entering_non_normal": "True if entering non-default state (eg true if a door is open)"
                    }
                },
                "get_mqtt_description_reply": {
                    "description": "Service definition",
                    "payload": "(this object)"
                },
            }
        }

    def on_service_received_message(self, subtopic, msg):
        """ MQTT callback """
        if subtopic.endswith('_reply'):
            return
        match subtopic:
            case "skip_chimes":
                try:
                    self._exec.skip_chimes_with_timeout(msg.get('timeout'))
                except HTTPException as ex:
                    log.warning("Ignoring invalid skip_chimes request %s: %s", msg, ex.description)
                    return
                self.publish_own_svc_message("skip_chimes_reply", self._get_runtime_state())
            case "enable_chimes":
                self._exec.enable_chimes()
                self.publish_own_svc_message("enable_chimes_reply", self._get_runtime_state())
            case "get_runtime_state":
                self.publish_own_svc_message("get_runtime_state_reply", self._get_runtime_state())
            case "get_mqtt_description":
                self.publish_own_svc_message("get_mqtt_description_reply", self.get_mqtt_description())
            case _:
                pass  # Ignore unknown subtopics and sensor echos

    def on_dep_published_message(self, svc_name, subtopic, msg):
        pass

    def _get_runtime_state(self):
        return {
            'sensors': self._z2m.get_sensors_state(),
            'history': self._z2m.get_contact_history(),
            'skipping_chimes': self._exec.get_skipping_chimes(),
            'skipping_chimes_timeout_secs': self._exec.get_skipping_chimes_timeout_secs(),
        }

    def _on_sensor_change(self, thing, contact, contact_action, prev_contact_state, entering_non_normal):
        log.info("Sensor %s transitions from %s to %s. Will execute '%s' actions",
                 thing.name, prev_contact_state, contact, contact_action)
        self._exec.on_transition(thing.name, contact_action)
        self._timeouts.notify_change(thing, entering_non_normal)

        self.publish_own_svc_message(f"{thing.name}/contact", {
                "sensor": thing.name,
                "contact": contact,
                "prev_contact": prev_contact_state,
                "entering_non_normal": entering_non_normal,
        })

    def _curfew(self):
        log.info("Running curfew check")
        sensors = self._z2m.get_sensors_state()
        for sensor_name, sensor_state in sensors.items():
            if not sensor_state.get('in_normal_state', True):
                log.info("Curfew: Sensor %s in non-normal state, triggering curfew action", sensor_name)
                self._exec.on_transition(sensor_name, 'curfew')

service_runner(ZmwContactmon)
