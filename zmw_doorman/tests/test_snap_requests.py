"""Unit tests for snap_requests.py"""
from snap_requests import SnapRequests


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


SNAP_RQ = ('ZmwReolinkCams', 'snap', {'cam_alias': 'doorbell'})


def reply(path, msg_id):
    return ('ZmwSms', 'send_photo', {'path': path, 'msg_source': 'zmw_doorman', 'msg_reason': 'door_snap',
                                     'in_reply_to': msg_id})


class TestSnapRequests:
    def setup_method(self):
        self.clock = FakeClock()
        self.sent = []
        self.rq = SnapRequests('doorbell', lambda svc, cmd, payload: self.sent.append((svc, cmd, payload)),
                               now=self.clock.now)

    def test_registers_sms_command(self):
        self.rq.register_sms_command()
        assert self.sent == [('ZmwSms', 'register_command',
                              {'cmd': 'door_snap', 'descr': 'Take and send a doorbell cam picture'})]

    def test_sms_request_is_answered_with_the_snap(self):
        self.rq.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        assert self.sent == [SNAP_RQ]
        self.clock.t += 2
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', 'm1')]

    def test_only_the_first_snap_answers_a_request(self):
        self.rq.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.rq.on_snap_ready('/snaps/a.jpg')
        self.rq.on_snap_ready('/snaps/b.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', 'm1')]

    def test_late_snap_is_not_sent(self):
        self.rq.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.clock.t += 5
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ]
        # The request is over: a later snap isn't sent either
        self.rq.on_snap_ready('/snaps/b.jpg')
        assert self.sent == [SNAP_RQ]

    def test_two_requests_before_a_snap_reply_to_the_latest(self):
        self.rq.on_sms_cmd('door_snap', {'msg_id': 'm1'})
        self.rq.on_sms_cmd('door_snap', {'msg_id': 'm2'})
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, SNAP_RQ, reply('/snaps/a.jpg', 'm2')]

    def test_request_without_msg_id_replies_to_nothing(self):
        self.rq.on_sms_cmd('door_snap', {})
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ, reply('/snaps/a.jpg', None)]

    def test_other_services_commands_are_ignored(self):
        self.rq.on_sms_cmd('lights_off', {'msg_id': 'm1'})
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == []

    def test_snap_without_request_is_not_sent(self):
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == []

    def test_www_request_asks_for_a_snap_but_isnt_sent_over_sms(self):
        assert self.rq.request_from_www() == {'status': 'ok'}
        self.rq.on_snap_ready('/snaps/a.jpg')
        assert self.sent == [SNAP_RQ]
