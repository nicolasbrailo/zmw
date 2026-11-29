"""Unit tests for seen_senders.py"""
from datetime import datetime

from seen_senders import SeenSenders, NONE_KEY


class FakeCache:
    def __init__(self, stored=None):
        self.stored = stored

    def get(self, _key):
        return self.stored

    def set(self, _key, value):
        self.stored = value


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 10, 0, 0)

    def now(self):
        return self.t


class TestSeenSenders:
    def setup_method(self):
        self.cache = FakeCache()
        self.clock = Clock()
        self.seen = SeenSenders(self.cache.get, self.cache.set, self.clock.now)

    def test_records_source_and_reason(self):
        self.seen.record('zmw_doorman', 'doorbell')
        got = self.seen.get()
        assert got['zmw_doorman']['count'] == 1
        assert got['zmw_doorman']['reasons']['doorbell']['count'] == 1
        assert got['zmw_doorman']['reasons']['doorbell']['first_seen'] == '2026-11-28T10:00:00'

    def test_counts_and_last_seen(self):
        self.seen.record('zmw_doorman', 'doorbell')
        self.clock.t = datetime(2026, 11, 28, 11, 0, 0)
        self.seen.record('zmw_doorman', 'door_motion')
        got = self.seen.get()['zmw_doorman']
        assert got['count'] == 2
        assert got['first_seen'] == '2026-11-28T10:00:00'
        assert got['last_seen'] == '2026-11-28T11:00:00'
        assert got['reasons']['doorbell']['last_seen'] == '2026-11-28T10:00:00'
        assert got['reasons']['door_motion']['count'] == 1

    def test_missing_source_and_reason(self):
        self.seen.record(None, None)
        assert self.seen.get()[NONE_KEY]['reasons'][NONE_KEY]['count'] == 1

    def test_persists(self):
        self.seen.record('zmw_heating', 'heating_state')
        restarted = SeenSenders(self.cache.get, self.cache.set, self.clock.now)
        assert restarted.get()['zmw_heating']['reasons']['heating_state']['count'] == 1

    def test_get_is_a_copy(self):
        self.seen.record('zmw_heating', 'heating_state')
        self.seen.get()['zmw_heating']['count'] = 100
        assert self.seen.get()['zmw_heating']['count'] == 1
