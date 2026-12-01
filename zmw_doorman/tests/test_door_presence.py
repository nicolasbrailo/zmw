"""Unit tests for door_presence.py"""
import pytest

from door_presence import DoorPresence


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


class TestDoorPresence:
    def setup_method(self):
        self.clock = FakeClock()
        self.welcomed = []
        self.presence = DoorPresence({'presence_correlation_window_secs': 60}, self.welcomed.append,
                                     now=self.clock.now)

    def home(self, user):
        self.presence.on_user_home({'user': user, 'device_hostname': f'{user}-phone'})

    def away(self, user):
        self.presence.on_user_away({'user': user, 'device_hostname': f'{user}-phone'})

    def test_window_is_required(self):
        with pytest.raises(KeyError):
            DoorPresence({}, self.welcomed.append)

    def test_phone_after_door_open_is_welcomed(self):
        self.presence.on_door_open()
        self.clock.t += 30
        self.home('Alice')
        assert self.welcomed == ['Alice']

    def test_phone_long_after_door_open_is_not_welcomed(self):
        self.presence.on_door_open()
        self.clock.t += 61
        self.home('Alice')
        assert self.welcomed == []

    def test_phone_without_door_open_is_not_welcomed(self):
        self.home('Alice')
        assert self.welcomed == []

    def test_phone_before_door_open_is_not_welcomed(self):
        """The door already chimed when it opened"""
        self.home('Alice')
        self.clock.t += 30
        self.presence.on_door_open()
        assert self.welcomed == []

    def test_door_open_is_matched_to_one_user(self):
        self.presence.on_door_open()
        self.home('Alice')
        self.home('Bob')
        assert self.welcomed == ['Alice']

    def test_door_open_matched_to_an_earlier_phone_doesnt_welcome_the_next(self):
        self.home('Alice')
        self.presence.on_door_open()
        self.home('Bob')
        assert self.welcomed == []

    def test_user_arrival_is_matched_to_one_door_open(self):
        """Alice's phone matched the first door open: the next door open is unexplained, and welcomes the next phone"""
        self.home('Alice')
        self.presence.on_door_open()
        self.clock.t += 5
        self.presence.on_door_open()
        self.home('Bob')
        assert self.welcomed == ['Bob']

    def test_user_away_forgets_their_arrival(self):
        self.home('Alice')
        self.away('Alice')
        self.presence.on_door_open()
        self.home('Bob')
        assert self.welcomed == ['Bob']

    def test_messages_without_user_are_ignored(self):
        self.presence.on_door_open()
        self.presence.on_user_home({})
        self.presence.on_user_away({})
        assert self.welcomed == []
        self.home('Alice')
        assert self.welcomed == ['Alice']
