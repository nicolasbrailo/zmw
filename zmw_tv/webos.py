"""Minimal LG webOS TV client, over its SSAP API (JSON over a websocket on port 3000).

A client must pair once: it sends a registration request, the TV shows a prompt and, when someone accepts it, replies
with a client key. Later connections register with that key and skip the prompt.
"""
import contextlib
import json
import re
import socket

import websocket

from zzmw_lib.logs import build_logger

log = build_logger("WebOs")

# Newer webOS firmware only accepts wss on 3001 (self signed cert); our B7 (webOS 3.5) also accepts plain ws on 3000
WEBOS_PORT = 3000
CONNECT_TIMEOUT_SECS = 5

# Matches the client key in a TV message, to redact it from logs
_CLIENT_KEY_RE = re.compile(r'("client-key"\s*:\s*)"[^"]*"')

# The manifest LG signed for its Connect SDK; every webOS client reuses it, since without a valid signature the TV
# grants fewer permissions. Copied verbatim from aiowebostv (aiowebostv/handshake.py).
_SIGNATURE = (
    "eyJhbGdvcml0aG0iOiJSU0EtU0hBMjU2Iiwia2V5SWQiOiJ0ZXN0LXNpZ25pbm"
    "ctY2VydCIsInNpZ25hdHVyZVZlcnNpb24iOjF9.hrVRgjCwXVvE2OOSpDZ58hR"
    "+59aFNwYDyjQgKk3auukd7pcegmE2CzPCa0bJ0ZsRAcKkCTJrWo5iDzNhMBWRy"
    "aMOv5zWSrthlf7G128qvIlpMT0YNY+n/FaOHE73uLrS/g7swl3/qH/BGFG2Hu4"
    "RlL48eb3lLKqTt2xKHdCs6Cd4RMfJPYnzgvI4BNrFUKsjkcu+WD4OO2A27Pq1n"
    "50cMchmcaXadJhGrOqH5YmHdOCj5NSHzJYrsW0HPlpuAx/ECMeIZYDh6RMqaFM"
    "2DXzdKX9NmmyqzJ3o/0lkk/N97gfVRLW5hA29yeAwaCViZNCP8iC9aO0q9fQoj"
    "oa7NQnAtw=="
)

_REGISTRATION_PAYLOAD = {
    "forcePairing": False,
    "manifest": {
        "appVersion": "1.1",
        "manifestVersion": 1,
        "permissions": [
            "LAUNCH",
            "LAUNCH_WEBAPP",
            "APP_TO_APP",
            "CLOSE",
            "TEST_OPEN",
            "TEST_PROTECTED",
            "CONTROL_AUDIO",
            "CONTROL_DISPLAY",
            "CONTROL_INPUT_JOYSTICK",
            "CONTROL_INPUT_MEDIA_RECORDING",
            "CONTROL_INPUT_MEDIA_PLAYBACK",
            "CONTROL_INPUT_TV",
            "CONTROL_POWER",
            "CONTROL_TV_SCREEN",
            "READ_APP_STATUS",
            "READ_CURRENT_CHANNEL",
            "READ_INPUT_DEVICE_LIST",
            "READ_NETWORK_STATE",
            "READ_RUNNING_APPS",
            "READ_TV_CHANNEL_LIST",
            "WRITE_NOTIFICATION_TOAST",
            "READ_POWER_STATE",
            "READ_COUNTRY_INFO",
            "CONTROL_INPUT_TEXT",
            "CONTROL_MOUSE_AND_KEYBOARD",
            "READ_INSTALLED_APPS",
            "READ_SETTINGS",
        ],
        "signatures": [{"signature": _SIGNATURE, "signatureVersion": 1}],
        "signed": {
            "appId": "com.lge.test",
            "created": "20140509",
            "localizedAppNames": {
                "": "LG Remote App",
                "ko-KR": "리모컨 앱",
                "zxx-XX": "ЛГ Rэмotэ AПП",
            },
            "localizedVendorNames": {"": "LG Electronics"},
            "permissions": [
                "TEST_SECURE",
                "CONTROL_INPUT_TEXT",
                "CONTROL_MOUSE_AND_KEYBOARD",
                "READ_INSTALLED_APPS",
                "READ_LGE_SDX",
                "READ_NOTIFICATIONS",
                "SEARCH",
                "WRITE_SETTINGS",
                "WRITE_NOTIFICATION_ALERT",
                "CONTROL_POWER",
                "READ_CURRENT_CHANNEL",
                "READ_RUNNING_APPS",
                "READ_UPDATE_INFO",
                "UPDATE_FROM_REMOTE_APP",
                "READ_LGE_TV_INPUT_EVENTS",
                "READ_TV_CURRENT_TIME",
            ],
            "serial": "2f930e2d2cfe083771f68e4fe7bb07",
            "vendorId": "com.lge",
        },
    },
    "pairingType": "PROMPT",
}


