""" Sends SMS for other services, over Telegram, WhatsApp and Delta Chat, and relays the SMS commands and voice messages users
send back. """
import json
import os
import pathlib
import threading
import uuid
from collections import OrderedDict, deque
from datetime import datetime

from zzmw_lib.logs import build_logger
from zzmw_lib.path_allowlist import PathAllowlist
from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService

from backends import DeltaChatBackend, TelegramBackend, WhatsappBackend
from router import MessageRouter
from seen_senders import SeenSenders

log = build_logger("ZmwSms")

# How many received SMS (commands, voice messages) are remembered, to send replies to them back to the backend they
# came from. Replies usually come within seconds, so only the latest ones are needed
_MAX_REPLY_TARGETS = 200


class ZmwSms(ZmwMqttService):
    """ SMS relay; other ZMW services can request an SMS, tagged with msg_source and msg_reason; this service picks the
    backend to deliver the message. Commands and voice messages from backends are relayed back over this service's topic. """

    def __init__(self, cfg, www, sched):
        super().__init__(cfg, "zmw_sms", scheduler=sched)
        self._router = MessageRouter(cfg['service_filter'], cfg['default_service'])
        # send_photo uploads whatever path it's given: only from allowed_paths
        photos_allowlist = PathAllowlist(cfg, "send_photo")
        self._backends = {}
        if cfg['telegram'] is not None:
            self._backends['telegram'] = TelegramBackend(
                cfg['telegram'], sched, photos_allowlist,
                on_command=lambda cmd, msg: self._on_received('telegram', f"on_command/{cmd}", msg),
                on_voice=lambda voice: self._on_received('telegram', "on_voice", voice))
        if cfg['whatsapp'] is not None:
            self._backends['whatsapp'] = WhatsappBackend(cfg['whatsapp'], photos_allowlist)
        if cfg['deltachat'] is not None:
            self._backends['deltachat'] = DeltaChatBackend(
                cfg['deltachat'], photos_allowlist,
                on_command=lambda cmd, msg: self._on_received('deltachat', f"on_command/{cmd}", msg),
                on_voice=lambda voice: self._on_received('deltachat', "on_voice", voice))
        disabled = self._router.known_backends() - set(self._backends)
        if disabled:
            raise ValueError(f"default_service or service_filter route SMS to {sorted(disabled)}, but their config "
                             "is null")

        self._seen_senders = SeenSenders()
        self._sent = deque(maxlen=cfg['msg_history_len'])
        self._received = deque(maxlen=cfg['msg_history_len'])
        # msg_id of a received SMS => backend it came from, for in_reply_to. Written from the backends' threads
        self._reply_targets = OrderedDict()
        self._reply_targets_lock = threading.Lock()

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)
        www.serve_url('/routes', lambda: json.dumps(self._router.describe()))
        www.serve_url('/senders', lambda: json.dumps(self._get_senders()))
        www.serve_url('/sent', lambda: json.dumps(list(self._sent), default=str))
        www.serve_url('/received', lambda: json.dumps(list(self._received), default=str))

    def get_service_alerts(self):
        return [alert for backend in self._backends.values() for alert in backend.get_alerts()]

    def get_mqtt_description(self):
        return {
            "description": "Sends SMS for other services, over Telegram, WhatsApp and Delta Chat, picking the backend from each "
                           "SMS's source and reason. Relays SMS commands and voice messages users send.",
            "meta": self.get_service_meta(),
            # MQTT data flow; feeds the map in the top-level README (scripts/build_mqtt_map.py).
            # Empty: bridges its own topic to the Telegram, WhatsApp and Delta Chat APIs; other services push to it.
            "reads_mqtt_topic": [],
            "writes_mqtt_topic": [],
            "commands": {
                "register_command": {
                    "description": "Register an SMS command in every backend that supports commands, relayed over "
                                   "on_command/<cmd> when invoked",
                    "params": {"cmd": "Command name (without /)", "descr": "Description"}
                },
                "send_photo": {
                    "description": "Send photo",
                    "params": {"path": "Local file path to the image", "msg?": "Caption",
                               "msg_source": "Service sending this message (eg zmw_doorman)",
                               "msg_reason": "Why it's sent (eg doorbell); picks the backend, with msg_source",
                               "in_reply_to?": "msg_id of the SMS this answers: goes back to its backend, not routed"}
                },
                "send_text": {
                    "description": "Send text",
                    "params": {"msg": "Text",
                               "msg_source": "Service sending this message (eg zmw_doorman)",
                               "msg_reason": "Why it's sent (eg doorbell); picks the backend, with msg_source",
                               "in_reply_to?": "msg_id of the SMS this answers: goes back to its backend, not routed"}
                },
                "get_history": {
                    "description": "Sent SMS history. Response on get_history_reply",
                    "params": {}
                },
            },
            "announcements": {
                "on_command/<cmd>": {
                    "description": "User invoked <cmd> over SMS",
                    "payload": {"cmd": "Command name", "cmd_args": "User args", "from": "Sender", "chat": "Chat info",
                                "msg_id": "Id of this SMS, to answer it with in_reply_to"}
                },
                "on_voice": {
                    "description": "Voice message received over SMS (max 60s)",
                    "payload": {"path": "Original audio file path", "wav_path": "Transcoded WAV path (null if failed)",
                                "from_id": "Sender ID", "from_name": "Sender name", "chat_id": "Chat ID",
                                "duration": "Duration (seconds)", "original_mime_type": "original audio MIME",
                                "msg_id": "Id of this SMS, to answer it with in_reply_to"}
                },
                "get_history_reply": {
                    "description": "Sent SMS, latest last",
                    "payload": [{"time": "ISO timestamp", "type": "text|photo", "msg_source": "Sender",
                                 "msg_reason": "Reason", "backend": "Where it was routed",
                                 "sent": "False if the backend didn't send it (eg rate limited)",
                                 "msg": "Text or caption", "path?": "Photo"}]
                },
            }
        }

    def _get_senders(self):
        """ Seen senders, with where each of their reasons is routed now """
        senders = self._seen_senders.get()
        for source, svc in senders.items():
            for reason, info in svc['reasons'].items():
                info['routed_to'] = self._router.route(source, reason)
                info['has_filter'] = self._router.has_filter(source, reason)
        return senders

    def _send(self, cmd, payload):
        msg_source = payload.get('msg_source')
        msg_reason = payload.get('msg_reason')
        if msg_source is None or msg_reason is None:
            log.warning("SMS without msg_source or msg_reason, routing may be wrong: '%s'", payload)
        self._seen_senders.record(msg_source, msg_reason)

        in_reply_to = payload.get('in_reply_to')
        with self._reply_targets_lock:
            reply_backend = self._reply_targets.get(in_reply_to) if in_reply_to is not None else None
        if in_reply_to is not None and reply_backend is None:
            log.warning("SMS replies to unknown msg_id '%s' (too old?), will route it instead: '%s'",
                        in_reply_to, payload)
        name = reply_backend if reply_backend is not None else self._router.route(msg_source, msg_reason)

        log.info("Sending %s from %s (reason %s) over %s", cmd, msg_source, msg_reason, name)
        backend = self._backends[name]
        if cmd == 'send_photo':
            sent = backend.send_photo(payload['path'], payload.get('msg'), msg_reason)
        else:
            sent = backend.send_text(payload['msg'], msg_reason)

        self._sent.append({
            'time': datetime.now().isoformat(),
            'type': 'photo' if cmd == 'send_photo' else 'text',
            'msg_source': msg_source,
            'msg_reason': msg_reason,
            'backend': name,
            'sent': sent,
            'msg': payload.get('msg'),
            'path': payload.get('path'),
        })

    def _on_received(self, backend, subtopic, payload):
        """ A backend received a command or a voice message: relay it, with an id to reply to it """
        msg_id = uuid.uuid4().hex
        with self._reply_targets_lock:
            self._reply_targets[msg_id] = backend
            if len(self._reply_targets) > _MAX_REPLY_TARGETS:
                self._reply_targets.popitem(last=False)
        self._received.append({
            'time': datetime.now().isoformat(),
            'type': 'voice' if subtopic == 'on_voice' else 'command',
            'via': backend,
            'msg_id': msg_id,
            'cmd': payload.get('cmd'),
            'cmd_args': payload.get('cmd_args'),
            'path': payload.get('path'),
        })
        self.publish_own_svc_message(subtopic, {**payload, 'msg_id': msg_id})

    def on_service_received_message(self, subtopic, payload):
        if subtopic.startswith('on_command/') or subtopic == 'on_voice' or subtopic.endswith('_reply'):
            # Self-echo of what we relay
            return
        if subtopic in ("register_command", "send_photo", "send_text") and not isinstance(payload, dict):
            log.error("Ignoring message '%s' with bad payload: '%s'", subtopic, payload)
            return

        match subtopic:
            case "register_command":
                if 'cmd' not in payload or 'descr' not in payload:
                    log.error("Received request to add command, but missing 'cmd' or 'descr': '%s'", payload)
                    return
                for backend in self._backends.values():
                    backend.register_command(payload['cmd'], payload['descr'])
            case "send_photo":
                if 'path' not in payload:
                    log.error("Received request to send image but payload has no path: '%s'", payload)
                    return
                self._send(subtopic, payload)
            case "send_text":
                if 'msg' not in payload:
                    log.error("Received request to send SMS but payload has no text: '%s'", payload)
                    return
                self._send(subtopic, payload)
            case "get_history":
                self.publish_own_svc_message("get_history_reply", list(self._sent))
            case "get_mqtt_description":
                self.publish_own_svc_message("get_mqtt_description_reply", self.get_mqtt_description())
            case _:
                log.error("Ignoring unknown message '%s'", subtopic)


service_runner(ZmwSms)
