"""Who is coming home through the door, from the known users' phones (ZmwUnifiClientmon's user_home / user_away).

A phone joining the network and the door opening within presence_correlation_window_secs of each other are the same
user coming home. Phones may take 30+ seconds to join, so either may come first:
- Phone first, then the door: the user is back. Nothing is played (the door already chimed).
- Door first, then the phone: the user was quick to open the door, and is welcomed (late) with welcome(user).
A user's arrival is matched to one door opening, and a door opening to one user.

Signals, kept to decide who is coming or going when the door opens (logged on every door opening, for now):
- Phones: which users' phones are on the network, and since when (user_home). A user whose phone isn't on the network
  may still be home (phone off, or not seen since we started: ZmwUnifiClientmon only announces changes).
- Camera (ZmwVisitorDetect, our doorbell camera only): when a person was last seen, and when each person was last
  identified: known visitors by their visitor id, people whose face wasn't recognised as 'unknown'. Sessions from clips
  injected for testing are ignored. Sightings are forgotten after _SIGHTING_MAX_AGE_SECS.
on_door_open() returns the signals as of the door opening (times as seconds before it), for the door history.
"""
import time

from zzmw_lib.logs import build_logger

log = build_logger("DoorPresence")

# Key for faces seen but not recognised as a known visitor
UNKNOWN_PERSON = 'unknown'
# Camera sightings older than this are forgotten: far longer than anything that could still explain a door opening
_SIGHTING_MAX_AGE_SECS = 600


class DoorPresence:
    def __init__(self, cfg, welcome, now=time.time):
        """
        Args:
            cfg: Service config (presence_correlation_window_secs)
            welcome: fn(user), when a user's phone joined just after the door opened
            now: Clock
        """
        self._window_secs = cfg['presence_correlation_window_secs']
        self._welcome = welcome
        self._now = now
        self._last_user_arrived = {}   # {user: when their phone joined}, not yet matched to a door opening
        self._last_door_open = None    # When the door opened, if not yet matched to a user

        self._phones_home = {}         # {user: when their phone joined}, while it's on the network
        self._person_seen = None       # {'t', 'session_id', 'day_night'} of the last person seen by the camera
        self._people_identified = {}   # {visitor id or UNKNOWN_PERSON: {'t', 'name', 'session_id'}}, last time seen

    def get_signals(self):
        """The signals, as of now"""
        return {
            'phones_home': dict(self._phones_home),
            'person_seen': self._person_seen,
            'people_identified': dict(self._people_identified),
        }

    def on_user_home(self, msg):
        user = msg.get("user")
        if not user:
            return
        now = self._now()
        self._phones_home[user] = now
        if self._last_door_open is not None and now - self._last_door_open <= self._window_secs:
            log.info("%s is back and was quick to open the door", user)
            self._last_door_open = None
            self._welcome(user)
            return
        log.info("%s arrived home (device: %s)", user, msg.get("device_hostname", "?"))
        self._last_user_arrived[user] = now

    def on_user_away(self, msg):
        user = msg.get("user")
        if not user:
            return
        self._phones_home.pop(user, None)
        self._last_user_arrived.pop(user, None)
        log.info("%s left home (device: %s)", user, msg.get("device_hostname", "?"))

    def _forget_old_sightings(self, now):
        if self._person_seen is not None and now - self._person_seen['t'] > _SIGHTING_MAX_AGE_SECS:
            self._person_seen = None
        self._people_identified = {who: p for who, p in self._people_identified.items()
                                   if now - p['t'] <= _SIGHTING_MAX_AGE_SECS}

    def on_visitor_event(self, subtopic, msg):
        """An event from ZmwVisitorDetect, for our camera"""
        if subtopic not in ('on_person_detected', 'on_face_identified', 'on_face_detected'):
            return
        if msg.get('trigger') == 'injected':
            return
        self._forget_old_sightings(self._now())
        # When the camera saw it (events about a face may arrive a few seconds after it was seen)
        seen_t = msg.get('timestamp') or self._now()
        if subtopic == 'on_person_detected':
            self._person_seen = {'t': seen_t, 'session_id': msg.get('session_id'), 'day_night': msg.get('day_night')}
            return
        # A face is a person seen too: the person detector may not have reported them (yet)
        if self._person_seen is None or self._person_seen['t'] < seen_t:
            self._person_seen = {'t': seen_t, 'session_id': msg.get('session_id'), 'day_night': msg.get('day_night')}
        who = msg.get('visitor_id') if subtopic == 'on_face_identified' else None
        self._people_identified[who or UNKNOWN_PERSON] = {
            't': seen_t, 'name': msg.get('name') if who else None, 'session_id': msg.get('session_id')}

    def on_door_open(self):
        """The door opened. Returns the signals as of now, with times as seconds before now (see _snapshot)"""
        now = self._now()
        self._forget_old_sightings(now)
        snapshot = self._snapshot(now)
        # TODO: use presence signals to do something useful
        log.info("Door opened, presence signals: %s", snapshot)
        for user, arrived_t in list(self._last_user_arrived.items()):
            if now - arrived_t <= self._window_secs:
                log.info("%s is back home", user)
                del self._last_user_arrived[user]
                self._last_door_open = None
                return snapshot
        self._last_door_open = now
        return snapshot

    def _snapshot(self, now):
        """The signals, with times as seconds before now:
        {'phones_home': [{'user', 'joined_secs_ago'}],
         'person_seen': {'secs_ago', 'day_night', 'session_id'} or None,
         'people_identified': [{'who' (visitor id or UNKNOWN_PERSON), 'name', 'secs_ago', 'session_id'}]}"""
        ago = lambda t: round(now - t)
        person = self._person_seen
        return {
            'phones_home': [{'user': user, 'joined_secs_ago': ago(t)} for user, t in self._phones_home.items()],
            'person_seen': person and {'secs_ago': ago(person['t']), 'day_night': person['day_night'],
                                       'session_id': person['session_id']},
            'people_identified': [{'who': who, 'name': p['name'], 'secs_ago': ago(p['t']),
                                   'session_id': p['session_id']}
                                  for who, p in self._people_identified.items()],
        }
