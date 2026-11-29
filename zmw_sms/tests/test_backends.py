"""Unit tests for SmsBackend, in backends.py"""
from unittest.mock import Mock, patch

import pytest

from backends import SmsBackend


class FakeBackend(SmsBackend):
    name = 'fake'

    def __init__(self, photos_allowlist):
        super().__init__(photos_allowlist)
        self.sent = []

    def _send_text(self, msg, reason):
        self.sent.append(('text', msg, reason))
        return True

    def _send_photo(self, path, msg, reason):
        self.sent.append(('photo', path, msg, reason))
        return True


class TestSmsBackend:
    def setup_method(self):
        self.allowlist = Mock()
        self.allowlist.check.return_value = '/allowed/snap.jpg'
        self.backend = FakeBackend(self.allowlist)

    def test_sends_text(self):
        assert self.backend.send_text('Hola', 'test')
        assert self.backend.sent == [('text', 'Hola', 'test')]

    def test_rate_limits_after_3_in_a_minute(self):
        with patch('backends.time.time', return_value=1000):
            assert all(self.backend.send_text(f'msg {i}', 'test') for i in range(3))
            assert not self.backend.send_text('msg 3', 'test')
            assert self.backend.get_alerts() == ['fake: currently rate limiting']
        assert len(self.backend.sent) == 3

    def test_rate_limit_resets_after_a_quiet_minute(self):
        with patch('backends.time.time', return_value=1000):
            for i in range(3):
                self.backend.send_text(f'msg {i}', 'test')
        with patch('backends.time.time', return_value=1061):
            assert self.backend.send_text('later', 'test')
            assert self.backend.get_alerts() == []

    def test_attempts_while_limited_extend_the_window(self):
        with patch('backends.time.time', return_value=1000):
            for i in range(3):
                self.backend.send_text(f'msg {i}', 'test')
        with patch('backends.time.time', return_value=1050):
            for i in range(3):
                assert not self.backend.send_text(f'spam {i}', 'test')
        with patch('backends.time.time', return_value=1061):
            # Without the spam, the first 3 would have aged out of the window by now
            assert not self.backend.send_text('still spam', 'test')

    def test_photo_outside_allowed_paths_rejected(self):
        self.allowlist.check.return_value = None
        assert not self.backend.send_photo('/etc/passwd', 'x', 'test')
        assert self.backend.sent == []

    def test_photo_that_isnt_a_file_rejected(self):
        with patch('backends.os.path.isfile', return_value=False):
            assert not self.backend.send_photo('/allowed/missing.jpg', 'x', 'test')
        assert self.backend.sent == []

    def test_sends_photo(self):
        with patch('backends.os.path.isfile', return_value=True):
            assert self.backend.send_photo('/allowed/snap.jpg', 'RING!', 'doorbell')
        assert self.backend.sent == [('photo', '/allowed/snap.jpg', 'RING!', 'doorbell')]

    def test_register_command_must_be_implemented(self):
        with pytest.raises(NotImplementedError):
            self.backend.register_command('door_snap', 'Snap the door')
