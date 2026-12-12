""" Local-only Roomba control, via roombapy (local MQTT on the robot, no cloud) """
import asyncio
import os
import pathlib
import threading

from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.mqtt_request_reply import MqttRequestReply
from zzmw_lib.logs import build_logger
from zzmw_lib.service_runner import service_runner

from roomba import Discovery, Roomba, get_discovery_mechanism
from mission_monitor import MissionMonitor
from run_history import RunHistory

log = build_logger("ZmwSucks")

# A robot that can't be reached for this long raises a service alert
_DISCONNECTED_ALERT_SECS = 30 * 60


class ZmwSucks(ZmwMqttService):
    """ ZmwService for a set of Roombas """
    def __init__(self, cfg, www, sched):
        roomba_cfgs = [r for r in cfg["roombas"] if not r.get("ignore", False)]
        svc_deps = ['ZmwSms']
        if any(get_discovery_mechanism(r) == "unifi" for r in roomba_cfgs):
            svc_deps.append('ZmwUnifiClientmon')
        super().__init__(cfg, "zmw_sucks", scheduler=sched, svc_deps=svc_deps)
        self._rr = MqttRequestReply(self.message_svc)

        # roombapy is asyncio only, run it in its own loop
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._loop_thread.start()
        discovery = Discovery()

        self._roombas = {}
        for dev_cfg in cfg["roombas"]:
            if dev_cfg.get("ignore", False):
                log.info("Ignoring %s, it's marked as ignored in config", dev_cfg.get("alias"))
                continue
            if dev_cfg["alias"] in self._roombas:
                raise ValueError(f"Duplicated Roomba alias '{dev_cfg['alias']}' in config")
            self._roombas[dev_cfg["alias"]] = Roomba(self._loop, discovery, dev_cfg, self._on_roomba_state_change,
                                                     self._find_ip_in_unifi)

        self._history = RunHistory(cfg.get("history_len", 20))
        self._monitor = MissionMonitor(sched, lambda: list(self._roombas.values()), self._send_sms,
                                       self._history,
                                       notify_on_schedule_success=cfg.get("notify_on_schedule_success", False),
                                       notify_on_schedule_failure=cfg.get("notify_on_schedule_failure", True))

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        www.register_www_dir(www_path)
        www.serve_url('/get_runtime_state', self.get_runtime_state)
        www.serve_url('/get_history', self._history.get)
        www.serve_url('/start/<alias>', lambda alias: self._send_command("start", alias), methods=['PUT'])
        www.serve_url('/pause/<alias>', lambda alias: self._send_command("pause", alias), methods=['PUT'])
        www.serve_url('/stop/<alias>', lambda alias: self._send_command("stop", alias), methods=['PUT'])
        www.serve_url('/dock/<alias>', lambda alias: self._send_command("dock", alias), methods=['PUT'])
        www.serve_url('/find/<alias>', lambda alias: self._send_command("find", alias), methods=['PUT'])
        www.serve_url('/set_setting/<alias>/<setting>/<value>', self._set_setting, methods=['PUT'])
        www.serve_url('/get_raw_state/<alias>', self._get_raw_state)

    def _send_sms(self, msg):
        try:
            self.message_svc("ZmwSms", "send_text",
                             {'msg': msg, 'msg_source': 'zmw_sucks', 'msg_reason': 'roomba_mission'})
        except RuntimeError as ex:
            log.warning("Can't send SMS notification '%s': %s", msg, ex)

    def _find_ip_in_unifi(self, blid):
        """ IP of the robot with this BLID, as known by ZmwUnifiClientmon, or None. Robots are found by hostname
        (Roomba-<blid> or iRobot-<blid>). Blocks while waiting for a reply, don't call from the MQTT thread. """
        try:
            clients = self._rr.request("ZmwUnifiClientmon", "get_all_clients", {}, "get_all_clients_reply",
                                       timeout=5)
        except RuntimeError as ex:
            # ZmwUnifiClientmon isn't up (yet). The robot shows as not found meanwhile.
            log.debug("Can't ask ZmwUnifiClientmon for %s: %s", blid, ex)
            return None
        suffix = f"-{blid}".lower()
        for client in clients or []:
            ip = client.get("ip")
            if client.get("hostname", "").lower().endswith(suffix) and ip and ip != "(unknown)":
                return ip
        return None

    def get_service_alerts(self):
        alerts = []
        for alias, r in self._roombas.items():
            if r.auth_rejected:
                alerts.append(f"{alias} rejected its password")
                continue
            if r.not_found:
                alerts.append(f"{alias} not found on network")
                continue
            state = r.get_state()
            if not state["connected"]:
                mins = int(r.disconnected_for_secs() / 60)
                if mins * 60 >= _DISCONNECTED_ALERT_SECS:
                    alerts.append(f"{alias} not connected for {mins} minutes")
                continue
            if state["bin_full"]:
                alerts.append(f"{alias} bin is full")
            if state["error"]:
                alerts.append(f"{alias} error: {state['error']}")
            if state["phase"] == "stuck":
                alerts.append(f"{alias} is stuck")
        return alerts + self._monitor.get_alerts()

    def _get_raw_state(self, alias):
        if alias not in self._roombas:
            return {"alias": alias, "status": "unknown_device"}
        return self._roombas[alias].get_raw_state()

    def _on_roomba_state_change(self, alias, state):
        self.publish_own_svc_message(f"{alias}/state", state)

    def get_runtime_state(self):
        return {
            "robots": {alias: r.get_state() for alias, r in self._roombas.items()},
            "robot_aliases": sorted(self._roombas),
        }

    def _send_command(self, cmd, alias):
        if not alias and len(self._roombas) == 1:
            alias = next(iter(self._roombas))
        if alias not in self._roombas:
            log.warning("Requested %s for unknown robot '%s'", cmd, alias)
            return {"alias": alias, "status": "unknown_device"}
        return self._roombas[alias].send_command(cmd)

    def _set_setting(self, alias, setting, value):
        if alias not in self._roombas:
            log.warning("Requested %s=%s for unknown robot '%s'", setting, value, alias)
            return {"alias": alias, "status": "unknown_device"}
        return self._roombas[alias].set_setting(setting, str(value).lower())

    def stop(self):
        for r in self._roombas.values():
            r.disconnect()
        self._loop.call_soon_threadsafe(self._loop.stop)
        super().stop()

    def on_service_received_message(self, subtopic, payload):
        if subtopic.endswith('_reply'):
            return

        match subtopic:
            case "get_runtime_state":
                self.publish_own_svc_message("get_runtime_state_reply", self.get_runtime_state())
            case "get_history":
                self.publish_own_svc_message("get_history_reply", self._history.get())
            case "start" | "pause" | "stop" | "dock" | "find":
                self.publish_own_svc_message(f"{subtopic}_reply",
                                             self._send_command(subtopic, payload.get('alias', '')))
            case "set_setting":
                self.publish_own_svc_message("set_setting_reply", self._set_setting(
                    payload.get('alias', ''), payload.get('setting', ''), payload.get('value', '')))
            case "get_raw_state":
                self.publish_own_svc_message("get_raw_state_reply", self._get_raw_state(payload.get('alias', '')))
            case _:
                # Ignore echo (eg our own state announcements)
                pass

    def on_dep_published_message(self, svc_name, subtopic, payload):
        # Only ZmwUnifiClientmon replies are interesting; we only send to ZmwSms
        self._rr.on_reply(subtopic, payload)

service_runner(ZmwSucks)
