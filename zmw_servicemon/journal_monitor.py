"""Systemd journal monitoring for service errors."""
import itertools
import os
import re
import signal
import subprocess
import threading
import uuid
from datetime import datetime

from dateutil import parser
from systemd import id128, journal

from zzmw_lib.logs import build_logger

log = build_logger("JournalMonitor")

def _systemd_svc_exists(service_name):
    result = subprocess.run(['systemctl', 'list-unit-files', f'{service_name}.service'],
                            capture_output=True, text=True, check=False)
    return service_name in result.stdout

# journald stores every stdout/stderr line as INFO, unless it starts with a <N> prefix: docker compose stacks and
# programs that only log to a terminal never add one, so their errors look like INFO. For the units configured in
# recover_log_level, guess the level from explicit markers in the text (a log level field or token, not just any
# mention of "error"). Services we control should log with real levels instead (eg zzmw_lib's JournalHandler)
_COMPOSE_PREFIX = re.compile(r'^[\w.-]+\s+\|\s')  # "container_name   | " added by docker compose
_LEVEL = r'(?P<lvl>crit(?:ical)?|fatal|panic|err(?:or)?|warn(?:ing)?|wrn|ftl|crt)'
_TEXT_LEVEL_PATTERNS = [
    # Timestamp, then the level: python logging, Go log/slog, serilog ([12:00:00.000] [WRN]), winston ([...] error:)
    re.compile(r'^\[?\d[\d\-/:.,T +Z]*\]?\s+\[?' + _LEVEL + r'\]?(?:[:\s]|$)', re.I),
    # An uppercase level and a colon: pihole/FTL (... [54/T70] WARNING: ...), python's default format (ERROR:root:)
    re.compile(r'(?:^|\s)(?P<lvl>CRITICAL|FATAL|ERROR|WARNING):'),
    # Node/JS uncaught errors
    re.compile(r'^(?P<lvl>Error|Fatal|Warning): '),
    # Structured logs: JSON (caddy, zap, ...), logfmt, MongoDB's "s" severity field (I, W, E, F)
    re.compile(r'"(?:level|severity|lvl)"\s*:\s*"' + _LEVEL + '"', re.I),
    re.compile(r'\blevel=' + _LEVEL + r'\b', re.I),
    re.compile(r'"s"\s*:\s*"(?P<lvl>[WEF])"'),
]
# By the level's first letter: (c)rit, (f)atal, (p)anic, (e)rror, (w)arn
_LEVEL_PRIORITY = {'c': 2, 'f': 2, 'p': 2, 'e': 3, 'w': 4}

def effective_priority(entry):
    """Syslog priority of a journal entry: its PRIORITY, or for stdout/stderr lines left at the default INFO, the
    level written in the text, if any"""
    priority = entry.get('PRIORITY', 5)
    message = entry.get('MESSAGE')
    if priority != journal.LOG_INFO or entry.get('_TRANSPORT') != 'stdout' or not isinstance(message, str):
        return priority
    message = _COMPOSE_PREFIX.sub('', message, count=1)
    for pattern in _TEXT_LEVEL_PATTERNS:
        match = pattern.search(message)
        if match:
            return _LEVEL_PRIORITY.get(match.group('lvl')[0].lower(), priority)
    return priority

# What systemd (init.scope, with the unit in UNIT=) logs about each run of a unit, by MESSAGE_ID
_RUN_STARTING = uuid.UUID('7d4958e842da4a758f6c1cdc7b36dcc5')           # Starting foo.service...
_RUN_SUCCEEDED = uuid.UUID('7ad2d189f7e94e70a38c781354912448')          # foo.service: Deactivated successfully.
_RUN_FAILED = uuid.UUID('d9b373ed55a64feb8242e02dbe79a49c')             # foo.service: Failed with result 'exit-code'.
_RUN_DEPENDENCY_FAILED = uuid.UUID('be02cf6855d2428ba40df7e9d022f03d')  # Dependency failed for foo.service (not run)
# A run logs a handful of these: enough to find the start of the last one
_LAST_RUN_MAX_ENTRIES = 20

def last_run_from_entries(entries):
    """Last run of a unit, from systemd's messages about its runs (newest first), as {'time', 'result'}; result is
    'success', 'running', or why it failed (eg 'exit-code', 'dependency' if it never started). None if no run."""
    outcome = None
    for entry in entries:
        msg_id = entry.get('MESSAGE_ID')
        if msg_id == _RUN_STARTING:
            return {'time': entry['__REALTIME_TIMESTAMP'], 'result': outcome['result'] if outcome else 'running'}
        if outcome is not None:
            continue
        if msg_id == _RUN_SUCCEEDED:
            outcome = {'time': entry['__REALTIME_TIMESTAMP'], 'result': 'success'}
        elif msg_id == _RUN_FAILED:
            outcome = {'time': entry['__REALTIME_TIMESTAMP'], 'result': entry.get('UNIT_RESULT', 'failed')}
        elif msg_id == _RUN_DEPENDENCY_FAILED:
            return {'time': entry['__REALTIME_TIMESTAMP'], 'result': 'dependency'}
    # The start of the run is older than what we read: report when it ended
    return outcome

