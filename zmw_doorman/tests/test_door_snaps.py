"""Unit tests for door_snaps.py"""
import pytest
from flask import Flask

from door_snaps import DoorSnaps


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


class FakeStats:
    def __init__(self):
        self.last_snap_path = None
        self.snaps = []

    def get_last_snap_path(self):
        return self.last_snap_path

    def record_snap(self, path):
        self.snaps.append(path)
        self.last_snap_path = path


SNAP_RQ = ('ZmwReolinkCams', 'snap', {'cam_alias': 'doorbell'})


def reply(path, msg_id):
    return ('ZmwSms', 'send_photo', {'path': path, 'msg_source': 'zmw_doorman', 'msg_reason': 'door_snap',
                                     'in_reply_to': msg_id})


class TestDoorSnaps:
    @pytest.fixture(autouse=True)
    def setup(self, tmp_path):
        self.snaps_dir = tmp_path / 'snaps'
        self.snaps_dir.mkdir()
        self.outside_dir = tmp_path / 'outside'
        self.outside_dir.mkdir()
        self.clock = FakeClock()
        self.stats = FakeStats()
        self.sent = []
        cfg = {'doorbell_cam_alias': 'doorbell', 'allowed_paths': [str(self.snaps_dir)]}
        self.snaps = DoorSnaps(cfg, self.stats, lambda svc, cmd, payload: self.sent.append((svc, cmd, payload)),
                               now=self.clock.now)

    def snap(self, name='a.jpg', in_dir=None):
        path = (in_dir or self.snaps_dir) / name
        path.write_bytes(b'jpeg')
        return str(path)

    def ready(self, path):
        self.snaps.on_snap_ready({'cam_alias': 'doorbell', 'snap_path': path})

    def get_last_snap(self):
        with Flask(__name__).test_request_context():
            resp = self.snaps.get_last_snap()
            return resp.status_code if not isinstance(resp, tuple) else resp[1]

    # Serving the last snap

    def test_serves_the_last_snap(self):
        self.stats.last_snap_path = self.snap()
        assert self.get_last_snap() == 200

    def test_no_snap_yet(self):
        assert self.get_last_snap() == 404

    def test_last_snap_outside_allowed_paths_isnt_served(self):
        self.stats.last_snap_path = self.snap(in_dir=self.outside_dir)
        assert self.get_last_snap() == 404

    def test_last_snap_deleted(self):
        self.stats.last_snap_path = str(self.snaps_dir / 'gone.jpg')
        assert self.get_last_snap() == 404

    # Snap ready events

    def test_snap_ready_is_recorded(self):
        self.ready('/snaps/a.jpg')
        assert self.stats.snaps == ['/snaps/a.jpg']

    def test_snap_ready_without_path_is_ignored(self):
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.snaps.on_snap_ready({'cam_alias': 'doorbell'})
        assert self.stats.snaps == []
        assert self.sent == [SNAP_RQ]

    # Requests

    def test_registers_sms_command(self):
        self.snaps.register_sms_command()
        assert self.sent == [('ZmwSms', 'register_command',
                              {'cmd': 'door_snap', 'descr': 'Take and send a doorbell cam picture'})]

    def test_sms_request_is_answered_with_the_snap(self):
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        assert self.sent == [SNAP_RQ]
        self.clock.t += 2
        self.ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', 'm1')]

    def test_only_the_first_snap_answers_a_request(self):
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.ready('/snaps/a.jpg')
        self.ready('/snaps/b.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', 'm1')]

    def test_late_snap_is_not_sent(self):
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.clock.t += 5
        self.ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ]
        # The request is over: a later snap isn't sent either
        self.ready('/snaps/b.jpg')
        assert self.sent == [SNAP_RQ]

    def test_two_requests_before_a_snap_reply_to_the_latest(self):
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.snaps.on_sms_cmd('door_snap', {'msg_id': 'm2'})
        self.ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, SNAP_RQ, reply('/snaps/a.jpg', 'm2')]

    def test_request_without_msg_id_replies_to_nothing(self):
        self.snaps.on_sms_cmd('door_snap', {})
        self.ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', None)]

    def test_other_services_commands_are_ignored(self):
        self.snaps.on_sms_cmd('lights_off', {'msg_id': 'm1'})
        self.ready('/snaps/a.jpg')
        assert self.sent == []

    def test_snap_without_request_is_not_sent(self):
        self.ready('/snaps/a.jpg')
        assert self.sent == []

    def test_www_request_asks_for_a_snap_but_isnt_sent_over_sms(self):
        assert self.snaps.request_from_www() == {'status': 'ok'}
        self.ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ]
