import os
import signal
import pathlib
import threading
import time

from sonos_helpers import *
import json
import requests
import soco
from flask import request
from flask_sock import Sock
from simple_websocket import ConnectionClosed

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger

log = build_logger("ZmwSonosCtrl")

_SPOTIFY_TIMEOUT_MSG = "Spotify state timeout. Service is down or unauthenticated"

def _get_spotify_uri(spotify_context):
    """Context URI from a ZmwSpotify get_runtime_state_reply, or None.
    media_info and context may be present but None (nothing playing, request failed, no context)."""
    media_info = (spotify_context or {}).get("media_info") or {}
    return (media_info.get("context") or {}).get("uri")

class ZmwSonosCtrl(ZmwMqttService):
    """Service to manage Sonos speaker groups and audio source selection."""

    def __init__(self, cfg, www, sched):
        super().__init__(cfg, svc_topic="zmw_sonos_ctrl", scheduler=sched, svc_deps=['ZmwSpotify'])
        self._cfg = cfg

        # Last known coordinator
        self._last_active_coord = None

        # Cache for Spotify state
        self._spotify_context = None
        self._spotify_ready = threading.Event()

        # Track if a hijack request is in progress
        self._hijack_in_progress = threading.Lock()

        # Set up www directory and endpoints
        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)

        www.serve_url('/get_sonos_play_uris', get_all_sonos_playing_uris)
        www.serve_url('/ls_speakers', lambda: list(ls_speakers().keys()))
        www.serve_url('/get_runtime_state', get_all_sonos_state)
        www.serve_url('/stop_all_playback', self._stop_all, methods=['PUT'])
        www.serve_url('/get_spotify_context', self._www_get_spotify_context)
        www.serve_url('/volume', self._set_volume, methods=['PUT'])
        www.serve_url('/play_pause', self._play_pause, methods=['PUT'])
        www.serve_url('/volume_up', self._volume_up, methods=['PUT', 'GET'])
        www.serve_url('/volume_down', self._volume_down, methods=['PUT', 'GET'])
        www.serve_url('/next_track', self._next_track, methods=['PUT', 'GET'])
        www.serve_url('/prev_track', self._prev_track, methods=['PUT', 'GET'])

        # Initialize WebSocket support
        self._sock = Sock(www)
        self._sock.route('/spotify_hijack')(self._ws_spotify_hijack)
        self._sock.route('/line_in_requested')(self._ws_line_in_requested)
        # TODO: Add a WS endpoint to stream updates from Spotify, so it lists the playing media in the UI

    def get_service_alerts(self):
        """Speakers that stopped answering (dead, unplugged, or moved by DHCP) in the last minute."""
        return get_unreachable_speaker_alerts()

    def _ws_spotify_hijack(self, ws):
        try:
            # Expected speakers_cfg = {"Baticocina": {"vol": 14}, "BatiDiscos": {"vol": 50}...}
            speakers_cfg = json.loads(ws.receive())
        except ConnectionClosed:
            log.info("WebSocket closed before receiving data")
            return
        except json.JSONDecodeError as ex:
            ws.send(f"Error: Invalid request - {ex}")
            return

        self._do_spotify_hijack(speakers_cfg, ws.send)

    def _spotify_hijack_or_toggle_play(self, speakers_cfg, status_cb=None):
        if status_cb is None:
            status_cb = lambda msg: log.info(msg)

        if not self._last_active_coord:
            return self._do_spotify_hijack(speakers_cfg, status_cb)

        try:
            transport_state = self._last_active_coord.get_current_transport_info()['current_transport_state']
        except soco.exceptions.SoCoException as ex:
            log.warning("Failed to get transport state: %s", ex)
            transport_state = None

        if transport_state == 'PLAYING':
            self._last_active_coord.pause()
            status_cb("Paused playback")
            log.info("Paused playback on %s", self._last_active_coord.player_name)
            return
        elif transport_state == 'PAUSED_PLAYBACK':
            self._last_active_coord.play()
            status_cb("Resumed playback")
            log.info("Resumed playback on %s", self._last_active_coord.player_name)
            return

        # Coordinator reports stopped, or unknown state: assume the user wants to start playback again
        self._do_spotify_hijack(speakers_cfg, status_cb)

    def _do_spotify_hijack(self, speakers_cfg, status_cb=None):
        """Core logic for Spotify hijack, usable from WebSocket or MQTT."""
        if status_cb is None:
            status_cb = lambda msg: log.info(msg)

        if not self._hijack_in_progress.acquire(blocking=False):
            status_cb("Error: A hijack request is already in progress")
            return

        try:
            log.info("User requests to hijack Spotify to %s", speakers_cfg)
            spotify_context = self._get_spotify_context(status_cb)
            spotify_uri = _get_spotify_uri(spotify_context)
            if spotify_uri is None:
                log.info("User requested Spotify-hijack, but I can't find Spotify playing anything")
                return
            track_num = spotify_context.get("media_info", {}).get("current_track", None)
            # TODO: This gives the track offset from the album, but not from the playlist. For playlists, this will jump at a random spot.
            # zmw_spotify needs to provide a playlist_track_offset and also an album_track_offset
            # TODO: Read magic URI from config
            self._last_active_coord = sonos_hijack_spotify(speakers_cfg, spotify_uri, track_num,
                                                           "sid=9&flags=8232&sn=6", status_cb)
        finally:
            self._hijack_in_progress.release()

    def _get_spotify_context(self, status_cb=None):
        """Get Spotify context, using status_cb to report progress. Returns None on timeout."""
        if status_cb is None:
            status_cb = lambda msg: log.info(msg)
        status_cb("Requesting Spotify state...")
        self._spotify_ready.clear()
        self.message_svc("ZmwSpotify", "get_runtime_state", {})
        if not self._spotify_ready.wait(timeout=5):
            status_cb("Error! Timeout waiting for Spotify state.")
            return None
        return self._spotify_context

    def _www_get_spotify_context(self):
        ctx = self._get_spotify_context()
        if ctx is None:
            return _SPOTIFY_TIMEOUT_MSG, 504
        return ctx

    def _ws_line_in_requested(self, ws=None):
        ws.send("UNIMPLEMENTED YET")
        log.error("line-in request not implemented yet")

    def _on_coordinator(self, action, fn):
        """Run fn(coordinator) against the last known coordinator.

        The coordinator is a SoCo object we cached earlier, so it may be a speaker that has since been
        switched off or moved by DHCP. Every access to it is a network call (even .group), so failures are
        logged and alerted instead of propagating to the www/mqtt caller as a 500.
        """
        coord = self._last_active_coord
        if coord is None:
            log.info("%s requested, but no coordinator known", action)
            return {}

        try:
            fn(coord)
            # ip_address is a local attribute; player_name would be another call to a speaker we just used
            log.info("%s on group coordinated by %s", action, coord.ip_address)
        except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
            log_speaker_query_failure(action, coord.ip_address, ex)
        return {}

    def _stop_all(self):
        log.info("Stop-all request: will stop Spotify and all playing Sonos groups")
        self.message_svc("ZmwSpotify", "stop", {})
        # Ask the network what's playing instead of trusting _last_active_coord: that's only known if this process
        # started the playback, so it's lost on restart and never set for music started from the Sonos app.
        sonos_stop_all()
        return {}

    def _set_volume(self):
        # This sets the volume of all requested speakers, even if they are not part of the coordinator
        # group. This is because the user needs to manually select the speakers to operate on.
        vol_cfg = request.get_json()
        devs = ls_speakers()
        for spk_name, volume in vol_cfg.items():
            if spk_name not in devs:
                log.warning("Speaker %s not found", spk_name)
                continue
            sonos_set_volume(devs[spk_name], spk_name, volume)
        return {}

    def _play_pause(self):
        # Expects {"speaker": "name"}, and toggles the group that speaker is in
        name = (request.get_json(silent=True) or {}).get('speaker')
        if not name:
            return {"error": "Missing 'speaker'"}, 400
        new_state = sonos_toggle_play(name)
        if new_state is None:
            return {"error": f"Can't toggle playback on {name}"}, 502
        return {"transport_state": new_state}

    def _volume_up(self, vol=5):
        return self._on_coordinator('turn volume up', lambda coord: sonos_adjust_volume_all(coord.group.members, vol))

    def _volume_down(self, vol=5):
        return self._on_coordinator('turn volume down', lambda coord: sonos_adjust_volume_all(coord.group.members, -vol))

    def _next_track(self):
        return self._on_coordinator('skip to next track', lambda coord: coord.next())

    def _prev_track(self):
        return self._on_coordinator('skip to previous track', lambda coord: coord.previous())

    def get_runtime_state(self):
        state = get_all_sonos_state()
        return {**state, "speaker_names": sorted(s['speaker_info']['zone_name'] for s in state.get('speakers', []))}

    def on_service_received_message(self, subtopic, msg):
        if subtopic.endswith('_reply'):
            return
        # MQTT messages for this service are processed in a background thread, so that we can free up the mqtt thread
        # and reply to other mqtt messages/send other mqtt messages from this service
        threading.Thread(
            target=self._handle_mqtt_message,
            args=(subtopic, msg),
            daemon=True
        ).start()

    def _handle_mqtt_message(self, subtopic, msg):
        match subtopic:
            case "prev_track":
                self._prev_track()
            case "next_track":
                self._next_track()
            case "volume_up":
                self._volume_up(msg.get('vol', 5))
            case "volume_down":
                self._volume_down(msg.get('vol', 5))
            case "spotify_hijack":
                log.info("MQTT request: Spotify hijack")
                self._do_spotify_hijack(msg)
            case "spotify_hijack_or_toggle_play":
                log.info("MQTT request: Spotify hijack or toggle play")
                self._spotify_hijack_or_toggle_play(msg)
            case "pause":
                if not msg.get('speakers'):
                    log.warning("pause requires a list of 'speakers' in payload")
                    return
                log.info("MQTT request: pause %s", msg['speakers'])
                sonos_pause(msg['speakers'])
            case "stop_all":
                log.info("MQTT request: stop all")
                self._stop_all()
            case "get_runtime_state":
                self.publish_own_svc_message("get_runtime_state_reply", self.get_runtime_state())
            case "ls_speakers":
                self.publish_own_svc_message("ls_speakers_reply",
                    list(ls_speakers().keys()))
            case "get_sonos_play_uris":
                self.publish_own_svc_message("get_sonos_play_uris_reply",
                    get_all_sonos_playing_uris())
            case "get_spotify_context":
                ctx = self._get_spotify_context()
                self.publish_own_svc_message("get_spotify_context_reply",
                    ctx if ctx is not None else {"error": _SPOTIFY_TIMEOUT_MSG})
    def on_dep_published_message(self, svc_name, subtopic, msg):
        """Handle messages from dependent services."""
        if svc_name == "ZmwSpotify" and subtopic == "get_runtime_state_reply":
            if msg is None:
                log.error("Bad message form ZmwSpotify")
                self._spotify_context = {}
                self._spotify_ready.set()
                return
            if "is_authenticated" in msg and not msg["is_authenticated"]:
                log.warning("ZMWSpotify running, but not authenticated")
                self._spotify_context = {}
                self._spotify_ready.set()
                return
            log.info("Received Spotify state")
            self._spotify_context = msg
            spotify_uri = _get_spotify_uri(msg)
            if spotify_uri:
                log.info("Spotify published playlist URI: %s", spotify_uri)
            else:
                # Spotify not playing media, or doesn't expose media URI
                log.debug("Received media_info: %s", msg.get("media_info"))
            self._spotify_ready.set()



## XXX    def _switch_to_line_in(self, coordinator, line_in_source=None):
## XXX        """Switch the speaker group to line-in source."""
## XXX        if coordinator is None:
## XXX            log.error("No coordinator to switch to line-in")
## XXX            return False
## XXX        try:
## XXX            if line_in_source:
## XXX                # Play line-in from a specific speaker (e.g., Sonos Port)
## XXX                coordinator.switch_to_line_in(source=line_in_source)
## XXX            else:
## XXX                coordinator.switch_to_line_in()
## XXX            log.info("Switched %s to line-in", coordinator.player_name)
## XXX            return True
## XXX        except soco.exceptions.SoCoException as ex:
## XXX            log.error("Failed to switch to line-in: %s", ex)
## XXX            return False

service_runner(ZmwSonosCtrl)
