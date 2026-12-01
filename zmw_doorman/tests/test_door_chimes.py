"""Unit tests for door_chimes.py"""
import pytest

from door_chimes import DoorChimes


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


BASE = 'https://doorman.lan'


def play(path, vol):
    return ('ZmwSpeakerAnnounce', 'play_asset', {'vol': vol, 'public_www': BASE + path})


def relay_skip(secs):
    return ('ZmwContactmon', 'skip_chimes', {'timeout': secs})


class TestDoorChimes:
    @pytest.fixture(autouse=True)
    def setup(self, tmp_path):
        (tmp_path / 'open.mp3').write_bytes(b'')
        (tmp_path / 'ring.mp3').write_bytes(b'')
        self.www = tmp_path
        self.clock = FakeClock()
        self.sent = []
        self.chimes = self.build()

    def build(self, **cfg_overrides):
        cfg = {'door_open_chime': '/open.mp3', 'door_chime_volume': 40,
               'doorbell_announce_sound': '/ring.mp3', 'doorbell_announce_volume': 60,
               'chime_skip_secs': 120, **cfg_overrides}
        return DoorChimes(cfg, str(self.www), BASE,
                          lambda svc, cmd, payload: self.sent.append((svc, cmd, payload)), now=self.clock.now)

    def test_door_open_plays_chime(self):
        self.chimes.play_door_open()
        assert self.sent == [play('/open.mp3', 40)]

    def test_doorbell_plays_ring(self):
        self.chimes.play_doorbell_ring()
        assert self.sent == [play('/ring.mp3', 60)]

    def test_skip_silences_door_open_but_not_ring(self):
        self.chimes.skip()
        self.sent.clear()
        self.chimes.play_door_open()
        assert self.sent == []
        self.chimes.play_doorbell_ring()
        assert self.sent == [play('/ring.mp3', 60)]

    def test_welcome_is_said(self):
        self.chimes.play_welcome('Alice')
        assert self.sent == [('ZmwSpeakerAnnounce', 'tts', {'msg': 'Welcome back, Alice', 'lang': 'en'})]

    def test_skip_silences_welcome(self):
        self.chimes.skip()
        self.sent.clear()
        self.chimes.play_welcome('Alice')
        assert self.sent == []

    def test_skip_expires(self):
        self.chimes.skip()
        self.sent.clear()
        self.clock.t += 120
        self.chimes.play_door_open()
        assert self.sent == [play('/open.mp3', 40)]

    def test_enable_cancels_skip_and_is_relayed(self):
        self.chimes.skip()
        self.sent.clear()
        state = self.chimes.enable()
        assert state == {'skipping_chimes': False, 'skipping_chimes_timeout_secs': None}
        assert self.sent == [('ZmwContactmon', 'enable_chimes', {})]
        self.chimes.play_door_open()
        assert self.sent[-1] == play('/open.mp3', 40)

    def test_ui_skip_uses_configured_time_and_is_relayed(self):
        state = self.chimes.skip()
        assert state == {'skipping_chimes': True, 'skipping_chimes_timeout_secs': 120}
        assert self.sent == [relay_skip(120)]

    def test_mqtt_skip_with_timeout(self):
        assert self.chimes.skip(30, 'MQTT')
        assert self.chimes.get_state()['skipping_chimes_timeout_secs'] == 30
        assert self.sent == [relay_skip(30)]

    def test_mqtt_skip_without_timeout_uses_configured_time(self):
        assert self.chimes.skip(None, 'MQTT')
        assert self.sent == [relay_skip(120)]

    def test_mqtt_skip_with_invalid_timeout_is_ignored(self):
        assert self.chimes.skip('soon', 'MQTT') is None
        assert self.sent == []
        assert not self.chimes.get_state()['skipping_chimes']

    def test_out_of_range_skips_are_clamped(self):
        self.chimes.skip(3600, 'test')
        assert self.sent == [relay_skip(600)]
        self.chimes.skip(1, 'test')
        assert self.sent[-1] == relay_skip(5)

    def test_alert_only_while_skipping(self):
        assert self.chimes.get_alerts() == []
        self.chimes.skip()
        alerts = self.chimes.get_alerts()
        assert len(alerts) == 1 and alerts[0].startswith("Skipping door chimes until ")
        self.clock.t += 120
        assert self.chimes.get_alerts() == []

    def test_null_chime_plays_nothing(self):
        chimes = self.build(door_open_chime=None)
        chimes.play_door_open()
        assert self.sent == []

    def test_full_url_chime_is_used_as_is(self):
        chimes = self.build(door_open_chime='http://example.com/a.mp3')
        chimes.play_door_open()
        assert self.sent == [('ZmwSpeakerAnnounce', 'play_asset', {'vol': 40, 'public_www': 'http://example.com/a.mp3'})]

    def test_missing_chime_file_fails_at_startup(self):
        with pytest.raises(ValueError):
            self.build(door_open_chime='/missing.mp3')

    def test_skip_time_out_of_range_fails_at_startup(self):
        with pytest.raises(ValueError):
            self.build(chime_skip_secs=601)
        with pytest.raises(ValueError):
            self.build(chime_skip_secs=4)
