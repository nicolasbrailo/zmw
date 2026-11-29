# STT model choice. Benchmarked on bati.casa (i5-1145G7, 4 cores, Iris Xe) in Nov 2026, with wake word recordings
# (3-8 s) and TTS clips (4-18 s). Times are per clip, after a warm up:
#
# | Model (runtime, device)                 | 3-8 s clip | 17-18 s clip | Translates to English |
# |-----------------------------------------|------------|--------------|-----------------------|
# | Whisper medium (faster-whisper, CPU)    | 3.3-5.5 s  | 4.9 s        | Not with language=en  |
# | Whisper small int8 (OpenVINO, GPU)      | 0.6-0.8 s  | 1.4-1.5 s    | Yes                   |
# | Parakeet TDT 0.6B v3 (sherpa-onnx, CPU) | 0.25-0.5 s | 1.1 s        | No, transcribes only  |
# | Canary 180M flash (sherpa-onnx, CPU)    | 0.2-0.4 s  | 2.1-2.8 s    | Yes                   |
#
# - Whisper always runs its encoder on a 30 s window (padding shorter audio), so even a 2 s clip pays for 30 s. On
#   faster-whisper, beam_size=1 and VAD made no difference, and auto-detecting the language (needed for translating;
#   language=en passes Spanish through untranslated) doubles the time to ~8 s. CTranslate2 (faster-whisper) only
#   does CUDA, so the Iris Xe is only reachable through OpenVINO (openvino-genai's WhisperPipeline, with Intel's
#   converted models from huggingface.co/OpenVINO).
# - Parakeet is the fastest on long clips and very accurate, but Spanish comes out in Spanish.
# - Canary's cost grows with the clip's length (no fixed window), so it's the fastest on short clips; its decoder
#   writes one token at a time, so long clips are slower than Whisper on the GPU. Best text of the four, and it
#   translated Spanish even when told src_lang=en. Its ONNX models also run in OpenVINO on the GPU, but 3-7x slower
#   than on the CPU (~170 vs 25 ms per token), so it runs on the CPU.
#
# Most clips are short voice commands, so this service uses Canary.

import collections
import json
import os
import pathlib
import sys
import threading

from flask import abort, request, send_file

from zzmw_lib.logs import build_logger
from zzmw_lib.path_allowlist import PathAllowlist
from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService

from stt import Stt
from stt_request import request_tags

log = build_logger("ZmwSpeechToText")


