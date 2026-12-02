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


def person(t, sid='s1', night=False, trigger='motion'):
    return {'session_id': sid, 'cam_alias': 'doorbell', 'trigger': trigger, 'timestamp': t,
            'day_night': 'night' if night else 'day'}


def identified(t, vid='visitor_3', name='Alice', sid='s1'):
    return {**person(t, sid), 'visitor_id': vid, 'name': name}


class TestDoorPresenceSignals:
    def setup_method(self):
        self.clock = FakeClock()
        self.presence = DoorPresence({'presence_correlation_window_secs': 60}, lambda user: None,
                                     now=self.clock.now)

    def signals(self):
        return self.presence.get_signals()

    def test_no_signals(self):
        assert self.signals() == {'phones_home': {}, 'person_seen': None, 'people_identified': {}}

    def test_phones_home_and_when_they_joined(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.clock.t += 10
        self.presence.on_user_home({'user': 'Bob'})
        assert self.signals()['phones_home'] == {'Alice': 1000.0, 'Bob': 1010.0}

    def test_phone_away_is_not_home(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.presence.on_user_away({'user': 'Alice'})
        assert self.signals()['phones_home'] == {}

    def test_phone_stays_home_after_its_arrival_is_matched_to_a_door_open(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.presence.on_door_open()
        assert self.signals()['phones_home'] == {'Alice': 1000.0}

    def test_phone_joining_after_door_open_is_home(self):
        self.presence.on_door_open()
        self.presence.on_user_home({'user': 'Alice'})
        assert self.signals()['phones_home'] == {'Alice': 1000.0}

    def test_person_seen_uses_the_camera_time(self):
        self.presence.on_visitor_event('on_person_detected', person(990.0, night=True))
        assert self.signals()['person_seen'] == {'t': 990.0, 'session_id': 's1', 'day_night': 'night'}

    def test_person_seen_without_timestamp_uses_now(self):
        msg = person(None)
        del msg['timestamp']
        self.presence.on_visitor_event('on_person_detected', msg)
        assert self.signals()['person_seen']['t'] == 1000.0

    def test_latest_person_seen_wins(self):
        self.presence.on_visitor_event('on_person_detected', person(990.0, sid='s1'))
        self.presence.on_visitor_event('on_person_detected', person(995.0, sid='s2'))
        assert self.signals()['person_seen']['session_id'] == 's2'

    def test_known_face_is_identified_and_is_a_person_seen(self):
        self.presence.on_visitor_event('on_face_identified', identified(995.0))
        assert self.signals()['people_identified'] == {
            'visitor_3': {'t': 995.0, 'name': 'Alice', 'session_id': 's1'}}
        assert self.signals()['person_seen']['t'] == 995.0

    def test_face_doesnt_move_person_seen_back_in_time(self):
        self.presence.on_visitor_event('on_person_detected', person(998.0, sid='s2'))
        self.presence.on_visitor_event('on_face_identified', identified(995.0, sid='s1'))
        assert self.signals()['person_seen']['session_id'] == 's2'

    def test_unrecognised_face_is_unknown(self):
        self.presence.on_visitor_event('on_face_detected', person(995.0))
        assert self.signals()['people_identified'] == {
            'unknown': {'t': 995.0, 'name': None, 'session_id': 's1'}}

    def test_each_person_keeps_their_last_sighting(self):
        self.presence.on_visitor_event('on_face_identified', identified(990.0, vid='visitor_3', name='Alice'))
        self.presence.on_visitor_event('on_face_identified', identified(995.0, vid='visitor_5', name='Bob'))
        self.presence.on_visitor_event('on_face_identified', identified(999.0, vid='visitor_3', name='Alice'))
        people = self.signals()['people_identified']
        assert people['visitor_3']['t'] == 999.0
        assert people['visitor_5']['t'] == 995.0

    def test_injected_sessions_are_ignored(self):
        self.presence.on_visitor_event('on_person_detected', person(995.0, trigger='injected'))
        self.presence.on_visitor_event('on_face_identified', {**identified(995.0), 'trigger': 'injected'})
        assert self.signals()['person_seen'] is None
        assert self.signals()['people_identified'] == {}

    def test_other_visitor_events_are_ignored(self):
        self.presence.on_visitor_event('on_new_frequent_visitor', identified(995.0))
        assert self.signals()['people_identified'] == {}

    def test_door_open_logs_signals_without_changing_them(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.presence.on_visitor_event('on_face_identified', identified(995.0))
        before = self.signals()
        self.presence.on_door_open()
        assert self.signals() == before

    def test_sightings_are_forgotten_after_10_minutes(self):
        self.presence.on_visitor_event('on_face_identified', identified(1000.0))
        self.clock.t += 601
        self.presence.on_door_open()
        assert self.signals()['person_seen'] is None
        assert self.signals()['people_identified'] == {}

    def test_recent_sightings_are_kept(self):
        self.presence.on_visitor_event('on_face_identified', identified(1000.0, vid='visitor_3'))
        self.clock.t += 500
        self.presence.on_visitor_event('on_face_identified', identified(1500.0, vid='visitor_5', name='Bob'))
        self.clock.t += 200
        # visitor_3 was seen 700s ago, visitor_5 200s ago
        self.presence.on_door_open()
        assert list(self.signals()['people_identified']) == ['visitor_5']
        assert self.signals()['person_seen']['t'] == 1500.0

    def test_phones_dont_expire(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.clock.t += 86400
        self.presence.on_door_open()
        assert self.signals()['phones_home'] == {'Alice': 1000.0}

    def test_door_open_returns_snapshot_relative_to_now(self):
        self.presence.on_user_home({'user': 'Alice'})
        self.clock.t += 40
        self.presence.on_visitor_event('on_person_detected', person(1030.0, sid='s2'))
        self.presence.on_visitor_event('on_face_identified', identified(1032.0, sid='s2'))
        self.presence.on_visitor_event('on_face_detected', person(1035.4, sid='s2'))
        assert self.presence.on_door_open() == {
            'phones_home': [{'user': 'Alice', 'joined_secs_ago': 40}],
            'person_seen': {'secs_ago': 5, 'day_night': 'day', 'session_id': 's2'},
            'people_identified': [
                {'who': 'visitor_3', 'name': 'Alice', 'secs_ago': 8, 'session_id': 's2'},
                {'who': 'unknown', 'name': None, 'secs_ago': 5, 'session_id': 's2'},
            ],
        }

    def test_door_open_snapshot_without_signals(self):
        assert self.presence.on_door_open() == {'phones_home': [], 'person_seen': None, 'people_identified': []}

    def test_door_open_returns_snapshot_when_matched_to_a_phone(self):
        self.presence.on_user_home({'user': 'Alice'})
        snapshot = self.presence.on_door_open()
        assert snapshot['phones_home'] == [{'user': 'Alice', 'joined_secs_ago': 0}]
