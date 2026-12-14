"""What an MQTT transcribe request says about who sent it, which is echoed back with its result."""

_MAX_SOURCE_LEN = 64
_MAX_REQ_ID_LEN = 128
_MAX_PURPOSE_LEN = 64


def request_tags(msg):
    """(source, req_id, transcription_purpose) of a transcribe request.

    `source` says who asked (eg "homeboard/kitchen"): it's shown in the history and the UI, and announced with the
    result. `req_id` is the requester's own id for the request, never interpreted here. `transcription_purpose` says
    what the text is for, so listeners know whether to act on it (eg ZmwAssistant only takes "assistant"); it isn't
    interpreted here either. All are optional: a missing or unusable source is "mqtt", a missing or unusable req_id
    or transcription_purpose is None.
    """
    source = msg.get('source') if isinstance(msg, dict) else None
    if not isinstance(source, str) or not source.strip() or len(source) > _MAX_SOURCE_LEN:
        source = 'mqtt'
    req_id = msg.get('req_id') if isinstance(msg, dict) else None
    if isinstance(req_id, bool) or not isinstance(req_id, (str, int)):
        req_id = None
    elif isinstance(req_id, str) and (not req_id or len(req_id) > _MAX_REQ_ID_LEN):
        req_id = None
    purpose = msg.get('transcription_purpose') if isinstance(msg, dict) else None
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > _MAX_PURPOSE_LEN:
        purpose = None
    else:
        purpose = purpose.strip()
    return source.strip(), req_id, purpose
