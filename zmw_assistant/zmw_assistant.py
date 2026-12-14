import os
import pathlib
import threading

from flask import request as FlaskRequest

from zzmw_lib.zmw_mqtt_mon import ZmwMqttServiceMonitor
from zzmw_lib.service_runner import service_runner
from zzmw_lib.logs import build_logger

from fastmatcher import build_commands, command_warnings, match
from request_history import RequestHistory
from services_tracker import ServicesTracker

log = build_logger("ZmwAssistant")

# Requests kept in the history
_HISTORY_LEN = 500

# ZmwSpeechToText announces every transcription to everyone (wake word checks, SMS voice notes, ...): only the ones
# whose requester says they're for the assistant are requests
_STT_TOPIC = 'zmw_speech_to_text'
_STT_PURPOSE = 'assistant'


class ZmwAssistant(ZmwMqttServiceMonitor):
    def __init__(self, cfg, www, sched):
        super().__init__(cfg, sched)
        # Service name -> the fast matcher commands in its latest description
        self._commands_lock = threading.Lock()
        self._commands = {}
        self._svcs = ServicesTracker(self, on_description=self._on_service_description)
        self._history = RequestHistory(_HISTORY_LEN)

        www.register_www_dir(os.path.join(pathlib.Path(__file__).parent.resolve(), 'www'))
        www.serve_url('/debug_svcs', self._svcs.get_services)
        www.serve_url('/debug_cmds', self._debug_commands)
        www.serve_url('/fastmatch', self._fastmatch, methods=['PUT'])
        www.serve_url('/history', self._history.get)

        self.subscribe_with_cb(_STT_TOPIC, self._on_stt_message)

    def _on_service_description(self, svc_name, desc):
        """ A service (re)described itself: rebuild only its commands """
        try:
            cmds = build_commands(desc)
        except (ValueError, KeyError, TypeError) as ex:
            log.error("Can't build fast matcher commands for %s, ignoring its commands: %s", svc_name, ex)
            cmds = []
        with self._commands_lock:
            self._commands[svc_name] = cmds
        log.info("Service %s has %d fast matcher commands", svc_name, len(cmds))

    def get_commands(self):
        """ Every fast matcher command of every known service """
        with self._commands_lock:
            return [c for cmds in self._commands.values() for c in cmds]

    def _debug_commands(self):
        cmds = self.get_commands()
        return {
            'warnings': command_warnings(cmds),
            'commands': {str(c): c.describe() for c in cmds},
        }

    def _fastmatch(self):
        """ Run a request typed in the www app """
        text = (FlaskRequest.get_json(silent=True) or {}).get('text', '')
        return self._handle_request(text, 'www')

    def _on_stt_message(self, subtopic, payload):
        """ A transcription meant for the assistant is a request, like a /fastmatch one. Everything else on the STT
        topic (other transcriptions, failures, requests to it) isn't for us. """
        if subtopic != 'transcription' or not isinstance(payload, dict):
            return
        source = payload.get('source')
        purpose = payload.get('transcription_purpose')
        if purpose != _STT_PURPOSE:
            log.debug("Ignoring transcription from %s with purpose %r", source, purpose)
            return
        text = payload.get('text')
        text = text.strip() if isinstance(text, str) else ''
        if not text:
            log.info("Ignoring empty transcription from %s", source)
            return
        log.info("Transcription from %s: '%s'", source, text)
        self._handle_request(text, source if isinstance(source, str) else 'stt')

    def _handle_request(self, text, source):
        """ Match a request, record it in the history, and make the service call it matched. Returns what was
        called (or why nothing was). Doesn't wait for the service's reply. """
        cmd, result = match(text, self.get_commands())
        if cmd is None:
            log.info("Fast matcher: no match for '%s': %s", text, result)
            response = {'text': text, 'no_match': result}
            self._history.add(text, response, source)
            return response

        payload = cmd.mqtt_payload(result)
        log.info("Fast matcher: '%s' -> %s %s", text, cmd.mqtt_topic, payload)
        response = {'text': text, 'service': cmd.service, 'command': cmd.name, 'args': result,
                    'mqtt_topic': cmd.mqtt_topic, 'mqtt_payload': payload}
        self._history.add(text, response, source)
        self.broadcast(cmd.mqtt_topic, payload)
        return response

    def _on_connect(self, client, userdata, flags, ret_code, props):
        super()._on_connect(client, userdata, flags, ret_code, props)
        self._svcs.on_mqtt_connected(client)

    def _on_service_updown(self, up, svc_meta):
        super()._on_service_updown(up, svc_meta)
        if svc_meta is None or 'name' not in svc_meta:
            return
        if up:
            self._svcs.on_service_up(svc_meta)
        else:
            self._svcs.on_service_down(svc_meta['name'])

    def on_dep_became_stale(self, name):
        super().on_dep_became_stale(name)
        self._svcs.on_service_down(name)

    def on_new_svc_discovered(self, svc_name, svc_meta):
        # Services are tracked on every announcement (see _on_service_updown), not only the first one
        pass


service_runner(ZmwAssistant)
