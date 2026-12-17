"""Unit tests for visitor_notifier.py"""
import pytest

from visitor_notifier import VisitorNotifier


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.jobs = []   # [when, callback, cancelled]

    def now(self):
        return self.t

    def schedule(self, delay, callback):
        job = [self.t + delay, callback, False]
        self.jobs.append(job)

        def cancel():
            job[2] = True
        return cancel

    def advance(self, secs):
        self.t += secs
        for job in list(self.jobs):
            if job[0] <= self.t and not job[2]:
                job[2] = True
                job[1]()


def person(sid='s1', night=False, img='/tmp/shared/person.jpg', trigger='motion'):
    return {'session_id': sid, 'cam_alias': 'doorbell', 'trigger': trigger,
            'day_night': 'night' if night else 'day', 'notify_img_path': img}


def identified(sid='s1', vid='visitor_3', name='Belen', img='/tmp/shared/face.jpg'):
    return {'session_id': sid, 'cam_alias': 'doorbell', 'trigger': 'motion', 'day_night': 'day',
            'visitor_id': vid, 'name': name, 'notify_img_path': img}


def unknown(sid='s1', img='/tmp/shared/unknown.jpg'):
    return {'session_id': sid, 'cam_alias': 'doorbell', 'trigger': 'motion', 'day_night': 'day',
            'closest': None, 'notify_img_path': img}


CFG = {'visitor_face_wait_secs': 5, 'visitor_notify_repeat_secs': 1800, 'visitor_notify_unknown_repeat_secs': 120,
       'visitor_notify_injected': False}


