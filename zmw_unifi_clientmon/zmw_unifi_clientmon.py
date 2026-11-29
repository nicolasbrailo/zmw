""" UniFi client monitor: detects when interesting devices join/leave the LAN. """

import json
import os
import pathlib
import re
import signal
import time
from datetime import datetime
from collections import deque

from zzmw_lib.logs import build_logger
from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService

import requests.exceptions

from unifi_client import UnifiClient, UnsupportedUnifi, AuthError
from user_device_presence_mon import UserDevicePresenceMon
from unknown_device_mon import UnknownDeviceMon

log = build_logger("ZmwUnifiClientmon")

_TRUST_CMD = "nettrust"
_MAC_RE = re.compile(r'^([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$')


class ZmwUnifiClientmon(ZmwMqttService):
    """ Monitor UniFi network for interesting device presence changes. """

    def __init__(self, cfg, www, _sched):
        super().__init__(cfg, "zmw_unifi_clientmon", scheduler=_sched, svc_deps=['ZmwSms'])
        self._unifi = UnifiClient(
            controller=cfg['unifi_controller'],
            username=cfg['unifi_username'],
            password=cfg['unifi_password'],
        )
        self._interesting = set(cfg['interesting_devices'])
        self._poll_interval = cfg['poll_interval_secs']
        self._event_history = deque(maxlen=cfg.get('event_history_len', 100))
        self._presence_mon = UserDevicePresenceMon(
            cfg.get('device_owners', {}),
            self._on_presence_state_change,
            leave_cooldown_secs=cfg.get('leave_cooldown_secs', 60),
        )
        self._unknown_device_mon = UnknownDeviceMon(self._on_unknown_device_joined)
        self._consecutive_failures = 0
        self._MAX_CONSECUTIVE_FAILURES = 3

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)
        www.serve_url('/clients', lambda: json.dumps(list(self._unifi.current_clients.values()), default=str))
        www.serve_url('/events', lambda: json.dumps(list(self._event_history), default=str))
        www.serve_url('/presence', lambda: json.dumps(self._presence_mon.user_states, default=str))
        www.serve_url('/all_devices', lambda: json.dumps(self._get_all_devices(), default=str))
        www.serve_url('/device_trust', self._unknown_device_mon.http_set_trusted, methods=['POST'])
        www.serve_url('/device_alias', self._unknown_device_mon.http_set_alias, methods=['POST'])
        www.serve_url('/device_forget', self._unknown_device_mon.http_forget, methods=['POST'])

        _sched.add_job(self._poll_clients, 'interval', seconds=self._poll_interval,
                       next_run_time=datetime.now())

    def get_mqtt_description(self):
        return {
            "description": "Monitors UniFi network, announces when devices join/leave.",
            "meta": self.get_service_meta(),
            # MQTT data flow; feeds the map in the top-level README (scripts/build_mqtt_map.py).
            # Polls the UniFi controller; reads SMS commands (trust a device).
            "reads_mqtt_topic": ["zmw_sms"],
            # Writes: own topic, SMS warnings for unknown devices.
            "writes_mqtt_topic": ["zmw_sms"],
            "commands": {
                "ls": {
                    "description": "List currently connected interesting clients",
                    "params": {}
                },
                "get_history": {
                    "description": "Event history (joins/leaves)",
                    "params": {}
                },
                "get_all_clients": {
                    "description": "List all connected clients, not just interesting ones (eg to find a device's IP)",
                    "params": {}
                },
            },
            "announcements": {
                "client_joined": {
                    "description": "An interesting device connected to the network",
                    "params": {
                        "time": "ISO timestamp",
                        "event": "joined",
                        "hostname": "Device hostname",
                        "mac": "MAC address",
                        "ip": "IP address",
                    }
                },
                "client_left": {
                    "description": "An interesting device disconnected from the network",
                    "params": {
                        "time": "ISO timestamp",
                        "event": "left",
                        "hostname": "Device hostname",
                        "mac": "MAC address",
                        "ip": "Last known IP address",
                    }
                },
                "ls_reply": {
                    "description": "List of connected interesting clients",
                    "payload": [{"hostname": "str", "mac": "str", "ip": "str"}]
                },
                "get_all_clients_reply": {
                    "description": "List of all connected clients, as of the last poll",
                    "payload": [{"hostname": "str", "mac": "str", "ip": "str"}]
                },
                "get_history_reply": {
                    "description": "Event history",
                    "payload": [{"time": "ISO timestamp", "event": "joined|left", "hostname": "str", "mac": "str", "ip": "str"}]
                },
                "user_home": {
                    "description": "A known user arrived home (at least one device connected)",
                    "payload": {"time": "ISO timestamp", "user": "User name", "device_hostname": "Device hostname or MAC"}
                },
                "user_away": {
                    "description": "A known user left (all devices disconnected, after cooldown)",
                    "payload": {"time": "ISO timestamp", "user": "User name", "device_hostname": "Device hostname or MAC"}
                },
                "get_mqtt_description_reply": {
                    "description": "Service description",
                },
            }
        }

    def _poll_clients(self):
        try:
            joined, left, _current = self._unifi.poll_changes(self._interesting)
        except (UnsupportedUnifi, AuthError, ConnectionError,
                requests.exceptions.RequestException, json.JSONDecodeError) as ex:
            self._consecutive_failures += 1
            log.error("Failed to poll UniFi controller (%d/%d): %s",
                      self._consecutive_failures, self._MAX_CONSECUTIVE_FAILURES, ex)
            if self._consecutive_failures >= self._MAX_CONSECUTIVE_FAILURES:
                log.error("Too many consecutive failures, terminating service.")
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(3)
            return

        self._consecutive_failures = 0
        self._unknown_device_mon.on_poll(self._unifi.all_clients)

        if joined is None and left is None:
            # First poll — seed presence state from currently connected clients
            for mac, info in self._unifi.current_clients.items():
                self._presence_mon.seed_connected_device(info["hostname"], mac)
            self._presence_mon.seed_done()
            return

        for event_type, clients in (("joined", joined), ("left", left)):
            for mac, info in clients.items():
                event = {
                    "time": datetime.now().isoformat(),
                    "event": event_type,
                    "hostname": info["hostname"],
                    "mac": mac,
                    "ip": info["ip"],
                }
                self._event_history.append(event)
                log.info("%s: %s (%s) %s", event_type.upper(), info["hostname"], mac, info["ip"])
                self.publish_own_svc_message(f"client_{event_type}", event)
                self._presence_mon.on_device_event(event_type, info["hostname"], mac)

    def _get_all_devices(self):
        online_macs = set(self._unifi.all_clients.keys())
        known_macs = self._unknown_device_mon.known_macs
        all_macs = online_macs | known_macs
        result = []
        for mac in sorted(all_macs):
            online_info = self._unifi.all_clients.get(mac)
            meta = self._unknown_device_mon.get_device_meta(mac)
            result.append({
                "hostname": online_info["hostname"] if online_info else mac,
                "mac": mac,
                "ip": online_info["ip"] if online_info else None,
                "online": online_info is not None,
                "known": mac in known_macs,
                "trusted": meta["trusted"],
                "trust_reason": meta.get("trust_reason"),
                "alias": meta["alias"],
            })
        return result

    def _on_presence_state_change(self, user, new_state, device_id):
        topic = "user_home" if new_state == "home" else "user_away"
        self.publish_own_svc_message(topic, {
            "time": datetime.now().isoformat(),
            "user": user,
            "device_hostname": device_id,
        })

    def _send_sms(self, msg, reason, in_reply_to=None):
        try:
            self.message_svc("ZmwSms", "send_text", {
                'msg': msg, 'msg_source': 'zmw_unifi_clientmon', 'msg_reason': reason, 'in_reply_to': in_reply_to})
        except RuntimeError as ex:
            log.warning("Can't send SMS notification '%s': %s", msg, ex)

    def _on_unknown_device_joined(self, mac, info):
        self._send_sms(
            f"Unknown device joined the network: {info['hostname']} ({mac}) {info['ip']}. "
            f"Reply /{_TRUST_CMD} <reason> to trust it.", 'unknown_device')

    def _on_trust_cmd(self, msg):
        def reply_sms(text):
            self._send_sms(text, 'nettrust_reply', in_reply_to=msg.get('msg_id'))
        args = msg.get('cmd_args') or []
        if args and _MAC_RE.match(args[0]):
            mac = args[0].lower().replace('-', ':')
            args = args[1:]
        else:
            mac = self._unknown_device_mon.last_unknown_mac
            if mac is None:
                reply_sms(f"No unknown device seen recently. Use /{_TRUST_CMD} <mac> <reason>")
                return

        reason = ' '.join(args).strip()
        if not reason:
            reply_sms(f"Need a reason to trust {mac}: /{_TRUST_CMD} [mac] <reason>")
            return

        self._unknown_device_mon.set_trusted(mac, True, reason)
        info = self._unifi.all_clients.get(mac)
        hostname = info["hostname"] if info else mac
        log.info("Device %s (%s) marked as trusted over SMS: %s", hostname, mac, reason)
        reply_sms(f"Device {hostname} ({mac}) is now trusted. Reason: {reason}")

    def on_service_came_up(self, service_name):
        if service_name == "ZmwSms":
            self.message_svc("ZmwSms", "register_command",
                             {'cmd': _TRUST_CMD,
                              'descr': 'Trust a network device: [mac] <reason>. Defaults to last unknown device'})

    def on_dep_published_message(self, svc_name, subtopic, msg):
        match svc_name:
            case 'ZmwSms':
                if subtopic.startswith(f"on_command/{_TRUST_CMD}"):
                    self._on_trust_cmd(msg)

    def on_service_received_message(self, subtopic, payload):
        if subtopic.endswith('_reply'):
            return

        match subtopic:
            case "ls":
                self.publish_own_svc_message("ls_reply",
                    list(self._unifi.current_clients.values()))
            case "get_history":
                self.publish_own_svc_message("get_history_reply",
                    list(self._event_history))
            case "get_all_clients":
                self.publish_own_svc_message("get_all_clients_reply",
                    list(self._unifi.all_clients.values()))
            case "get_mqtt_description":
                self.publish_own_svc_message("get_mqtt_description_reply",
                    self.get_mqtt_description())
            case _:
                pass


service_runner(ZmwUnifiClientmon)
