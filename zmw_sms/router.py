""" Decides which SMS backend a message goes to, from its msg_source and msg_reason """

# Backend names, as used in config
BACKENDS = ('telegram', 'whatsapp', 'deltachat')


def _check_backend(backend, what):
    if backend not in BACKENDS:
        raise ValueError(f"{what}: unknown backend '{backend}', known backends: {list(BACKENDS)}")
    return backend


class MessageRouter:
    """ service_filter is a list of {key: backend}, where key is a msg_reason or a msg_source. The first entry whose
    key matches the message's reason or source wins; messages matching no entry go to default_service. """

    def __init__(self, service_filter, default_service):
        self._default = _check_backend(default_service, "default_service")
        if not isinstance(service_filter, list):
            raise ValueError(f"service_filter must be a list of {{reason_or_source: backend}}, not '{service_filter}'")
        self._filters = []
        for entry in service_filter:
            if not isinstance(entry, dict) or len(entry) != 1:
                raise ValueError(f"service_filter entries must have a single key, not '{entry}'")
            key, backend = next(iter(entry.items()))
            self._filters.append((key, _check_backend(backend, f"service_filter '{key}'")))

    def route(self, msg_source, msg_reason):
        """ Backend name this message goes to """
        for key, backend in self._filters:
            if key in (msg_reason, msg_source):
                return backend
        return self._default

    def has_filter(self, msg_source, msg_reason):
        """ True if a service_filter entry matches this message, False if it goes to default_service """
        return any(key in (msg_reason, msg_source) for key, _ in self._filters)

    def known_backends(self):
        """ Every backend some message may be routed to """
        return {self._default} | {backend for _, backend in self._filters}

    def describe(self):
        """ Routing table, for the UI """
        return {
            'service_filter': [{key: backend} for key, backend in self._filters],
            'default_service': self._default,
        }
