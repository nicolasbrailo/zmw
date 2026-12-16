"""Who is coming or going through the door, decided once per door opening from the signals seen before it.

Signals (each forgotten after _SIGNAL_MAX_AGE_SECS):
- Phones (ZmwUnifiClientmon's user_home / user_away): which users' phones are on the network, and when each joined. A
  user whose phone isn't on the network may still be home (phone off, or not seen since we started: ZmwUnifiClientmon
  only announces changes).
- Camera (ZmwVisitorDetect, our doorbell camera only): people seen, and faces: known visitors by name, others as
  'unknown'. While their faces are still seen (on_people_still_present, every few seconds), their sighting moves to
  then: someone waiting at the door for minutes is still seen just before it opens. Sessions from clips injected for
  testing are ignored.
- Doorbell rings, and the camera's motion snapshots (for the picture of an arrival).

When the door opens, the signals within presence_correlation_window_secs before it decide at once what happened (the
chime tells people at home the door opened: it can't wait):
- ANSWERING_DOOR: the doorbell rang. Known people seen (faces or phones) are still coming in, and welcomed.
- ARRIVING: a face was seen (known or not), a phone joined, or a person was seen in the last _PERSON_ARRIVING_SECS.
  Known people are welcomed.
- UNKNOWN: at night (no faces), a person was seen, earlier than _PERSON_ARRIVING_SECS.
- LIKELY_LEAVING: by day, a person was seen, earlier than _PERSON_ARRIVING_SECS (but no face).
- LEAVING: nothing was seen.
A door opening uses up the signals that explain it: the camera sessions seen until then, the phones that joined and
the ring. So opening the door again a minute later isn't explained by them again.

Signals arriving after the door opened (within the window) don't change its decision (the chime already played), but
may still welcome known people (late):
- A face, from a camera session that started before the door opened: faces are reported a few seconds after they're
  seen. Sessions starting within _LEAVER_SESSION_SECS after the door opened are someone walking out: ignored.
- A phone joining the network: phones are slow to join (30+ seconds).
Each known person is welcomed at most once every _GREETING_COOLOFF_SECS, whoever saw them (they still get the chimes).
"""
import threading
import time

from zzmw_lib.logs import build_logger

log = build_logger("DoorPresence")

ANSWERING_DOOR = 'answering_door'
ARRIVING = 'arriving'
UNKNOWN = 'unknown'
LIKELY_LEAVING = 'likely_leaving'
LEAVING = 'leaving'

# Faces seen but not recognised as a known visitor, and people seen without a face
UNKNOWN_PERSON = 'unknown'

# A person (without a face) seen this recently before the door opened is someone coming in. Noisy (passers-by)
_PERSON_ARRIVING_SECS = 10
# Camera sessions starting this soon after the door opened are someone walking out
_LEAVER_SESSION_SECS = 30
# A known person isn't welcomed again for this long
_GREETING_COOLOFF_SECS = 1800
# Signals older than this are forgotten: far longer than anything that could still explain a door opening
_SIGNAL_MAX_AGE_SECS = 600


