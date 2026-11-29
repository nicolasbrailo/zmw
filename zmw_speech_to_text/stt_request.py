"""What an MQTT transcribe request says about who sent it, which is echoed back with its result."""

_MAX_SOURCE_LEN = 64
_MAX_REQ_ID_LEN = 128


def request_tags(msg):
    """(source, req_id) of a transcribe request.

    `source` says who asked (eg "homeboard/kitchen"): it's shown in the history and the UI, and announced with the
    result. `req_id` is the requester's own id for the request, never interpreted here. Both are optional: a
    missing or unusable source is "mqtt", a missing or unusable req_id is None.
    """
    source = msg.get('source') if isinstance(msg, dict) else None
    if not isinstance(source, str) or not source.strip() or len(source) > _MAX_SOURCE_LEN:
        source = 'mqtt'
    req_id = msg.get('req_id') if isinstance(msg, dict) else None
    if isinstance(req_id, bool) or not isinstance(req_id, (str, int)):
        req_id = None
    elif isinstance(req_id, str) and (not req_id or len(req_id) > _MAX_REQ_ID_LEN):
        req_id = None
    return source.strip(), req_id
