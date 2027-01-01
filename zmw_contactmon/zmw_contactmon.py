"""Contact sensor monitoring with timeout and curfew alerts."""

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger

from timeout_mon import TimeoutMonitor
from transition_executor import TransitionExecutor
from validate_config import validate_cfg_actions
from z2m_sensor_debouncer import Z2mContactSensorDebouncer

from werkzeug.exceptions import HTTPException

from datetime import datetime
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

        www.serve_url('/get_runtime_state', self.get_runtime_state)
        www.serve_url('/skip_chimes', self._exec.skip_chimes_with_timeout)
        www.serve_url('/skip_chimes_with_timeout/<duration_secs>', self._exec.skip_chimes_with_timeout)
        www.serve_url('/enable_chimes', self._exec.enable_chimes)
        www.serve_url('/test_curfew', self._curfew)

        self._z2m = Z2mContactSensorDebouncer(cfg, self,
                                              self._actions_on_sensor_change,
                                              self._on_sensor_change,
                                              self._sched)

    def get_service_alerts(self):
        timeouts = self._timeouts.get_monitoring_sensors()
        alerts = [f"{sensor}: {status}" for sensor, status in timeouts.items()]
        for sensor, state in sorted(self._z2m.get_sensors_state().items()):
            # Unconfigured sensors have no real normal_state, so their in_normal_state is meaningless
            if sensor in timeouts or sensor not in self._actions_on_sensor_change:
                continue
            if state.get('in_normal_state', True):
                continue
            mins = int((datetime.now() - state['changed']).total_seconds() / 60)
            alerts.append(f"{sensor} in non-normal state (contact={state['contact']}) for {mins} minutes")
        return alerts

    def on_service_received_message(self, subtopic, msg):
        """ MQTT callback """
        match subtopic:
            case "skip_chimes":
                try:
                    self._exec.skip_chimes_with_timeout(msg.get('timeout'))
                except HTTPException as ex:
                    log.warning("Ignoring invalid skip_chimes request %s: %s", msg, ex.description)
                    return
                self.publish_own_svc_message("skip_chimes_reply", self.get_runtime_state())
            case "enable_chimes":
                self._exec.enable_chimes()
                self.publish_own_svc_message("enable_chimes_reply", self.get_runtime_state())
            case "get_runtime_state":
                self.publish_own_svc_message("get_runtime_state_reply", self.get_runtime_state())
            case _:
                pass  # Ignore unknown subtopics and sensor echos

    def on_dep_published_message(self, svc_name, subtopic, msg):
        pass

    def get_runtime_state(self):
        return {
            'sensors': self._z2m.get_sensors_state(),
            'history': self._z2m.get_contact_history(),
            'skipping_chimes': self._exec.get_skipping_chimes(),
            'skipping_chimes_timeout_secs': self._exec.get_skipping_chimes_timeout_secs(),
            'sensor_names': sorted(self._actions_on_sensor_change.keys()),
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
