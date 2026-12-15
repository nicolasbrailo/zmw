"""Settings for the Portals running AstroDock, sent to them over their MQTT broker."""
import os
import pathlib

from zzmw_lib.logs import build_logger
from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService

from astrodock_broker import AstrodockBroker, device_summary
from config_doc import check_config, device_doc, device_status, overrides_table, validate_device_id

log = build_logger("ZmwAstrodockConfig")


class ZmwAstrodockConfig(ZmwMqttService):
    """Sends each AstroDock listed in config.json its settings (base, plus the device's own differences), and shows
    how each one is doing. The settings are only ever edited in config.json; the service restarts when it changes."""

    def __init__(self, cfg, www, _sched):
        super().__init__(cfg, svc_topic="zmw_astrodock_config", scheduler=_sched)
        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)

        base = cfg.get('base') or {}
        devices = cfg.get('devices') or {}
        self._warnings = check_config(base, devices)
        for warning in self._warnings:
            log.warning("config.json: %s", warning)
        self._base = base if isinstance(base, dict) else {}
        # Only the devices that can be sent anything
        self._overrides = {dev_id: over for dev_id, over in (devices if isinstance(devices, dict) else {}).items()
                           if validate_device_id(dev_id) is not None and isinstance(over, dict)}
        self._docs = {dev_id: device_doc(self._base, over) for dev_id, over in self._overrides.items()}

        self._broker = AstrodockBroker(cfg['homeboard']['mqtt_ip'], int(cfg['homeboard']['mqtt_port']), self._docs)
        self._broker.start()

        www.serve_url('/devices', self._devices)

    def stop(self):
        self._broker.stop()
        super().stop()

    def _devices(self):
        """Every AstroDock on the broker and every one in config.json, with how it stands."""
        seen = self._broker.devices()
        devices = []
        for dev_id in sorted(set(seen) | set(self._docs)):
            summary = device_summary(dev_id, seen.get(dev_id, {}))
            managed = dev_id in self._docs
            desired_rev = self._docs[dev_id]['rev'] if managed else None
            status, status_text = device_status(managed, desired_rev, summary['online'], summary['report'])
            devices.append({
                **summary,
                'managed': managed,
                'rev': desired_rev,
                'status': status,
                'status_text': status_text,
                'overrides': overrides_table(self._base, self._overrides[dev_id]) if managed else [],
            })
        return {
            'broker_connected': self._broker.is_connected(),
            'warnings': self._warnings,
            'devices': devices,
        }

    def get_runtime_state(self):
        return {'managed_devices': sorted(self._docs), 'config_warnings': self._warnings}

    def on_service_received_message(self, _subtopic, _payload):
        # Nothing to ask it over MQTT: the devices are its whole interface, and the UI reads /devices
        pass

    def on_dep_published_message(self, svc_name, subtopic, payload):
        log.error("Unexpected dep %s message %s %s", svc_name, subtopic, payload)


service_runner(ZmwAstrodockConfig)