class TestVisitorNotifier:
    def setup_method(self):
        self.clock = FakeClock()
        self.sent = []
        self.notifier = VisitorNotifier(CFG,
                                        lambda path, text: self.sent.append((path, text)),
                                        self.clock.schedule, now=self.clock.now)

    def ev(self, subtopic, msg):
        self.notifier.on_visitor_event(subtopic, msg)

    def test_face_within_wait_is_sent_instead_of_person(self):
        self.ev('on_person_detected', person())
        self.clock.advance(3)
        self.ev('on_face_identified', identified())
        assert self.sent == [('/tmp/shared/face.jpg', 'Belen is at the door')]
        self.clock.advance(10)
        assert len(self.sent) == 1

    # "Someone is at the door" (person without a face) is disabled until it's gated on distance (see visitor_notifier)
    def test_no_face_sends_nothing_after_wait(self):
        self.ev('on_person_detected', person())
        self.clock.advance(6)
        assert not self.sent

    def test_late_face_is_sent(self):
        self.ev('on_person_detected', person())
        self.clock.advance(6)
        self.ev('on_face_detected', unknown())
        self.ev('on_face_identified', identified())
        assert self.sent == [('/tmp/shared/unknown.jpg', 'Unknown visitor at the door'),
                             ('/tmp/shared/face.jpg', 'Belen is at the door')]

    def test_unknown_then_identified_is_a_follow_up(self):
        self.ev('on_person_detected', person())
        self.ev('on_face_detected', unknown())
        self.ev('on_face_identified', identified())
        assert [t for _, t in self.sent] == ['Unknown visitor at the door', 'Belen is at the door']

    def test_night_person_sends_nothing(self):
        self.ev('on_person_detected', person(night=True))
        self.clock.advance(10)
        assert not self.sent

    def test_same_person_not_repeated_across_sessions(self):
        self.ev('on_person_detected', person('s1'))
        self.ev('on_face_identified', identified('s1'))
        self.clock.advance(60)
        self.ev('on_person_detected', person('s2'))
        self.ev('on_face_identified', identified('s2'))
        assert len(self.sent) == 1
        # Someone else in the second session still gets through
        self.ev('on_face_identified', identified('s2', vid='visitor_4', name='Emma'))
        assert self.sent[-1][1] == 'Emma is at the door'
        # Still lingering minutes later: no new picture
        self.clock.advance(600)
        self.ev('on_person_detected', person('s3'))
        self.ev('on_face_identified', identified('s3'))
        assert len(self.sent) == 2
        self.clock.advance(1201)
        self.ev('on_person_detected', person('s4'))
        self.ev('on_face_identified', identified('s4'))
        assert self.sent[-1][1] == 'Belen is at the door'

    def test_unknown_visitors_repeat_sooner(self):
        self.ev('on_person_detected', person('s1'))
        self.ev('on_face_detected', unknown('s1'))
        self.clock.advance(60)
        self.ev('on_person_detected', person('s2'))
        self.ev('on_face_detected', unknown('s2'))
        assert len(self.sent) == 1
        # May be someone else by now
        self.clock.advance(61)
        self.ev('on_person_detected', person('s3'))
        self.ev('on_face_detected', unknown('s3'))
        assert [t for _, t in self.sent] == ['Unknown visitor at the door'] * 2

    def test_injected_sessions_ignored_by_default(self):
        self.ev('on_person_detected', person(trigger='injected'))
        self.ev('on_face_identified', {**identified(), 'trigger': 'injected'})
        assert not self.sent

    def test_injected_sessions_notified_when_configured(self):
        notifier = VisitorNotifier({**CFG, 'visitor_notify_injected': True},
                                   lambda path, text: self.sent.append((path, text)),
                                   self.clock.schedule, now=self.clock.now)
        notifier.on_visitor_event('on_person_detected', person(trigger='injected'))
        notifier.on_visitor_event('on_face_identified', {**identified(), 'trigger': 'injected'})
        assert len(self.sent) == 1

    def test_face_without_image_uses_person_image(self):
        self.ev('on_person_detected', person())
        self.ev('on_face_identified', identified(img=None))
        assert self.sent == [('/tmp/shared/person.jpg', 'Belen is at the door')]

    def test_face_before_person_is_sent(self):
        self.ev('on_face_identified', identified())
        self.ev('on_person_detected', person())
        self.clock.advance(6)
        assert self.sent == [('/tmp/shared/face.jpg', 'Belen is at the door')]

    def test_sent_messages_are_reported_with_their_session(self):
        reported = []
        notifier = VisitorNotifier(CFG, lambda path, text: None, self.clock.schedule,
                                   lambda sid, text: reported.append((sid, text)), now=self.clock.now)
        notifier.on_visitor_event('on_person_detected', person('s1'))
        notifier.on_visitor_event('on_face_identified', identified('s1'))
        # A repeat isn't sent, so it isn't reported
        notifier.on_visitor_event('on_person_detected', person('s2'))
        notifier.on_visitor_event('on_face_identified', identified('s2'))
        assert reported == [('s1', 'Belen is at the door')]

    def test_new_regular_visitor_is_announced_separately(self):
        announced = []
        notifier = VisitorNotifier(CFG, lambda path, text: self.sent.append((path, text)), self.clock.schedule,
                                   send_new_visitor=lambda path, text: announced.append((path, text)),
                                   now=self.clock.now)
        msg = {'session_id': 's1', 'trigger': 'motion', 'visitor_id': 'visitor_5', 'name': 'Visitor 5',
               'visits': 3, 'days': 2, 'notify_img_path': '/tmp/shared/new.jpg'}
        notifier.on_visitor_event('on_new_frequent_visitor', msg)
        notifier.on_visitor_event('on_new_frequent_visitor', {**msg, 'trigger': 'injected'})
        assert not self.sent
        assert len(announced) == 1
        assert announced[0][0] == '/tmp/shared/new.jpg'
        assert announced[0][1].startswith('New regular visitor: Visitor 5, seen in 3 visits on 2 days')

    def test_missing_config_key_fails(self):
        for key in CFG:
            cfg = {k: v for k, v in CFG.items() if k != key}
            with pytest.raises(KeyError):
                VisitorNotifier(cfg, lambda path, text: None, self.clock.schedule, now=self.clock.now)

    def test_other_events_ignored(self):
        self.ev('on_new_frequent_visitor', {'session_id': 's1'})
        self.ev('on_person_detected', {'no': 'session'})
        self.clock.advance(6)
        assert not self.sent


