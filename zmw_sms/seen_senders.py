""" Every msg_source, and every msg_reason of each, that has sent an SMS. Persisted across restarts, so the UI can show
which services send SMS, and reasons that may need a service_filter entry. """
import copy
import threading
from datetime import datetime

from zzmw_lib.runtime_state_cache import runtime_state_cache_get, runtime_state_cache_set

_CACHE_KEY = "seen_senders"
# Stands for a missing msg_source or msg_reason (JSON keys must be strings)
NONE_KEY = "(none)"


class SeenSenders:
    def __init__(self, cache_get=runtime_state_cache_get, cache_set=runtime_state_cache_set, now=datetime.now):
        self._cache_set = cache_set
        self._now = now
        self._lock = threading.Lock()
        # source => {first_seen, last_seen, count, reasons: {reason => {first_seen, last_seen, count}}}
        self._seen = cache_get(_CACHE_KEY) or {}

    def record(self, msg_source, msg_reason):
        now = self._now().isoformat()
        with self._lock:
            svc = self._seen.setdefault(msg_source or NONE_KEY, {'first_seen': now, 'count': 0, 'reasons': {}})
            reason = svc['reasons'].setdefault(msg_reason or NONE_KEY, {'first_seen': now, 'count': 0})
            for entry in (svc, reason):
                entry['last_seen'] = now
                entry['count'] += 1
            self._cache_set(_CACHE_KEY, self._seen)

    def get(self):
        with self._lock:
            return copy.deepcopy(self._seen)
