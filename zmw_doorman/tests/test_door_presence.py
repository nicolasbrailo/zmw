"""Unit tests for door_presence.py"""
import pytest

from door_presence import DoorPresence, ANSWERING_DOOR, ARRIVING, UNKNOWN, LIKELY_LEAVING, LEAVING, UNKNOWN_PERSON


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


def person(t, sid='s1', night=False, trigger='motion', into_session=0):
    return {'session_id': sid, 'cam_alias': 'doorbell', 'trigger': trigger, 'timestamp': t, 't': into_session,
            'day_night': 'night' if night else 'day'}


def known_face(t, vid='visitor_3', name='Alice', sid='s1', img='/shared/alice.jpg', into_session=0):
    return {**person(t, sid, into_session=into_session), 'visitor_id': vid, 'name': name, 'notify_img_path': img}


def unknown_face(t, sid='s1', img='/shared/unknown.jpg'):
    return {**person(t, sid), 'closest': None, 'notify_img_path': img}


def still_present(t, known=(('visitor_3', 'Alice'),), unknown=False, sid='s1', into_session=0):
    return {**person(t, sid, into_session=into_session),
            'known': [{'visitor_id': vid, 'name': name} for vid, name in known], 'unknown': unknown}


class TestDoorPresence:
    def setup_method(self):
        self.clock = FakeClock()
        self.decisions = []
        self.welcomed = []
        self.presence = DoorPresence({'presence_correlation_window_secs': 60}, self.decisions.append,
                                     self.welcomed.append, now=self.clock.now)

    def phone(self, user):
        self.presence.on_user_home({'user': user, 'device_hostname': f'{user}-phone'})

    def seen(self, subtopic, msg):
        self.presence.on_visitor_event(subtopic, msg)

    def open_door(self):
        """Opens the door; it's decided at once"""
        n = len(self.decisions)
        self.presence.on_door_open()
        assert len(self.decisions) == n + 1
        return self.decisions[-1]

    def test_window_is_required(self):
        with pytest.raises(KeyError):
            DoorPresence({}, self.decisions.append, self.welcomed.append)

    # Leaving

    def test_nothing_seen_is_leaving(self):
        decision = self.open_door()
        assert decision['event'] == LEAVING
        assert decision['people'] == [] and decision['welcome'] == []

    def test_person_seen_earlier_by_day_is_likely_leaving(self):
        self.seen('on_person_detected', person(970.0))
        assert self.open_door()['event'] == LIKELY_LEAVING

    def test_signals_older_than_the_window_dont_count(self):
        self.seen('on_face_identified', known_face(939.0))
        self.phone('Bob')
        self.clock.t += 61
        self.presence.on_ring()
        decision = self.open_door()
        # Only the ring (just now) counts: the face and the phone are 61+ seconds old
        assert decision['event'] == ANSWERING_DOOR
        assert decision['welcome'] == []

    # Arriving

    def test_known_face_is_arriving_and_welcomed(self):
        self.seen('on_face_identified', known_face(990.0))
        decision = self.open_door()
        assert decision['event'] == ARRIVING
        assert decision['people'] == ['Alice'] and decision['welcome'] == ['Alice']
        assert decision['img'] == '/shared/alice.jpg'

    def test_unknown_face_is_arriving_but_not_welcomed(self):
        self.seen('on_face_detected', unknown_face(990.0))
        decision = self.open_door()
        assert decision['event'] == ARRIVING
        assert decision['people'] == [UNKNOWN_PERSON] and decision['welcome'] == []
        assert decision['img'] == '/shared/unknown.jpg'

    def test_known_and_unknown_faces(self):
        self.seen('on_face_identified', known_face(990.0))
        self.seen('on_face_detected', unknown_face(991.0))
        decision = self.open_door()
        assert decision['people'] == ['Alice', UNKNOWN_PERSON] and decision['welcome'] == ['Alice']

    def test_phone_joined_before_is_arriving(self):
        self.phone('Alice')
        self.clock.t += 30
        decision = self.open_door()
        assert decision['event'] == ARRIVING and decision['welcome'] == ['Alice']
        # No face: nothing to picture
        assert decision['img'] is None

    def test_phone_and_face_of_the_same_person_are_one(self):
        self.phone('Alice')
        self.seen('on_face_identified', known_face(995.0))
        assert self.open_door()['people'] == ['Alice']

    def test_person_seen_just_before_is_arriving(self):
        self.seen('on_person_detected', person(992.0))
        decision = self.open_door()
        assert decision['event'] == ARRIVING
        assert decision['people'] == [UNKNOWN_PERSON] and decision['welcome'] == []

    def test_person_seen_earlier_at_night_is_unknown(self):
        self.seen('on_person_detected', person(970.0, night=True))
        decision = self.open_door()
        assert decision['event'] == UNKNOWN
        assert decision['welcome'] == []

    def test_several_people_get_the_first_motion_snapshot(self):
        self.presence.on_motion('/snaps/first.jpg')
        self.clock.t += 5
        self.presence.on_motion('/snaps/second.jpg')
        self.seen('on_face_identified', known_face(1004.0))
        self.seen('on_face_identified', known_face(1004.5, vid='visitor_5', name='Bob', img='/shared/bob.jpg'))
        decision = self.open_door()
        assert decision['people'] == ['Alice', 'Bob']
        assert decision['img'] == '/snaps/first.jpg'

    def test_several_people_without_snapshot_get_a_face(self):
        self.seen('on_face_identified', known_face(995.0))
        self.seen('on_face_detected', unknown_face(996.0))
        assert self.open_door()['img'] == '/shared/alice.jpg'

    # Faces still seen (on_people_still_present)

    def test_face_still_seen_waiting_at_the_door_is_arriving(self):
        """Seen 110 seconds before the door opened, still seen 5 seconds before it: arriving, with the first picture"""
        self.seen('on_face_identified', known_face(890.0))
        self.seen('on_people_still_present', still_present(995.0, into_session=105))
        decision = self.open_door()
        assert decision['event'] == ARRIVING
        assert decision['people'] == ['Alice'] and decision['welcome'] == ['Alice']
        assert decision['img'] == '/shared/alice.jpg'
        # One sighting per face, from when it was last seen
        assert decision['evidence']['faces'] == [{'who': 'visitor_3', 'name': 'Alice', 'secs_before': 5,
                                                  'session_id': 's1'}]
        assert decision['evidence']['person']['secs_before'] == 5

    def test_unknown_face_still_seen_is_arriving(self):
        self.seen('on_face_detected', unknown_face(890.0))
        self.seen('on_people_still_present', still_present(995.0, known=(), unknown=True, into_session=105))
        decision = self.open_door()
        assert decision['event'] == ARRIVING
        assert decision['people'] == [UNKNOWN_PERSON] and decision['img'] == '/shared/unknown.jpg'

    def test_face_only_seen_as_still_present_counts_without_picture(self):
        """Its first sighting was forgotten (or missed)"""
        self.seen('on_people_still_present', still_present(995.0, into_session=300))
        decision = self.open_door()
        assert decision['event'] == ARRIVING and decision['welcome'] == ['Alice']
        assert decision['img'] is None

    def test_still_present_of_a_session_used_by_a_door_opening_doesnt_explain_the_next(self):
        """Alice came in; her session goes on for a while, and someone leaves"""
        self.seen('on_face_identified', known_face(995.0))
        assert self.open_door()['event'] == ARRIVING
        self.clock.t += 20
        self.seen('on_people_still_present', still_present(1015.0, into_session=25))
        self.clock.t += 20
        assert self.open_door()['event'] == LEAVING

    def test_still_present_after_the_door_opened_doesnt_welcome_again(self):
        self.seen('on_face_identified', known_face(995.0))
        assert self.open_door()['welcome'] == ['Alice']
        self.clock.t += 5
        self.seen('on_people_still_present', still_present(1004.0, into_session=14))
        assert self.welcomed == []

    def test_still_present_of_someone_walking_out_is_ignored(self):
        self.open_door()
        self.clock.t += 5
        self.seen('on_people_still_present', still_present(1005.0, into_session=1))
        assert self.welcomed == []
        self.clock.t += 20
        assert self.open_door()['event'] == LEAVING

    # Answering the door

    def test_ring_is_answering_door(self):
        self.presence.on_ring()
        self.seen('on_face_detected', unknown_face(1000.0))
        self.clock.t += 20
        decision = self.open_door()
        assert decision['event'] == ANSWERING_DOOR
        assert decision['welcome'] == []

    def test_known_person_who_rang_is_welcomed(self):
        self.seen('on_face_identified', known_face(995.0, name='Bob', vid='visitor_5'))
        self.presence.on_ring()
        decision = self.open_door()
        assert decision['event'] == ANSWERING_DOOR
        assert decision['welcome'] == ['Bob']

    # Signals are used up by the door opening they explain

    def test_door_opening_again_isnt_explained_by_the_same_signals(self):
        self.seen('on_face_identified', known_face(995.0))
        assert self.open_door()['event'] == ARRIVING
        self.clock.t += 30
        assert self.open_door()['event'] == LEAVING

    def test_new_session_after_a_door_opening_counts(self):
        self.seen('on_face_identified', known_face(995.0, sid='s1'))
        self.open_door()
        self.clock.t += 61
        self.seen('on_face_identified', known_face(1060.0, vid='visitor_5', name='Bob', sid='s2', into_session=5))
        assert self.open_door()['welcome'] == ['Bob']

    def test_ring_is_used_once(self):
        self.presence.on_ring()
        assert self.open_door()['event'] == ANSWERING_DOOR
        self.clock.t += 10
        assert self.open_door()['event'] == LEAVING

    def test_phone_join_is_used_once(self):
        self.phone('Alice')
        assert self.open_door()['welcome'] == ['Alice']
        self.clock.t += 10
        assert self.open_door()['event'] == LEAVING

    # Late faces and phones: they welcome, they don't change the decision

    def test_face_reported_after_the_door_opened_is_welcomed(self):
        """Seen before the door opened (its session started before), reported after: the chime already played"""
        assert self.open_door()['event'] == LEAVING
        self.clock.t += 2
        self.seen('on_face_identified', known_face(1000.5, into_session=3))
        assert self.welcomed == [['Alice']]

    def test_late_face_of_a_session_used_by_the_door_opening_is_welcomed(self):
        self.seen('on_person_detected', person(995.0, sid='s1'))
        assert self.open_door()['event'] == ARRIVING
        self.clock.t += 2
        self.seen('on_face_identified', known_face(1001.0, sid='s1', into_session=6))
        assert self.welcomed == [['Alice']]

    def test_late_unknown_face_isnt_welcomed(self):
        self.open_door()
        self.seen('on_face_detected', {**unknown_face(1000.5), 't': 3})
        assert self.welcomed == []

    def test_session_started_after_the_door_opened_is_someone_leaving(self):
        """Seen walking out: not welcomed, and it doesn't explain the next door opening"""
        self.open_door()
        self.clock.t += 5
        self.seen('on_face_identified', known_face(1005.0, into_session=1))
        assert self.welcomed == []
        self.clock.t += 20
        assert self.open_door()['event'] == LEAVING

    def test_late_face_long_after_the_door_opened_is_for_the_next_opening(self):
        self.open_door()
        self.clock.t += 61
        self.seen('on_face_identified', known_face(1061.0, sid='s2', into_session=1))
        assert self.welcomed == []
        assert self.open_door()['welcome'] == ['Alice']

    def test_phone_joining_after_the_door_opened_is_welcomed_late(self):
        self.open_door()
        self.clock.t += 30
        self.phone('Alice')
        assert self.welcomed == [['Alice']]

    def test_phone_joining_long_after_the_door_opened_isnt_welcomed(self):
        self.open_door()
        self.clock.t += 61
        self.phone('Alice')
        assert self.welcomed == []

    def test_phone_of_someone_welcomed_doesnt_explain_the_next_opening(self):
        self.seen('on_face_identified', known_face(995.0))
        self.open_door()
        self.clock.t += 20
        self.phone('Alice')
        assert self.welcomed == []
        self.clock.t += 20
        assert self.open_door()['event'] == LEAVING

    # Greetings: at most once every 30 minutes per person

    def test_greeting_isnt_repeated_within_30_minutes(self):
        self.seen('on_face_identified', known_face(995.0, sid='s1'))
        assert self.open_door()['welcome'] == ['Alice']
        self.clock.t += 600
        self.seen('on_face_identified', known_face(1599.0, sid='s2'))
        decision = self.open_door()
        # Still an arrival (the chime plays), but not welcomed again
        assert decision['event'] == ARRIVING and decision['people'] == ['Alice']
        assert decision['welcome'] == []

    def test_greeting_is_repeated_after_30_minutes(self):
        self.seen('on_face_identified', known_face(995.0, sid='s1'))
        self.open_door()
        self.clock.t += 1801
        self.seen('on_face_identified', known_face(2800.0, sid='s2'))
        assert self.open_door()['welcome'] == ['Alice']

    def test_greeting_cooloff_is_per_person(self):
        self.seen('on_face_identified', known_face(995.0, sid='s1'))
        self.open_door()
        self.clock.t += 60
        self.seen('on_face_identified', known_face(1059.0, sid='s2'))
        self.seen('on_face_identified', known_face(1059.0, vid='visitor_5', name='Bob', sid='s2'))
        assert self.open_door()['welcome'] == ['Bob']

    def test_late_welcomes_respect_the_cooloff(self):
        self.seen('on_face_identified', known_face(995.0, sid='s1'))
        self.open_door()
        self.clock.t += 300
        self.open_door()
        self.clock.t += 10
        self.phone('Alice')
        assert self.welcomed == []

    # Other signals

    def test_phone_away_isnt_arriving(self):
        self.phone('Alice')
        self.presence.on_user_away({'user': 'Alice'})
        assert self.open_door()['event'] == LEAVING

    def test_phones_home_are_in_the_evidence(self):
        self.phone('Alice')
        self.clock.t += 100
        decision = self.open_door()
        assert decision['event'] == LEAVING
        assert decision['evidence']['phones_home'] == ['Alice']

    def test_evidence_times_are_seconds_before_the_door_opened(self):
        self.phone('Alice')
        self.clock.t += 40
        self.presence.on_ring()
        self.seen('on_person_detected', person(1032.0, sid='s2'))
        self.seen('on_face_identified', known_face(1035.4, sid='s2'))
        self.clock.t += 5
        evidence = self.open_door()['evidence']
        assert evidence['phones_joined'] == [{'user': 'Alice', 'secs_before': 45}]
        assert evidence['ring_secs_before'] == 5
        assert evidence['faces'] == [{'who': 'visitor_3', 'name': 'Alice', 'secs_before': 10, 'session_id': 's2'}]
        assert evidence['person'] == {'secs_before': 10, 'day_night': 'day', 'session_id': 's2'}

    def test_injected_sessions_are_ignored(self):
        self.seen('on_face_identified', {**known_face(995.0), 'trigger': 'injected'})
        self.seen('on_person_detected', person(995.0, trigger='injected'))
        assert self.open_door()['event'] == LEAVING

    def test_other_visitor_events_are_ignored(self):
        self.seen('on_new_frequent_visitor', known_face(995.0))
        assert self.open_door()['event'] == LEAVING

    def test_messages_without_user_are_ignored(self):
        self.presence.on_user_home({})
        self.presence.on_user_away({})
        assert self.open_door()['event'] == LEAVING

    def test_signals_are_forgotten_after_10_minutes(self):
        self.seen('on_face_identified', known_face(1000.0))
        self.presence.on_motion('/snaps/a.jpg')
        self.clock.t += 601
        self.presence.on_door_open()
        assert self.presence._sightings == [] and self.presence._motion_snaps == []
