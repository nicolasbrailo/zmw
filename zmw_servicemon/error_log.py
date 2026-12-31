"""Keep the recent warnings and errors that monitored services log, and report the errors."""
import threading
from datetime import datetime

from dateutil import parser
from systemd import journal

from zzmw_lib.logs import build_logger

from log_level import LogLevels

log = build_logger("ErrorLog")

class ErrorLog:
    """Keeps the warnings and errors among the journal entries it's handed, and reports the errors"""

    def __init__(self, max_errors, on_error_logged, own_service_name,
                 rate_limit_window_mins=5, log_levels=None):
        """
        Args:
            max_errors: Maximum number of recent errors to store
            on_error_logged: Callback function called when an error log is found.
            own_service_name: Name of this service, whose errors are kept but not reported (prevents error loops).
            rate_limit_window_mins: If oldest error in FIFO is younger than this, enter rate limiting for
                                    rate_limit_window_mins.
            log_levels: LogLevels that decides the priority of each entry; by default, the one journald stored.
        """
        self._recent_errors = []
        self._recent_errors_lock = threading.RLock()  # Protects _recent_errors from concurrent access
        self._max_errors = max_errors
        self._on_error_log_callback = on_error_logged
        self._own_service_name = own_service_name
        self._log_levels = log_levels if log_levels is not None else LogLevels()

        # Rate limiting
        self._rate_limit_window_mins = rate_limit_window_mins
        self._rate_limit_pause_mins = rate_limit_window_mins
        self._rate_limiting_active = False
        self._rate_limit_resume_timer = None

    def get_recent(self):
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

    def clear(self):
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

    def stop(self):
        """ Cancel a pending end of rate limiting """
        if self._rate_limit_resume_timer is not None:
            self._rate_limit_resume_timer.cancel()
            self._rate_limit_resume_timer = None

    def handle(self, service, entry):
        """Process a journal entry logged by service, keeping warnings and errors"""
        if self._rate_limiting_active:
            return

        priority = self._log_levels.priority(service, entry)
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
