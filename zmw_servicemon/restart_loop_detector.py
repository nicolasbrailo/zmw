"""Detect units that systemd keeps restarting (crash loops), local and remote."""
import threading
import time
from collections import deque

from zzmw_lib.logs import build_logger

from journal_tail import JournalTail
from systemd_runs import RESTART_SCHEDULED, RUN_FAILED

log = build_logger("RestartLoopDetector")

# How often to look for loops that ended
_CHECK_INTERVAL_SECS = 60

class RestartLoopDetector:
    """Follows what systemd logs about the units it's asked to monitor, and tells when one is crash-looping: systemd
    restarted it automatically (Restart=; a manual restart doesn't count) at least `restarts` times within
    `window_mins`. A loop ends after a whole window without an automatic restart. It reads the journal from a window
    back, so it also finds loops that began before it was watching a unit (eg servicemon restarted mid-loop).

    on_loop(service, msg) is called when a unit starts looping, with a message saying so. Units are named as
    journal_tail.entry_service_name does ("foo", "hostname/foo")."""

    def __init__(self, restarts, window_mins, on_loop):
        self._restarts = restarts
        self._window_secs = window_mins * 60
        self._on_loop = on_loop
        self._lock = threading.Lock()  # The journal tail and the check thread both update the units
        # Per unit: times of its automatic restarts in the window, of the last one, its last failure as
        # (time, result, for the message), and whether it's looping
        self._units = {}
        self._tail = JournalTail(on_entry=self._on_entry, unit_events=(RESTART_SCHEDULED, RUN_FAILED),
                                 replay_mins=window_mins)
        self._check_thread = None
        self._stop_event = threading.Event()

    def monitor_unit(self, service_name):
        """ Watch this host's service_name """
        self._tail.monitor_unit(service_name)
        self._start_checking()

    def monitor_remote_unit(self, hostname, service_name):
        """ Watch hostname's service_name, whose journal is uploaded here (see JournalTail.monitor_remote_unit) """
        self._tail.monitor_remote_unit(hostname, service_name)
        self._start_checking()

    def looping(self):
        """Looping units, as {service: {'restarts': automatic restarts in the window, 'mins': minutes between the
        first and last of those, 'last_result': how its last run failed (eg 'exit-code'), or None}}"""
        with self._lock:
            return {service: self._loop(unit) for service, unit in self._units.items() if unit['looping']}

    def alerts(self):
        """ A message for each looping unit """
        return [f"{service} is crash-looping: {_describe(loop)}" for service, loop in self.looping().items()]

    def stop(self):
        self._stop_event.set()
        self._tail.stop()
        if self._check_thread is not None:
            self._check_thread.join(timeout=5)

    def _start_checking(self):
        with self._lock:
            if self._check_thread is not None:
                return
            self._check_thread = threading.Thread(target=self._check_loop, daemon=True)
            self._check_thread.start()

    def _check_loop(self):
        while not self._stop_event.wait(_CHECK_INTERVAL_SECS):
            self._check()

    def _on_entry(self, service, entry):
        """ A message systemd logged about service, from the journal tail """
        with self._lock:
            started = self._add(service, entry)
            loop = self._loop(self._units[service]) if started else None
        if started:
            # Runs in the journal thread, which stops for good if this raises
            try:
                self._on_loop(service, f"{service} is crash-looping: {_describe(loop)}")
            except Exception: # pylint: disable=broad-exception-caught
                log.error("Error in restart loop callback for %s", service, exc_info=True)

    def _check(self, now=None):
        """ Ends the loops of units that went a whole window without an automatic restart """
        now = time.time() if now is None else now
        with self._lock:
            for unit in self._units.values():
                restarts = unit['restarts']
                while restarts and restarts[0] < now - self._window_secs:
                    restarts.popleft()
                if not restarts:
                    unit['looping'] = False

    def _add(self, service, entry):
        """Record an entry; True if service just started looping"""
        unit = self._units.setdefault(
            service, {'restarts': deque(), 'last_restart': None, 'failed': None, 'looping': False})
        msg_time = entry['__REALTIME_TIMESTAMP'].timestamp()
        msg_id = entry.get('MESSAGE_ID')
        if msg_id == RUN_FAILED:
            if unit['failed'] is None or msg_time > unit['failed'][0]:
                unit['failed'] = (msg_time, entry.get('UNIT_RESULT', 'failed'))
            return False
        if msg_id != RESTART_SCHEDULED:
            return False
        if unit['last_restart'] is not None and msg_time <= unit['last_restart']:
            # Already seen: the tail replays the last window each time it restarts
            return False
        unit['last_restart'] = msg_time
        restarts = unit['restarts']
        restarts.append(msg_time)
        while restarts[0] < msg_time - self._window_secs:
            restarts.popleft()
        if unit['looping'] or len(restarts) < self._restarts:
            return False
        unit['looping'] = True
        return True

    @staticmethod
    def _loop(unit):
        restarts = unit['restarts']
        return {
            'restarts': len(restarts),
            'mins': (restarts[-1] - restarts[0]) / 60 if restarts else 0,
            'last_result': unit['failed'][1] if unit['failed'] is not None else None,
        }

def _describe(loop):
    desc = f"{loop['restarts']} automatic restarts in {max(1, round(loop['mins']))} min"
    if loop['last_result'] is not None:
        desc += f", last run failed with '{loop['last_result']}'"
    return desc
