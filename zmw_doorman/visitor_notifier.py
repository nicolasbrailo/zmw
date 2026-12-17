"""SMS notifications for people at the door, from ZmwVisitorDetect's events.

One message per visit, preferably with a face: a session's on_person_detected starts a wait of
visitor_face_wait_secs; a face (identified or not) arriving in that time is sent at once, else the person picture
is sent when the wait ends. At night faces are never analysed, so the person picture goes out at once. A face
arriving after the person picture is sent as one follow-up (so is a second person, or an unknown face later
identified). The person picture ("Someone is at the door") is disabled for now: too noisy with passersby, until it's
gated on distance to the camera. A known visitor isn't sent again within visitor_notify_repeat_secs, so someone lingering
at the door doesn't spam: we already have their picture (and know if they were misidentified). "Unknown visitor" and
"someone" may be different people every time, so they use the shorter visitor_notify_unknown_repeat_secs.

A newly discovered regular visitor (on_new_frequent_visitor) is announced separately, through send_new_visitor
(reason door_new_visitor): it's rare, and says who to name in ZmwVisitorDetect's visitor_names.

When the door opens for people arriving (DoorPresence's decision), and their faces were seen, one message says who came
in ("X is home"), through send_arrival (reason door_arrival). Its picture is the face's crop for one person, else the
camera's first motion snapshot; if all those faces were already sent within their repeat time (eg "X is at the door"
a minute before), it's sent without a picture. Either way, the arrival counts as sending them. Arrivals without a face
(eg only a phone, or a person at night) aren't sent.
"""
import threading
import time

from zzmw_lib.logs import build_logger

from door_presence import ARRIVING, UNKNOWN_PERSON

log = build_logger("VisitorNotifier")

# Follow-ups per session, after the first message
_MAX_FOLLOW_UPS = 1
# Sessions last at most a few minutes (ZmwVisitorDetect's max_session_s)
_FORGET_SESSION_SECS = 600

_PERSON = 'on_person_detected'
_NEW_VISITOR = 'on_new_frequent_visitor'
_FACE_EVENTS = ('on_face_identified', 'on_face_detected')


class _Session:
    def __init__(self, session_id, now):
        self.id = session_id
        self.started = now
        self.person = None        # its on_person_detected
        self.cancel_wait = None
        self.messages = 0         # sent (or suppressed as a repeat)
        self.who = set()          # who keys messaged in this session


