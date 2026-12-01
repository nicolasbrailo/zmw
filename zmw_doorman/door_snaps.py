"""Doorbell camera snapshot service

Snap paths come over MQTT, from ZmwReolinkCams' events (snap ready, doorbell ring, motion). We only forward them (eg
over SMS) and record them in the door stats; the only file we open is the last snap, served to the UI.

A user can request a snap from the web UI or over SMS (the door_snap command, via ZmwSms). Both ask ZmwReolinkCams for
a snap.
"""
import os
import time

from flask import send_file, jsonify

from zzmw_lib.logs import build_logger
from zzmw_lib.path_allowlist import PathAllowlist

log = build_logger("DoorSnaps")

# An SMS request is answered with a snap arriving within this time, later ones aren't sent
_REPLY_TIMEOUT_SECS = 5
_SMS_CMD = 'door_snap'


class DoorSnaps:
    def __init__(self, cfg, door_stats, message_svc, now=time.time):
        """
        Args:
            cfg: Service config (doorbell_cam_alias, allowed_paths)
            door_stats: DoorStats, which knows the last snap, and records new ones
            message_svc: fn(svc_name, cmd, payload), to message other services
            now: Clock
        """
        self._cam_alias = cfg["doorbell_cam_alias"]
        self._door_stats = door_stats
        self._message_svc = message_svc
        self._now = now
        self._allowlist = PathAllowlist(cfg, "snapshots")
        self._sms_requested_at = None   # When the pending SMS request arrived, or None
        self._sms_request_msg_id = None  # msg_id of the SMS that requested the snap, to reply to it

    def get_last_snap(self):
        """Serve the last snap (of any kind: doorbell, motion, requested)"""
        snap_path = self._door_stats.get_last_snap_path()
        if snap_path is None:
            return jsonify({'error': 'No snap yet'}), 404
        snap_path = self._allowlist.check(snap_path)
        if snap_path is None or not os.path.isfile(snap_path):
            return jsonify({'error': 'Snap not found'}), 404
        return send_file(snap_path, mimetype='image/jpeg')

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

    def on_snap_ready(self, msg):
        """ZmwReolinkCams' on_snap_ready for our camera: records it, and answers a pending SMS request, if any"""
        snap_path = msg.get('snap_path')
        if not snap_path:
            log.error("Bad message format for snap_ready, missing path. Message: %s", msg)
            return
        self._door_stats.record_snap(snap_path)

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