class DoorPresence:
    def __init__(self, cfg, on_decision, welcome, now=time.time):
        """
        Args:
            cfg: Service config (presence_correlation_window_secs)
            on_decision: fn(decision), once per door opening, when it opens (see _decide for its format)
            welcome: fn([name]), for known people coming in seen after their door opening was decided
            now: Clock
        """
        self._window_secs = cfg['presence_correlation_window_secs']
        self._on_decision = on_decision
        self._welcome = welcome
        self._now = now
        self._lock = threading.Lock()

        self._phones_home = {}         # {user: when their phone joined}, while it's on the network
        self._phone_joins = {}         # {user: when their phone joined}, until a door opening uses it
        # Camera sightings: {'t', 'session_id', 'day_night', 'face': None for a person, or {'who', 'name', 'img'}}
        self._sightings = []
        # {session_id: (door opening, arriving)}: sessions a door opening used up (arriving, seen before it opened) or
        # someone walking out (not arriving): they don't explain another door opening
        self._claimed_sessions = {}
        self._motion_snaps = []        # [(when, path)]
        self._last_ring = None

        self._door_opened_at = None    # Last door opening
        self._greeted = {}             # {name: when they were welcomed}

    def _forget_old(self, now):
        fresh = lambda t: now - t <= _SIGNAL_MAX_AGE_SECS
        self._sightings = [s for s in self._sightings if fresh(s['t'])]
        self._claimed_sessions = {sid: c for sid, c in self._claimed_sessions.items() if fresh(c[0])}
        self._motion_snaps = [(t, path) for t, path in self._motion_snaps if fresh(t)]
        self._phone_joins = {user: t for user, t in self._phone_joins.items() if fresh(t)}
        if self._last_ring is not None and not fresh(self._last_ring):
            self._last_ring = None
        self._greeted = {name: t for name, t in self._greeted.items() if now - t <= _GREETING_COOLOFF_SECS}

    def _greet(self, names, now):
        """Of names, those not welcomed in the last _GREETING_COOLOFF_SECS: they're welcomed now"""
        greet = [name for name in names if name not in self._greeted]
        for name in greet:
            self._greeted[name] = now
        return greet

    def _just_opened(self, now):
        """True within the window after the last door opening: what's seen then may be who opened it"""
        return self._door_opened_at is not None and now - self._door_opened_at <= self._window_secs

    def on_user_home(self, msg):
        user = msg.get("user")
        if not user:
            return
        with self._lock:
            now = self._now()
            self._forget_old(now)
            self._phones_home[user] = now
            greet = []
            if self._just_opened(now):
                # The last door opening explains this phone
                greet = self._greet([user], now)
                log.info("%s is back and was quick to open the door%s", user, '' if greet else ' (already welcomed)')
            else:
                log.info("%s arrived home (device: %s)", user, msg.get("device_hostname", "?"))
                self._phone_joins[user] = now
        if greet:
            self._welcome(greet)

    def on_user_away(self, msg):
        user = msg.get("user")
        if not user:
            return
        with self._lock:
            self._phones_home.pop(user, None)
            self._phone_joins.pop(user, None)
        log.info("%s left home (device: %s)", user, msg.get("device_hostname", "?"))

    def on_visitor_event(self, subtopic, msg):
        """An event from ZmwVisitorDetect, for our camera"""
        if subtopic not in ('on_person_detected', 'on_face_identified', 'on_face_detected', 'on_people_still_present'):
            return
        if msg.get('trigger') == 'injected':
            return
        greet = []
        with self._lock:
            now = self._now()
            self._forget_old(now)
            sid = msg.get('session_id')
            if subtopic == 'on_person_detected':
                faces = [None]
            elif subtopic == 'on_people_still_present':
                faces = [{'who': p['visitor_id'], 'name': p.get('name'), 'img': None} for p in msg.get('known') or []]
                if msg.get('unknown'):
                    faces.append({'who': UNKNOWN_PERSON, 'name': None, 'img': None})
            else:
                visitor_id = msg.get('visitor_id') if subtopic == 'on_face_identified' else None
                faces = [{'who': visitor_id or UNKNOWN_PERSON, 'name': msg.get('name') if visitor_id else None,
                          'img': msg.get('notify_img_path')}]
            # When the camera saw it (events about a face may arrive a few seconds after it was seen), and when its
            # session started (t is the seconds into the session)
            seen_t = msg.get('timestamp') or now
            session_started = seen_t - (msg.get('t') or 0)

            if sid not in self._claimed_sessions and self._just_opened(now):
                opened = self._door_opened_at
                if 0 <= opened - session_started <= self._window_secs:
                    # Someone seen before the door opened, reported after: who opened it
                    self._claimed_sessions[sid] = (opened, True)
                elif 0 < session_started - opened <= _LEAVER_SESSION_SECS:
                    log.info("Session %s started %.0fs after the door opened: someone walking out",
                             sid, session_started - opened)
                    self._claimed_sessions[sid] = (opened, False)
            if sid in self._claimed_sessions:
                opened, arriving = self._claimed_sessions[sid]
                # A door opening already used this session: it only welcomes known people coming in, seen late
                if arriving and opened == self._door_opened_at and self._just_opened(now):
                    greet = self._greet([f['name'] or f['who'] for f in faces if f and f['who'] != UNKNOWN_PERSON],
                                        now)
                    if greet:
                        log.info("%s is back, seen after the door opened", ', '.join(greet))
            else:
                for face in faces:
                    self._add_sighting(seen_t, sid, msg.get('day_night'), face,
                                       still_present=subtopic == 'on_people_still_present')
        if greet:
            self._welcome(greet)

    def _add_sighting(self, t, sid, day_night, face, still_present):
        """Someone seen at t. If still_present, a face already seen in this session moves its sighting to t (keeping its
        picture): they're still at the door"""
        if still_present:
            for s in reversed(self._sightings):
                if s['session_id'] == sid and s['face'] and s['face']['who'] == face['who']:
                    s['t'] = max(s['t'], t)
                    s['day_night'] = day_night
                    return
        self._sightings.append({'t': t, 'session_id': sid, 'day_night': day_night, 'face': face})

    def on_ring(self):
        with self._lock:
            self._last_ring = self._now()

    def on_motion(self, snap_path):
        """The camera saw motion; snap_path is its snapshot (may be None)"""
        if not snap_path:
            return
        with self._lock:
            self._motion_snaps.append((self._now(), snap_path))

    def on_door_open(self):
        """Decides at once what this door opening is, with what was seen until now. The decision goes to
        on_decision."""
        with self._lock:
            now = self._now()
            self._forget_old(now)
            self._door_opened_at = now
            decision = self._decide(now)
        self._on_decision(decision)

    def _in_window(self, t):
        return self._door_opened_at - t <= self._window_secs

    def _faces(self, now):
        return [s for s in self._sightings
                if s['face'] and s['session_id'] not in self._claimed_sessions and self._in_window(s['t'])
                and s['t'] <= now]

    def _recent_phone_joins(self, now):
        return {user: t for user, t in self._phone_joins.items() if self._in_window(t) and t <= now}

    def _decide(self, now):
        """What the door opening (now) was, from the signals until now:
        {'event': ANSWERING_DOOR, ARRIVING, UNKNOWN, LIKELY_LEAVING or LEAVING,
         'people': names of the known people coming in, and UNKNOWN_PERSON if someone else seems to be coming too,
         'welcome': known people to welcome (not welcomed in the last _GREETING_COOLOFF_SECS),
         'faces': [{'who', 'name', 'img'}] the faces seen (who is a visitor id or UNKNOWN_PERSON),
         'img': a picture of the people coming in (a face's crop if there's one person, else the camera's first motion
                snapshot), or None,
         'evidence': the signals used, for the history; times are seconds before the door opened}"""
        opened = self._door_opened_at
        faces = self._faces(now)
        phones = self._recent_phone_joins(now)
        ring = self._last_ring is not None and self._in_window(self._last_ring)
        people_seen = [s for s in self._sightings
                       if s['session_id'] not in self._claimed_sessions and self._in_window(s['t']) and s['t'] <= now]
        person_arriving = any(opened - s['t'] <= _PERSON_ARRIVING_SECS for s in people_seen)
        night = any(s['day_night'] == 'night' for s in people_seen)

        known = []
        for name in [s['face']['name'] or s['face']['who'] for s in faces if s['face']['who'] != UNKNOWN_PERSON] + \
                    list(phones):
            if name not in known:
                known.append(name)
        someone_unknown = (any(s['face']['who'] == UNKNOWN_PERSON for s in faces)
                           or (not known and person_arriving))
        people = known + ([UNKNOWN_PERSON] if someone_unknown else [])

        if ring:
            event = ANSWERING_DOOR
        elif known or someone_unknown:
            event = ARRIVING
        elif people_seen and night:
            event = UNKNOWN
        elif people_seen:
            event = LIKELY_LEAVING
        else:
            event = LEAVING

        unique_faces = {}
        for s in faces:
            # Faces only seen as still present have no picture of their own
            if s['face']['who'] not in unique_faces or unique_faces[s['face']['who']]['img'] is None:
                unique_faces[s['face']['who']] = s['face']
        unique_faces = list(unique_faces.values())
        img = None
        if len(people) > 1:
            snaps = [path for t, path in sorted(self._motion_snaps) if self._in_window(t) and t <= now]
            img = snaps[0] if snaps else None
        if img is None and unique_faces:
            img = unique_faces[0]['img']

        before = lambda t: round(opened - t)
        last_person = max(people_seen, key=lambda s: s['t'], default=None)
        decision = {
            'event': event,
            'people': people,
            'welcome': self._greet(known, now) if event in (ARRIVING, ANSWERING_DOOR) else [],
            'faces': unique_faces,
            'img': img,
            'evidence': {
                'faces': [{'who': s['face']['who'], 'name': s['face']['name'], 'secs_before': before(s['t']),
                           'session_id': s['session_id']} for s in faces],
                'phones_joined': [{'user': user, 'secs_before': before(t)} for user, t in phones.items()],
                'phones_home': sorted(self._phones_home),
                'ring_secs_before': before(self._last_ring) if ring else None,
                'person': last_person and {'secs_before': before(last_person['t']),
                                           'day_night': last_person['day_night'],
                                           'session_id': last_person['session_id']},
            },
        }

        # This opening used these signals up
        for s in self._sightings:
            self._claimed_sessions.setdefault(s['session_id'], (opened, True))
        self._sightings = []
        for user in phones:
            del self._phone_joins[user]
        if ring:
            self._last_ring = None

        log.info("Door opened: %s %s, evidence %s", event, people, decision['evidence'])
        return decision
