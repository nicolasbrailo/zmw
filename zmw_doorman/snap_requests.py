"""Door snapshots requested by a user, from the web UI or over SMS (the door_snap command, via ZmwSms).

Both ask ZmwReolinkCams for a snap. A UI request is only recorded in the door history (the UI shows the latest snap),
an SMS request is answered with the snap, as a reply to the SMS that asked for it. The camera doesn't say which request
a snap answers: the first snap within _REPLY_TIMEOUT_SECS of an SMS request is sent back. If several SMS requests
arrive before a snap, only one reply is sent, to the latest.
"""
import time

from zzmw_lib.logs import build_logger

log = build_logger("SnapRequests")

# An SMS request is answered with a snap arriving within this time, later ones aren't sent
_REPLY_TIMEOUT_SECS = 5
_SMS_CMD = 'door_snap'


class SnapRequests:
    def __init__(self, cam_alias, message_svc, now=time.time):
        """
        Args:
            cam_alias: Camera to request snaps from (in ZmwReolinkCams)
            message_svc: fn(svc_name, cmd, payload), to message other services
            now: Clock
        """
        self._cam_alias = cam_alias
        self._message_svc = message_svc
        self._now = now
        self._sms_requested_at = None   # When the pending SMS request arrived, or None
        self._sms_request_msg_id = None  # msg_id of the SMS that requested the snap, to reply to it

    def register_sms_command(self):
        """Call when ZmwSms comes up, so it knows about our command"""
        self._message_svc("ZmwSms", "register_command",
                          {'cmd': _SMS_CMD, 'descr': 'Take and send a doorbell cam picture'})

    def on_sms_cmd(self, cmd, msg):
        """A command received by ZmwSms. Commands from other services are ignored."""
        if cmd != _SMS_CMD:
            return
        log.info("User requested doorbell snap over SMS, requesting snap from camera")
        if self._sms_requested_at is not None:
            log.warning("A snap request is in progress. Requesting new snap. "
                        "First snap to arrive will be sent, others will be ignored.")
        self._sms_requested_at = self._now()
        self._sms_request_msg_id = msg.get('msg_id')
        self._request_snap()

    def request_from_www(self):
        log.info("User requested new snap via web UI")
        self._request_snap()
        return {'status': 'ok'}

    def on_snap_ready(self, snap_path):
        """A snap from our camera (already checked against allowed_paths): answers a pending SMS request, if any"""
        if self._sms_requested_at is None:
            log.debug("Received snap_ready command but it wasn't an SMS request, will not send over msg")
            return

        snap_rq_t = self._now() - self._sms_requested_at
        self._sms_requested_at = None
        if snap_rq_t >= _REPLY_TIMEOUT_SECS:
            log.warning("Snap was requested %d seconds ago, ignoring (max timeout %d)", snap_rq_t, _REPLY_TIMEOUT_SECS)
            return

        log.info("Received camera snap, sending over SMS")
        self._message_svc("ZmwSms", "send_photo", {
            'path': snap_path, 'msg_source': 'zmw_doorman', 'msg_reason': 'door_snap',
            'in_reply_to': self._sms_request_msg_id})

    def _request_snap(self):
        self._message_svc("ZmwReolinkCams", "snap", {"cam_alias": self._cam_alias})