class ZmwSpeechToText(ZmwMqttService):
    def __init__(self, cfg, www, _sched):
        # First, so a model that can't load stops the service before it's up (it's useless without one)
        try:
            self._stt = Stt(cfg.get('stt', {}))
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log.error("Can't load the STT model, exiting: %s", ex)
            sys.exit(1)
        super().__init__(cfg, "zmw_speech_to_text", scheduler=_sched, svc_deps=['ZmwSms'])
        self._history = collections.deque(maxlen=20)
        # Paths to transcribe come over MQTT: only read them from allowed_paths
        self._audio_allowlist = PathAllowlist(cfg, "transcribe")
        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)
        www.serve_url('/transcribe', self._http_transcribe, methods=['POST'])
        www.serve_url('/history', self._http_history)
        www.serve_url('/audio', self._http_audio)

    def get_mqtt_description(self):
        return {
            "description": "Speech-to-text and translation service. Receives audio from SMS voice notes, HTTP, or MQTT. Publishes English translated text.",
            "meta": self.get_service_meta(),
            # MQTT data flow; feeds the map in the top-level README (scripts/build_mqtt_map.py).
            # Reads voice notes to transcribe; publishes the result on its own topic only.
            "reads_mqtt_topic": ["zmw_sms"],
            "writes_mqtt_topic": [],
            "commands": {
                "transcribe": {
                    "description": "Transcribe audio. Answered with a transcription, or transcription_failed",
                    "params": {"wav_path?": "(preferred) Local path to WAV", "path?": "(fallback) Local path to audio",
                               "source?": "Who asked (eg homeboard/kitchen), echoed back and shown in the "
                                          "history; default mqtt",
                               "req_id?": "The requester's own id for this request (string or int), echoed back"}
                },
                "get_history": {
                    "description": "Service history. Response on get_history_reply",
                    "params": {}
                },
            },
            "announcements": {
                "transcription": {
                    "description": "A transcription completed",
                    "payload": {"source": "http|sms|mqtt, or the request's source", "req_id": "The request's "
                                "req_id, or null", "file?": "Path to file", "text": "Result; empty if nothing was understood",
                                "confidence": {"language": "Detected lang (null: Canary doesn't report it)",
                                "language_prob": "Lang confidence (null)", "avg_log_prob": "Transcription confidence (null)",
                                "no_speech_prob": "Probability of no speech (null)"},
                                "audio_s": "Length of the audio, in seconds",
                                "transcribe_s": "Time it took to transcribe it (decoding included), in seconds"}
                },
                "transcription_failed": {
                    "description": "A transcribe request (or an SMS voice note, or an HTTP upload) couldn't be "
                                   "transcribed: path not allowed, no such file, or the audio couldn't be decoded. "
                                   "Not for audio with nothing understood: that's a transcription with empty text",
                    "payload": {"source": "As in transcription", "req_id": "As in transcription",
                                "file": "Path to file, or null if the request had none", "error": "Why"}
                },
                "get_history_reply": {
                    "description": "Transcription history, failures included (those have error instead of text)",
                    "payload": [{"source": "Who asked", "req_id": "The request's req_id, or null", "file": "Path",
                                 "text": "Result", "confidence": "Confidence metrics",
                                 "audio_s": "Audio length (s)", "transcribe_s": "Transcription time (s)",
                                 "error?": "Why it failed"}]
                },
                "get_mqtt_description_reply": {
                    "description": "Service description",
                    "payload": {"commands": {}, "announcements": {}}
                },
            }
        }

    def _http_transcribe(self):
        audio_bytes = request.get_data()
        if not audio_bytes:
            return json.dumps({'error': 'No audio data received'}), 400
        tags = {'source': 'http', 'req_id': None, 'file': None}
        try:
            text, confidence, timing = self._stt.transcribe_bytes(audio_bytes)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            # Eg audio PyAV can't decode: announced like any other failed request, and the caller hears why
            log.error("Can't transcribe %d bytes of audio from HTTP", len(audio_bytes), exc_info=True)
            error = f"Can't transcribe: {ex}"
            self._publish_failure(tags, error)
            return json.dumps({**tags, 'error': error}), 422
        result = {**tags, 'text': text, 'confidence': confidence, **timing}
        self._history.append(result)
        self.publish_own_svc_message("transcription", result)
        return json.dumps(result)

    def _http_history(self):
        # For the UI only (the MQTT history has the bare entries): a short name for each file, and whether /audio can
        # serve it (requesters, eg homeboard, delete their files eventually; rejected paths were never servable)
        entries = []
        for entry in self._history:
            path = entry.get('file')
            if path:
                allowed_dir = self._allowed_dir_of(path)
                shown = os.path.relpath(os.path.realpath(path), os.path.dirname(allowed_dir)) if allowed_dir else path
                downloadable = allowed_dir is not None and os.path.isfile(path)
                entry = {**entry, 'file_shown': shown, 'file_downloadable': downloadable}
            entries.append(entry)
        return json.dumps(entries)

    def _allowed_dir_of(self, path):
        """The allowed dir path is in, or None. Unlike PathAllowlist.check, doesn't log a rejection: this runs on
        every UI poll, for paths whose rejection was already logged when they were requested."""
        resolved = os.path.realpath(path)
        for d in self._audio_allowlist.allowed_dirs:
            if resolved.startswith(d + os.sep):
                return d
        return None

    def _http_audio(self):
        """Download the audio of a history entry, by its path: only files in the history, and in allowed_paths."""
        path = request.args.get('path')
        if not path or not any(e.get('file') == path for e in list(self._history)):
            abort(404, description="Not a file in the transcription history")
        resolved = self._audio_allowlist.check(path)
        if not resolved or not os.path.isfile(resolved):
            abort(404, description="File not found")
        return send_file(resolved, as_attachment=True, download_name=os.path.basename(resolved))

    def on_dep_published_message(self, svc_name, subtopic, msg):
        match svc_name:
            case 'ZmwSms':
                if subtopic == "on_voice":
                    self._on_voice(msg)
            case _:
                log.debug("Ignoring message from %s/%s", svc_name, subtopic)

    def _on_voice(self, msg):
        path = msg.get('wav_path', msg.get('path'))
        if not path:
            log.error("Voice message has no path: %s", msg)
            return
        # Run off MQTT thread — transcription is slow
        threading.Thread(
            target=self._transcribe_and_publish,
            args=(path, 'sms', None), daemon=True).start()

    def _transcribe_and_publish(self, path, source, req_id):
        # Echoed back as they came, so the requester can tell which request this answers
        tags = {'source': source, 'req_id': req_id, 'file': path}
        if not self._audio_allowlist.check(path):
            self._publish_failure(tags, "Path not in allowed_paths")
            return
        try:
            transcription = self._stt.transcribe_file(path)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            # Eg audio PyAV can't decode. Uncaught, it'd die with this thread and nobody would hear of it
            log.error("Can't transcribe %s", path, exc_info=True)
            self._publish_failure(tags, f"Can't transcribe: {ex}")
            return
        if not transcription:
            self._publish_failure(tags, "File not found")
            return
        text, confidence, timing = transcription
        result = {**tags, 'text': text, 'confidence': confidence, **timing}
        self._history.append(result)
        self.publish_own_svc_message("transcription", result)

    def _publish_failure(self, tags, error):
        """Say a request won't get a transcription, so its requester needn't wait for one."""
        log.warning("Transcription for %s (req_id %s) of %s failed: %s",
                    tags['source'], tags['req_id'], tags['file'], error)
        result = {**tags, 'error': error}
        self._history.append(result)
        self.publish_own_svc_message("transcription_failed", result)

    def on_service_received_message(self, subtopic, payload):
        if subtopic.endswith('_reply'):
            return
        match subtopic:
            case "transcribe":
                self._on_mqtt_transcribe(payload)
            case "get_history":
                self.publish_own_svc_message("get_history_reply",
                    list(self._history))
            case "get_mqtt_description":
                self.publish_own_svc_message("get_mqtt_description_reply",
                    self.get_mqtt_description())
            case "transcription" | "transcription_failed":
                # Ignore self-echo of announcements
                pass
            case _:
                log.warning("Ignoring unknown message '%s'", subtopic)

    def _on_mqtt_transcribe(self, msg):
        source, req_id = request_tags(msg)
        path = msg.get('wav_path', msg.get('path')) if isinstance(msg, dict) else None
        if not path:
            log.error("MQTT transcribe request has no path: %s", msg)
            self._publish_failure({'source': source, 'req_id': req_id, 'file': None}, "Request has no path")
            return
        # Run off MQTT thread — transcription is slow
        threading.Thread(
            target=self._transcribe_and_publish,
            args=(path, source, req_id), daemon=True).start()


service_runner(ZmwSpeechToText)
