""" History of the requests the assistant received, and how it replied. Persisted in the runtime state cache, so it
survives service restarts. """
import threading
import time
from collections import deque

from zzmw_lib.logs import build_logger
from zzmw_lib.runtime_state_cache import runtime_state_cache_get, runtime_state_cache_set

log = build_logger("ZmwAssistantHistory")

_STATE_KEY = "zmw_assistant_request_history"


class RequestHistory:
    """ The last max_len requests, as {time, source, request, response}: source is where the request came from (www,
    or the source of a transcription, eg homeboard/kitchen). Thread safe: requests come from www and MQTT while www
    reads it. """
    def __init__(self, max_len):
        self._lock = threading.Lock()
        self._requests = deque(runtime_state_cache_get(_STATE_KEY) or [], maxlen=max_len)
        if self._requests:
            log.info("Restored %d requests from history", len(self._requests))

    def add(self, request, response, source):
        with self._lock:
            self._requests.append({'time': time.time(), 'source': source, 'request': request, 'response': response})
            runtime_state_cache_set(_STATE_KEY, list(self._requests))

    def get(self):
        """ Requests, newest first """
        with self._lock:
            return list(reversed(self._requests))
