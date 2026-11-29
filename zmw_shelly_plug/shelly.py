"""Shelly Gen2 device API client."""
import json
import threading
from json.decoder import JSONDecodeError

from requests import post
from requests.exceptions import RequestException
from requests.auth import HTTPDigestAuth

# Docs https://shelly-api-docs.shelly.cloud/gen2/0.14/Devices/ShellyPlusPlugUK/
# Some code stolen from https://github.com/Jan200101/ShellyPy


class ShellyGen2:
    """Base client for Shelly Gen2 devices."""

    def __init__(self, host, port="80", login=None, timeout=5):
        self._host = host
        self._port = port
        self._timeout = timeout
        if login is None:
            login = {}
        self._credentials = (login.get("username", ""), login.get("password", ""))
        self._payload_id = 1

        self._last_status = None
        self._last_cfg = None

    def post(self, endpoint, values=None):
        """Send RPC request to device."""
        url = f"http://{self._host}:{self._port}/rpc"

        self._payload_id += 1
        payload_id = self._payload_id
        payload = {
            "jsonrpc": "2.0",
            "id": payload_id,
            "method": endpoint,
        }

        if values:
            payload["params"] = values

        credentials = None
        try:
            credentials = HTTPDigestAuth('admin', self._credentials[1])
        except IndexError:
            pass

        response = post(url, auth=credentials, json=payload, timeout=self._timeout)
        if response.status_code == 401:
            raise PermissionError()
        if response.status_code == 404:
            raise LookupError(f"{endpoint} not found")

        try:
            response_data = response.json()
        except JSONDecodeError as exc:
            raise ValueError("Unexpected response: can't decode JSON") from exc

        if "error" in response_data:
            error_code = response_data["error"].get("code", None)
            error_message = response_data["error"].get("message", "")

            if error_code == 401:
                raise PermissionError(error_message)
            if error_code == 404:
                raise LookupError(error_message)
            raise ValueError(f"{error_code}: {error_message}")

        if response_data["id"] != payload_id:
            raise KeyError("invalid payload id was returned")

        return response_data.get("result", {})

    def test_invoke(self, method):
        """Invoke method and return JSON response for testing."""
        res = self.post(method)
        return json.dumps(res, indent=2)

class ShellyPlug(ShellyGen2):
    """Client for Shelly smart plug devices."""

    def __init__(self, host, *args, **kwargs):
        super().__init__(host, *args, **kwargs)
        self._host = host
        self._stats = None
        self._device_cfg = {}
        self._cfg_fetch_lock = threading.Lock()
        self.update_device_config()

    def update_device_config(self):
        """Fetch and cache device configuration in the background. On failure, keeps the last known config."""
        if not self._cfg_fetch_lock.acquire(blocking=False):
            # A fetch is already in flight
            return

        def _f():
            try:
                self._device_cfg = self.post("Switch.GetConfig", {"id": 0})
            except (RequestException, PermissionError, LookupError, ValueError, KeyError):
                pass
            finally:
                self._cfg_fetch_lock.release()

        thread = threading.Thread(target=_f, daemon=True)
        thread.start()

    def get_host(self):
        """Return the host this client talks to."""
        return self._host

    def get_name(self):
        """Return the name configured in the device, or None if it's not known yet (or the device has none)."""
        name = self._device_cfg.get("name")
        if not name:
            self.update_device_config()
            return None
        return name

    def get_stats_bg(self):
        """ Same as get_stats, but will return last cached stats and then fetch new ones in the background """
        cached_stats = self._stats
        thread = threading.Thread(target=self.get_stats, daemon=True)
        thread.start()
        return cached_stats

    def get_stats(self):
        """Return current device statistics."""
        try:
            stats = self.post("Shelly.GetStatus")
        except (RequestException, PermissionError, LookupError, ValueError, KeyError):
            stats = {"online": False}
        switch = stats.get("switch:0", {})
        sys_stats = stats.get("sys", {})
        wifi = stats.get("wifi", {})

        self._stats = {
            "device_name": self.get_name(),
            "powered_on": switch.get("output"),
            "active_power_watts": switch.get("apower"),
            "voltage_volts": switch.get("voltage"),
            "current_amps": switch.get("current"),
            "temperature_c": switch.get("temperature", {}).get("tC"),
            "lifetime_energy_use_watt_hour": switch.get("aenergy", {}).get("total"),
            "last_minute_energy_use_watt_hour": switch.get("aenergy", {}).get("by_minute", [None])[0],
            "device_current_time": sys_stats.get("time"),
            "device_uptime": sys_stats.get("uptime"),
            "device_ip": wifi.get("sta_ip"),
            "online": "sta_ip" in wifi,
        }
        return self._stats
