"""An LG webOS TV: its pairing and network state, on top of the stateless webos and utils layers."""
import re
import threading
import time

from zzmw_lib.logs import build_logger
from zzmw_lib.runtime_state_cache import runtime_state_cache_get, runtime_state_cache_set

from utils import discover_ip, wake
from webos import is_reachable, pair, request, WebOsError, WebOsKeyRejected, WebOsUnreachable

log = build_logger("Tv")

# How long to wait for someone to accept the pairing prompt on the TV
PAIRING_TIMEOUT_SECS = 60
# After powering on the TV with WoL to send it a command: how long to wait for it to come up, and how often to retry
WAKE_TIMEOUT_SECS = 45
WAKE_RETRY_SECS = 3
# How long a power check waits for the TV to answer. An off TV doesn't answer at all, so then a check takes this long
POWER_CHECK_TIMEOUT_SECS = 1
# After powering off the TV, report it as off for this long, while it shuts down (it may still answer meanwhile)
POWER_OFF_SETTLE_SECS = 20


class Tv:
    """An LG webOS TV, identified by its MAC. Commands return None on success, else an error message (also logged)."""

    def __init__(self, alias, mac, app_shortcuts=None):
        # Normalized: it's also part of this TV's keys in the runtime state cache
        self._mac = mac.lower().replace("-", ":")
        # For logs
        self._name = f"{alias} ({self._mac})"
        # Apps to offer quick launch for (eg as UI buttons), as [{package, name}]
        self._app_shortcuts = [{'package': app['package'], 'name': app['name']} for app in app_shortcuts or []]
        # Persisted across restarts: the client key the TV gave us when pairing, and its last IP. The last IP is needed
        # because the ARP table may not have it (eg right after WoL, before we talk to the TV)
        self._client_key_cache_key = f"tv_client_key_{self._mac}"
        self._last_ip_cache_key = f"tv_last_ip_{self._mac}"
        self._lock = threading.Lock()
        self._client_key = runtime_state_cache_get(self._client_key_cache_key)
        self._enrolling = False
        self._enroll_error = None
        self._last_ip = runtime_state_cache_get(self._last_ip_cache_key)
        # Whether the TV is on: "on", "off" or "unknown" (eg we don't know its IP), as of the last check_power
        self._checked_power = "unknown"
        # (power, until): reported instead of _checked_power for a while after a power command, while the TV changes
        self._power_override = None

    def get_state(self):
        """Whether the TV is on, whether we're paired with it, the status of an ongoing/failed pairing, and its app
        shortcuts."""
        return {
            "power": self._get_power(),
            "enrolled": self._client_key is not None,
            "enrolling": self._enrolling,
            "enroll_error": self._enroll_error,
            "app_shortcuts": self._app_shortcuts,
        }

    def enroll(self):
        """Pair with the TV, in the background: the TV shows a prompt that someone must accept with the remote. Returns
        right away; poll get_state for the result. No-op if already paired, or pairing."""
        with self._lock:
            if self._client_key is not None or self._enrolling:
                return
            self._enrolling = True
            self._enroll_error = None
        threading.Thread(target=self._enroll_bg, daemon=True).start()

    def _enroll_bg(self):
        error = "Unexpected error, see logs"
        try:
            error = self._try_pair()
        finally:
            with self._lock:
                self._enrolling = False
                self._enroll_error = error

    def _try_pair(self):
        """Pair with the TV and save its client key. Returns None on success, else an error message."""
        try:
            ip = self._find_ip()
            log.info("Requesting pairing with TV %s at %s, waiting for someone to accept the prompt on the TV",
                     self._name, ip)
            key = pair(ip, PAIRING_TIMEOUT_SECS)
        except WebOsError as ex:
            log.warning("Pairing with TV %s failed: %s", self._name, ex)
            return str(ex)

        runtime_state_cache_set(self._client_key_cache_key, key)
        self._client_key = key
        log.info("Paired with TV %s at %s", self._name, ip)
        return None

    def check_power(self):
        """Check whether the TV is on, for get_state. Blocks up to POWER_CHECK_TIMEOUT_SECS: call it periodically, in
        the background."""
        try:
            ip = self._find_ip()
        except WebOsUnreachable:
            ip = None
        if ip is None:
            self._set_checked_power("unknown")
        else:
            self._set_checked_power("on" if is_reachable(ip, POWER_CHECK_TIMEOUT_SECS) else "off")

    def _set_checked_power(self, power):
        with self._lock:
            self._checked_power = power
            if power == "on" and self._power_override is not None and self._power_override[0] == "unknown":
                # It came up after a WoL: no need to wait for the override to expire
                self._power_override = None

    def _override_power(self, power, secs):
        with self._lock:
            self._power_override = (power, time.monotonic() + secs)

    def _get_power(self):
        with self._lock:
            if self._power_override is not None and time.monotonic() < self._power_override[1]:
                return self._power_override[0]
            return self._checked_power

    def power_on(self):
        """Power on the TV via Wake-on-LAN. Fire and forget: there's no confirmation the TV woke up."""
        self._wake()

    def _wake(self):
        """Send a WoL to the TV. Until a power check sees it come up (or WAKE_TIMEOUT_SECS go by), its power is
        unknown: it may be booting, or WoL may not have worked."""
        self._override_power("unknown", WAKE_TIMEOUT_SECS)
        wake(self._mac)

    def power_off(self):
        """Power off the TV."""
        error = self._request("ssap://system/turnOff")
        if error is None:
            self._override_power("off", POWER_OFF_SETTLE_SECS)
        return error

    def select_input(self, input_name):
        """Switch the TV to `input_name` (eg 'hdmi-1'), powering it on first if it's off. Blocks until done, which can
        take a while if the TV needs to boot."""
        match = re.fullmatch(r"hdmi-(\d)", str(input_name).lower())
        if match is None:
            log.warning("Can't select TV input '%s': unknown input", input_name)
            return f"Unknown input '{input_name}', expected eg 'hdmi-1'"
        return self._request("ssap://tv/switchInput", {"inputId": f"HDMI_{match[1]}"}, wake_tv=True)

    def launch_app(self, package):
        """Launch the app `package` (eg 'netflix'; see list_apps), powering on the TV first if it's off. Blocks until
        done, which can take a while if the TV needs to boot. Fails if the app isn't installed."""
        return self._request("ssap://system.launcher/launch", {"id": package}, wake_tv=True)

    def list_apps(self):
        """Apps installed in the TV, that it can launch. Returns ([{'id', 'title'}...], None), or (None, error)."""
        reply, error = self._request_reply("ssap://com.webos.applicationManager/listLaunchPoints")
        if error is not None:
            return None, error
        apps = [{'id': lp.get('id'), 'title': lp.get('title')} for lp in reply.get('launchPoints', [])]
        return apps, None

    def _find_ip(self):
        """The TV's IP, from the ARP table or the last one we saw. Raises WebOsUnreachable if we don't know it."""
        ip = discover_ip(self._mac) or self._last_ip
        if ip is None:
            raise WebOsUnreachable(f"Can't find the TV on the network (no ARP entry for {self._mac}). Is it on?")
        if ip != self._last_ip:
            self._last_ip = ip
            runtime_state_cache_set(self._last_ip_cache_key, ip)
        return ip

    def _request(self, uri, payload=None, wake_tv=False):
        """_request_reply(), for requests whose reply we don't need. Returns None on success, else an error message."""
        return self._request_reply(uri, payload, wake_tv)[1]

    def _request_reply(self, uri, payload=None, wake_tv=False):
        """Send an SSAP request to the TV. Returns (reply payload, None) on success, else (None, error message); errors
        are also logged. If the TV doesn't accept our client key anymore, forgets it, so the UI offers to enroll again.
        With `wake_tv`, if the TV is unreachable, powers it on and retries until it comes up (blocks up to
        WAKE_TIMEOUT_SECS).
        Every request to the TV must go through here, never webos.request() directly, so a deauth is always handled."""
        key = self._client_key
        if key is None:
            return None, "Not paired with the TV: enroll first"

        try:
            if wake_tv:
                reply = self._request_waking_tv(key, uri, payload)
            else:
                reply = request(self._find_ip(), key, uri, payload)
        except WebOsKeyRejected as ex:
            log.warning("TV %s rejected our client key, forgetting it: %s", self._name, ex)
            return None, self._on_deauth(key)
        except WebOsError as ex:
            log.warning("Request %s to TV %s failed: %s", uri, self._name, ex)
            return None, str(ex)
        # It answered, so it's on
        self._set_checked_power("on")
        return reply, None

    def _request_waking_tv(self, key, uri, payload):
        """webos.request(), but if the TV is unreachable (ie off), power it on and retry until it comes up."""
        try:
            return request(self._find_ip(), key, uri, payload)
        except WebOsUnreachable as ex:
            log.info("TV %s seems off (%s): powering it on, will wait up to %ss for it to come up to send %s",
                     self._name, ex, WAKE_TIMEOUT_SECS, uri)

        self._wake()
        deadline = time.monotonic() + WAKE_TIMEOUT_SECS
        while True:
            time.sleep(WAKE_RETRY_SECS)
            try:
                return request(self._find_ip(), key, uri, payload)
            except WebOsKeyRejected:
                raise
            except WebOsError as ex:
                # While booting, the TV may refuse connections, or accept them but not serve requests yet: retry all
                if time.monotonic() > deadline:
                    raise WebOsError(f"TV didn't come up {WAKE_TIMEOUT_SECS}s after powering it on: {ex}") from ex
                log.debug("TV %s not up yet, will retry %s: %s", self._name, uri, ex)

    def _on_deauth(self, rejected_key):
        """The TV doesn't accept `rejected_key` anymore: forget it, and tell the user (via get_state) to enroll again.
        Returns the error message for the request that found out."""
        with self._lock:
            if self._client_key != rejected_key:
                # A request with an old key raced with a new pairing: keep the new key
                return "The TV rejected an old pairing; it's been replaced, try again"
            self._client_key = None
            self._enroll_error = ("The TV doesn't accept our pairing anymore (eg it was factory reset, or this device "
                                  "was removed from its list of connected devices). Enroll again, with the TV on.")
            runtime_state_cache_set(self._client_key_cache_key, None)
            return self._enroll_error