class TestArrivalNotification:
    def setup_method(self):
        self.clock = FakeClock()
        self.sent = []
        self.arrivals = []
        self.notifier = VisitorNotifier(CFG, lambda path, text: self.sent.append((path, text)), self.clock.schedule,
                                        now=self.clock.now,
                                        send_arrival=lambda path, text: self.arrivals.append((path, text)))

    @staticmethod
    def decision(event, people, faces, img):
        return {'event': event, 'people': people, 'faces': faces, 'img': img}

    def test_arrival_with_faces_is_sent_once(self):
        faces = [{'who': 'visitor_3', 'name': 'Alice', 'img': '/f/alice.jpg'},
                 {'who': 'unknown', 'name': None, 'img': '/f/unknown.jpg'}]
        self.notifier.on_door_decision(self.decision('arriving', ['Alice', 'unknown'], faces, '/snaps/first.jpg'))
        assert self.arrivals == [('/snaps/first.jpg', 'Alice, someone unknown are home')]

    def test_arrival_after_their_picture_is_sent_without_one(self):
        self.notifier.on_visitor_event('on_face_identified', identified(vid='visitor_3', name='Belen'))
        self.clock.advance(53)
        faces = [{'who': 'visitor_3', 'name': 'Belen', 'img': '/f/belen.jpg'}]
        self.notifier.on_door_decision(self.decision('arriving', ['Belen'], faces, '/f/belen.jpg'))
        assert self.arrivals == [(None, 'Belen is home')]

    def test_arrival_with_a_new_face_keeps_the_picture(self):
        self.notifier.on_visitor_event('on_face_identified', identified(vid='visitor_3', name='Belen'))
        faces = [{'who': 'visitor_3', 'name': 'Belen', 'img': '/f/belen.jpg'},
                 {'who': 'visitor_4', 'name': 'Emma', 'img': '/f/emma.jpg'}]
        self.notifier.on_door_decision(self.decision('arriving', ['Belen', 'Emma'], faces, '/snaps/first.jpg'))
        assert self.arrivals == [('/snaps/first.jpg', 'Belen, Emma are home')]

    def test_arrival_after_their_picture_expired_keeps_the_picture(self):
        self.notifier.on_visitor_event('on_face_detected', unknown())
        self.clock.advance(121)
        faces = [{'who': 'unknown', 'name': None, 'img': '/f/unknown.jpg'}]
        self.notifier.on_door_decision(self.decision('arriving', ['unknown'], faces, '/f/unknown.jpg'))
        assert self.arrivals == [('/f/unknown.jpg', 'someone unknown is home')]

    def test_face_after_arrival_isnt_sent(self):
        faces = [{'who': 'visitor_3', 'name': 'Belen', 'img': '/f/belen.jpg'}]
        self.notifier.on_door_decision(self.decision('arriving', ['Belen'], faces, '/f/belen.jpg'))
        self.clock.advance(20)
        self.notifier.on_visitor_event('on_face_identified', identified(vid='visitor_3', name='Belen'))
        assert len(self.arrivals) == 1
        assert not self.sent

    def test_arrival_without_faces_isnt_sent(self):
        self.notifier.on_door_decision(self.decision('arriving', ['Alice'], [], None))
        assert self.arrivals == []

    def test_other_decisions_arent_sent(self):
        faces = [{'who': 'visitor_3', 'name': 'Alice', 'img': '/f/alice.jpg'}]
        for event in ('answering_door', 'unknown', 'likely_leaving', 'leaving'):
            self.notifier.on_door_decision(self.decision(event, ['Alice'], faces, '/f/alice.jpg'))
        assert self.arrivals == []
