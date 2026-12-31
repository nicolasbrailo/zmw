"""Recover the log level of services that log to stdout without telling journald their levels."""
import re

from systemd import journal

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

class LogLevels:
    """Decides the priority of the journal entries of each service: as journald stored it, or for the services in
    recover_log_level (named as journal_tail does: "foo", or "hostname/foo"), as effective_priority recovers it"""

    def __init__(self, recover_log_level=()):
        self._recover_log_level = {svc.removesuffix('.service') for svc in recover_log_level}

    def priority(self, service, entry):
        """Syslog priority of a journal entry logged by service"""
        if service in self._recover_log_level:
            return effective_priority(entry)
        return entry.get('PRIORITY', 5)