class VisitorNotifier:
    def __init__(self, cfg, send_photo, schedule, on_sent=lambda session_id, text: None,
                 send_new_visitor=lambda path, text: None, send_arrival=lambda path, text: None, now=time.time):
        """
        Args:
            cfg: Service config; the visitor_* keys are required (no defaults: KeyError at startup if missing)
            send_photo: fn(path, msg) that sends a photo over SMS
            schedule: fn(delay_secs, callback) -> cancel fn
            on_sent: fn(session_id, text), after each message sent (eg for the door history)
            send_new_visitor: fn(path, text) that announces a new regular visitor (path may be None)
            send_arrival: fn(path, text) that announces people who came in through the door (path may be None)
            now: Clock
        """
        self._wait_secs = cfg['visitor_face_wait_secs']
        self._repeat_secs = cfg['visitor_notify_repeat_secs']
        self._unknown_repeat_secs = cfg['visitor_notify_unknown_repeat_secs']
        self._notify_injected = cfg['visitor_notify_injected']
        self._send_photo = send_photo
        self._on_sent = on_sent
        self._send_new_visitor = send_new_visitor
        self._send_arrival = send_arrival
        self._schedule = schedule
        self._now = now
        self._lock = threading.Lock()
        self._sessions = {}       # session_id -> _Session
        self._last_sent = {}      # who key -> when

    def on_visitor_event(self, subtopic, msg):
        if subtopic != _PERSON and subtopic != _NEW_VISITOR and subtopic not in _FACE_EVENTS:
            return
        if not isinstance(msg, dict) or not msg.get('session_id'):
            log.error("Bad %s from ZmwVisitorDetect, no session_id: %s", subtopic, msg)
            return
        if msg.get('trigger') == 'injected' and not self._notify_injected:
            log.info("Not notifying %s from injected (test) session %s", subtopic, msg['session_id'])
            return
        if subtopic == _NEW_VISITOR:
            self._announce_new_visitor(msg)
            return
        with self._lock:
            now = self._now()
            self._sessions = {sid: s for sid, s in self._sessions.items()
                              if now - s.started < _FORGET_SESSION_SECS}
            sid = msg['session_id']
            session = self._sessions.setdefault(sid, _Session(sid, now))
            if subtopic == _PERSON:
                self._on_person(sid, session, msg)
            else:
                self._on_face(session, msg)

    def on_door_decision(self, decision):
        """DoorPresence decided what a door opening was"""
        if decision['event'] != ARRIVING or not decision['faces']:
            return
        names = ['someone unknown' if who == UNKNOWN_PERSON else who for who in decision['people']]
        text = f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} home"
        with self._lock:
            now = self._now()
            # Their pictures were already sent (eg "X is at the door"): another one says nothing new
            already_sent = all(self._sent_recently(face['who'], now) for face in decision['faces'])
            for face in decision['faces']:
                self._last_sent[face['who']] = now
        img = None if already_sent else decision['img']
        log.info("Announcing over SMS: %s (%s)", text, 'already sent their picture' if already_sent else img)
        self._send_arrival(img, text)

    def _sent_recently(self, who, now):
        """True if who was sent within their repeat time"""
        repeat_secs = self._repeat_secs if who not in (UNKNOWN_PERSON, 'someone') else self._unknown_repeat_secs
        return who in self._last_sent and now - self._last_sent[who] < repeat_secs

    def _announce_new_visitor(self, msg):
        name = msg.get('name') or msg.get('visitor_id')
        text = (f"New regular visitor: {name}, seen in {msg.get('visits')} visits on {msg.get('days')} days. "
                f"Name them in ZmwVisitorDetect's visitor_names ({msg.get('visitor_id')})")
        log.info("Announcing over SMS: %s", text)
        self._send_new_visitor(msg.get('notify_img_path'), text)

    def _on_person(self, sid, session, msg):
        if session.person is not None or session.messages:
            return
        session.person = msg
        if msg.get('day_night') == 'night':
            # No faces at night: nothing to wait for
            # TODO: Too noisy. We need to gate on distance (only announce if person is close to the camera, otherwise assume it's a passerby)
            # TODO self._send(session, 'someone', msg, "Someone is at the door")
            return
        session.cancel_wait = self._schedule(self._wait_secs, lambda: self._on_wait_over(sid))

    def _on_wait_over(self, sid):
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return
            session.cancel_wait = None
            if session.messages:
                return
            log.info("No face in %ss for session %s, not sending the person picture (disabled)", self._wait_secs, sid)
            # TODO: Too noisy. We need to gate on distance (only announce if person is close to the camera, otherwise assume it's a passerby)
            # TODO self._send(session, 'someone', session.person, "Someone is at the door")

    def _on_face(self, session, msg):
        if msg.get('visitor_id'):
            who, text = msg['visitor_id'], f"{msg.get('name') or msg['visitor_id']} is at the door"
        else:
            who, text = 'unknown', "Unknown visitor at the door"
        if session.messages > _MAX_FOLLOW_UPS or who in session.who:
            return
        if session.cancel_wait is not None:
            session.cancel_wait()
            session.cancel_wait = None
        self._send(session, who, msg, text)

    def _send(self, session, who, msg, text):
        session.messages += 1
        session.who.add(who)
        now = self._now()
        if self._sent_recently(who, now):
            log.info("Not sending '%s': sent %.0fs ago", text, now - self._last_sent[who])
            return
        img = msg.get('notify_img_path') or (session.person or {}).get('notify_img_path')
        if not img:
            log.warning("Can't send '%s': no notification image (is ZmwVisitorDetect's notification_img_dir set?)",
                        text)
            return
        self._last_sent[who] = now
        log.info("Visitor at the door, sending '%s' over SMS", text)
        self._send_photo(img, text)
        self._on_sent(session.id, text)