class WebOsError(Exception):
    """Talking to the TV failed: TV unreachable, request refused, or no reply in time."""


class WebOsUnreachable(WebOsError):
    """Can't connect to the TV: it's probably off (or not at that IP)."""


class WebOsKeyRejected(WebOsError):
    """The TV doesn't accept our client key anymore (eg it was factory reset): pair again."""


def _redact(raw):
    # The client key is a credential: keep it out of the logs
    return _CLIENT_KEY_RE.sub(r'\1"<redacted>"', raw)


@contextlib.contextmanager
def _connection(ip, timeout_secs, timeout_error):
    """Websocket to the TV at `ip`; any failure talking to it is raised as WebOsError (`timeout_error` on timeout)."""
    try:
        # The TV closes the connection (1008 "invalid origin") if the handshake has an Origin header
        ws = websocket.create_connection(f"ws://{ip}:{WEBOS_PORT}/", timeout=CONNECT_TIMEOUT_SECS,
                                         suppress_origin=True)
    except (OSError, websocket.WebSocketException) as ex:
        raise WebOsUnreachable(f"Can't connect to TV at {ip}: {ex}") from ex

    try:
        ws.settimeout(timeout_secs)
        yield ws
    except websocket.WebSocketTimeoutException as ex:
        raise WebOsError(timeout_error) from ex
    except (OSError, websocket.WebSocketException, ValueError, KeyError) as ex:
        raise WebOsError(f"Talking to TV at {ip} failed: {ex}") from ex
    finally:
        ws.close()


def _send(ws, ip, msg):
    raw = json.dumps(msg)
    log.debug("TV %s <- %s", ip, _redact(raw))
    ws.send(raw)


def _recv(ws, ip):
    raw = ws.recv()
    if not raw:
        # websocket-client returns an empty string when the TV sends a close frame
        log.debug("TV %s -> close frame", ip)
        raise WebOsError("TV closed the connection")
    log.debug("TV %s -> %s", ip, _redact(raw))
    return json.loads(raw)


def _register_msg(client_key=None):
    payload = dict(_REGISTRATION_PAYLOAD)
    if client_key is not None:
        payload["client-key"] = client_key
    return {"type": "register", "id": "register_0", "payload": payload}


def is_reachable(ip, timeout_secs):
    """Whether the TV at `ip` accepts connections on its API port, ie whether it's on. An off TV doesn't refuse
    connections, it doesn't answer at all (not even ARP): when it's off, this takes `timeout_secs`."""
    try:
        with socket.create_connection((ip, WEBOS_PORT), timeout=timeout_secs):
            return True
    except OSError:
        return False


def pair(ip, timeout_secs):
    """Request pairing with the TV at `ip`, which shows a prompt on screen. Blocks until someone accepts it (returns the
    client key) or rejects it, or `timeout_secs` go by (raises WebOsError)."""
    with _connection(ip, timeout_secs, f"Nobody accepted the prompt on the TV in {timeout_secs} seconds") as ws:
        _send(ws, ip, _register_msg())
        while True:
            msg = _recv(ws, ip)
            if msg.get("type") == "registered":
                return msg["payload"]["client-key"]
            if msg.get("type") == "error":
                raise WebOsError(f"TV refused pairing: {msg.get('error', 'unknown error')}")
            # Anything else (eg a "response" with pairingType PROMPT) means the TV is showing the prompt: keep waiting


def request(ip, client_key, uri, payload=None):
    """Send an SSAP request (eg ssap://system/turnOff) to the TV at `ip`, registering with `client_key`. Returns the
    reply's payload. Raises WebOsKeyRejected if the TV doesn't accept the key, WebOsError on any other failure."""
    with _connection(ip, CONNECT_TIMEOUT_SECS, f"TV at {ip} didn't reply to {uri}") as ws:
        _send(ws, ip, _register_msg(client_key))
        while True:
            msg = _recv(ws, ip)
            if msg.get("type") == "registered":
                break
            if msg.get("type") == "error":
                raise WebOsError(f"TV refused registration: {msg.get('error', 'unknown error')}")
            if msg.get("payload", {}).get("pairingType") == "PROMPT":
                # The TV forgot our key, and is showing a pairing prompt for this connection instead
                raise WebOsKeyRejected("The TV doesn't accept our client key anymore: enroll again")

        _send(ws, ip, {"type": "request", "id": "request_0", "uri": uri, "payload": payload or {}})
        while True:
            msg = _recv(ws, ip)
            if msg.get("id") != "request_0":
                continue
            if msg.get("type") == "error":
                raise WebOsError(f"TV refused {uri}: {msg.get('error', 'unknown error')}")
            return msg.get("payload", {})