def get_last_runs(units):
    """Last run (see last_run_from_entries) of each (hostname, service_name), hostname None for this host, read from
    the journal. Returns {(hostname, service_name): {'time': ISO time, 'result': ...} or None}"""
    reader = journal.Reader(flags=0)  # flags=0: remote journals (systemd-journal-remote) too
    runs = {}
    try:
        for hostname, service_name in units:
            reader.flush_matches()
            if hostname is None:
                reader.this_machine()
            else:
                reader.add_match(_HOSTNAME=hostname)
            reader.add_match(_SYSTEMD_UNIT='init.scope', UNIT=f'{service_name}.service')
            for msg_id in (_RUN_STARTING, _RUN_SUCCEEDED, _RUN_FAILED, _RUN_DEPENDENCY_FAILED):
                reader.add_match(MESSAGE_ID=msg_id.hex)
            reader.seek_tail()
            newest_first = itertools.islice(iter(reader.get_previous, {}), _LAST_RUN_MAX_ENTRIES)
            run = last_run_from_entries(newest_first)
            if run is not None:
                run['time'] = run['time'].astimezone().isoformat()
            runs[(hostname, service_name)] = run
    finally:
        reader.close()
    return runs

class JournalMonitor:
    """Monitors systemd journal for warnings and errors from specified services"""

    def __init__(self, max_errors, on_error_logged, own_service_name,
                 rate_limit_window_mins=5, recover_log_level=()):
        """
        Initialize the journal monitor.

        Args:
            max_errors: Maximum number of recent errors to store
            on_error_logged: Callback function called when a warning or error log is found.
            own_service_name: Name of this service to exclude from monitoring (prevents error loops).
            rate_limit_window_mins: If oldest error in FIFO is younger than this, enter rate limiting for
                                    rate_limit_window_mins.
            recover_log_level: Services whose INFO stdout/stderr lines get their level from the text (see
                               effective_priority), for services that can't tell journald their log levels.
        """
        self._recent_errors = []
        self._recent_errors_lock = threading.RLock()  # Protects _recent_errors from concurrent access
        self._max_errors = max_errors
        self._journal_thread = None
        self._journal_stop_event = threading.Event()
        self._monitored_services = set()  # Services currently being monitored by journal thread
        self._journal_restart_timer = None  # Timer for delayed restart
        self._monitored_remote_services = {} # Units from other hosts
        self._machine_id = id128.get_machine()
        self._on_error_log_callback = on_error_logged
        self._own_service_name = own_service_name
        self._recover_log_level = {svc.removesuffix('.service') for svc in recover_log_level}

        # Rate limiting
        self._rate_limit_window_mins = rate_limit_window_mins
        self._rate_limit_pause_mins = rate_limit_window_mins
        self._rate_limiting_active = False
        self._rate_limit_resume_timer = None

    def get_recent_errors(self):
        """
        Get list of recent errors from monitored services.

        Thread-safe method that returns a copy of the error list to avoid
        concurrent modification issues.

        Returns:
            List of error event dicts with keys: service, priority, priority_name,
            message, timestamp
        """
        with self._recent_errors_lock:
            return self._recent_errors.copy()

    def clear_recent_errors(self):
        """ Clear list of errors """
        with self._recent_errors_lock:
            self._recent_errors = []
            self._recent_errors.append({
                'service': self._own_service_name,
                'priority': 5,
                'priority_name': 'INFO',
                'message': 'Error log cleared by user',
                'timestamp': datetime.now().isoformat(),
            })
            return self._recent_errors

    def monitor_unit(self, service_name):
        """
        Schedule adding a service to monitoring. If the service is already being monitored,
        this is a no-op. Otherwise, schedules a journal monitor restart after a delay.
        """
        # if service_name == self._own_service_name:
        #     # Skip monitoring our own service to prevent error loops
        #     return

        if service_name is None:
            raise ValueError("Requested to monitor service with no systemd name (not a systemd service?)")

        if service_name in self._monitored_services:
            # Already monitoring
            return

        if not _systemd_svc_exists(service_name):
            log.error("Asked to monitor unit %s, but service doesn't exist. "
                      "Will add it to monitor list, but it probably won't work.", service_name)

        self._monitored_services.add(service_name)
        self._schedule_tail_restart(service_name)

    def monitor_remote_unit(self, hostname, service_name):
        """
        Schedule monitoring a remote unit. Its journal must be uploaded with systemd-journal-upload/systemd-journal-remote.
        Errors will be coming from service "hostname/service_name".
        """
        service_name = service_name.removesuffix('.service')
        services = self._monitored_remote_services.setdefault(hostname, set())
        if service_name in services:
            return
        services.add(service_name)
        self._schedule_tail_restart(f"{hostname}/{service_name}")

    def _schedule_tail_restart(self, service_name):
        # Cancel any existing pending restart
        if self._journal_restart_timer is not None:
            self._journal_restart_timer.cancel()
            log.debug("Cancelled pending journal monitor restart, rescheduling...")

        restart_delay_secs = 3
        self._journal_restart_timer = threading.Timer(restart_delay_secs, self._restart_monitor)
        self._journal_restart_timer.daemon = True
        self._journal_restart_timer.start()
        log.info("Service %s up, journal monitor will restart in %d seconds...", service_name, restart_delay_secs)

    def _restart_monitor(self):
        # Stop existing thread if running
        if self._journal_thread and self._journal_thread.is_alive():
            log.info("Journal monitor is restarting...")
            self._journal_stop_event.set()
            self._journal_thread.join(timeout=5) # Timeout must be higher than wait time in journal loop
            if self._journal_thread.is_alive():
                log.critical("Journal monitor thread did not stop within timeout. Killing process to restart service.")
                os.kill(os.getpid(), signal.SIGTERM)
                return

        # Update the set of monitored services
        self._journal_stop_event.clear()
        self._journal_thread = threading.Thread(target=self._monitor_journal_loop, daemon=True)
        self._journal_thread.start()
        log.info("Started journal monitoring for %d services: %s",
                    len(self._monitored_services), ', '.join(self._monitored_services))
        for hostname, services in self._monitored_remote_services.items():
            log.info("Started journal monitoring for %s: %s", hostname, ', '.join(services))

    def stop(self):
        """
        Stop the journal monitor thread gracefully.
        """
        log.info("Stopping journal monitor...")

        if self._journal_restart_timer is not None:
            self._journal_restart_timer.cancel()
            self._journal_restart_timer = None

        if self._rate_limit_resume_timer is not None:
            self._rate_limit_resume_timer.cancel()
            self._rate_limit_resume_timer = None

        if self._journal_thread and self._journal_thread.is_alive():
            self._journal_stop_event.set()
            self._journal_thread.join(timeout=5)
            if self._journal_thread.is_alive():
                log.warning("Journal monitor thread did not stop gracefully")


    def _monitor_journal_loop(self):
        """Main loop that monitors the systemd journal for errors"""
        try:
            if len(self._monitored_services) == 0 and len(self._monitored_remote_services) == 0:
                log.info("No service to monitor yet, journal monitor exiting")
                return

            try:
                # flags=0: every journal, including the ones systemd-journal-remote writes for other hosts. No
                # this_boot(): it would match this host's boot id only; seek_tail() below skips old entries anyway
                j = journal.Reader(flags=0)
                # No log_level() filter: INFO lines of recover_log_level services may really be errors (see
                # effective_priority), so _handle_log filters
            except (OSError, RuntimeError):
                log.error(
                    "Failed to initialize journal reader. Check permissions and systemd-journal installation.",
                    exc_info=True
                )
                return

            # Add filters for each service: per host, its machine AND one of its units; hosts OR
            hosts = [(None, self._monitored_services)] + list(self._monitored_remote_services.items())
            first_group = True
            for hostname, services in hosts:
                if not services:
                    continue
                if not first_group:
                    j.add_disjunction()
                first_group = False
                if hostname is None:
                    j.this_machine()
                else:
                    j.add_match(_HOSTNAME=hostname)
                for service_name in services:
                    j.add_match(_SYSTEMD_UNIT=f"{service_name}.service")
                    log.info("Monitoring journal for %s", service_name if hostname is None
                                                           else f"{hostname}/{service_name}")

            j.seek_tail()
            j.get_previous()  # Skip to end, only monitor new entries

            log.info("Now monitoring Journal")
            # Use wait() with timeout to allow checking stop event
            while not self._journal_stop_event.is_set():
                if j.wait(4):  # Wait up to 4 seconds for new entries
                    for entry in j:
                        self._handle_log(entry)

            log.info("Journal monitor stopped")
        except BaseException: # pylint: disable=broad-exception-caught
            # This may be a bug (eg journal package changed interface?) so we odn't want to restart
            # the thread (or the service) here, as it may lead to a crash loop
            log.critical("Journal monitoring thread crashed, won't restart", exc_info=True)

    def _handle_log(self, entry):
        """Process a log entry from the journal, keeping warnings and errors"""
        if self._rate_limiting_active:
            return

        service = entry.get('_SYSTEMD_UNIT', 'unknown').replace('.service', '')
        machine_id = entry.get('_MACHINE_ID')
        if machine_id is not None and machine_id != self._machine_id:
            service = f"{entry.get('_HOSTNAME', 'unknown')}/{service}"
        if service in self._recover_log_level:
            priority = effective_priority(entry)
        else:
            priority = entry.get('PRIORITY', 5)
        if priority > journal.LOG_WARNING:
            return

        # Extract timestamp from journal entry (falls back to current time if not available)
        # Journal timestamps are datetime objects when retrieved via python-systemd
        journal_timestamp = entry.get('__REALTIME_TIMESTAMP', entry.get('_SOURCE_REALTIME_TIMESTAMP'))
        if journal_timestamp and isinstance(journal_timestamp, datetime):
            timestamp = journal_timestamp.isoformat()
        else:
            timestamp = datetime.now().isoformat()

        error_event = {
            'service': service,
            'priority': priority,
            'priority_name': ['EMERG', 'ALERT', 'CRIT', 'ERR', 'WARNING'][min(priority, 4)],
            'message': entry.get('MESSAGE', ''),
            'timestamp': timestamp,
        }

        # Store in memory (keep last N errors) - thread-safe
        with self._recent_errors_lock:
            self._recent_errors.append(error_event)
            if len(self._recent_errors) > self._max_errors:
                oldest_error = self._recent_errors.pop(0)
                if self._should_throttle_logs(oldest_error):
                    return

        # Skip our own service logs to prevent error loops
        if error_event['service'] == self._own_service_name:
            return

        # Filter for warning and above: WARNING(4), ERR(3), CRIT(2), ALERT(1), EMERG(0)
        if priority is not None and priority <= 3:
            try:
                self._on_error_log_callback(error_event)
            except BaseException: # pylint: disable=broad-exception-caught
                log.error("Error in critical log callback", exc_info=True)

    def _should_throttle_logs(self, oldest_error):
        """ If we are getting error-spammed, keeping the newest error is probably not useful.
        If this happens, ignore new errors for a few minutes """
        if self._rate_limiting_active:
            log.error(
                "Rate limit checking when rate limiting already active. "
                "We shouldn't be checking logs while ratelimiting"
            )
            return True

        try:
            oldest_timestamp = parser.isoparse(oldest_error['timestamp'])
            age_minutes = (datetime.now(oldest_timestamp.tzinfo) - oldest_timestamp).total_seconds() / 60
        except (ValueError, TypeError):
            log.error("Error checking rate limit, last log entry has invalid date", exc_info=True)
            return False

        if age_minutes > self._rate_limit_window_mins:
            # Oldest entry was more than rate limit window, no need to rate limit
            return False

        # Gather stats on which services are generating errors
        service_error_counts = {}
        with self._recent_errors_lock:
            for error in self._recent_errors:
                service = error.get('service', 'unknown')
                service_error_counts[service] = service_error_counts.get(service, 0) + 1

        # Sort by count descending, skip services with no errors
        sorted_services = sorted(service_error_counts.items(), key=lambda x: x[1], reverse=True)
        stats_str = ', '.join([f"{service}={count}" for service, count in sorted_services if count > 0])

        err_msg = (
            f"Error buffer filled in {age_minutes:.1f} minutes "
            f"(expected at least {self._rate_limit_window_mins}). "
            f"There may be a service error-looping. "
            f"Error capturing paused for {self._rate_limit_pause_mins} minutes. "
            f"Errors per service: {stats_str}"
        )

        self._rate_limiting_active = True
        log.critical(err_msg)

        with self._recent_errors_lock:
            self._recent_errors.append({
                'service': self._own_service_name,
                'priority': 3,
                'priority_name': 'CRIT',
                'message': err_msg,
                'timestamp': datetime.now().isoformat(),
            })

        # Schedule unthrottling of logs
        self._rate_limit_resume_timer = threading.Timer(
            self._rate_limit_pause_mins * 60,
            self._unthrottle_errors
        )
        self._rate_limit_resume_timer.daemon = True
        self._rate_limit_resume_timer.start()

        return True


    def _unthrottle_errors(self):
        """Resume error capturing after rate limit pause"""
        self._rate_limiting_active = False
        self._rate_limit_resume_timer = None
        log.info("Rate limiting deactivated, resuming error capture")
