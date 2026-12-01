"""Who is coming home through the door, from the known users' phones (ZmwUnifiClientmon's user_home / user_away).

A phone joining the network and the door opening within presence_correlation_window_secs of each other are the same
user coming home. Phones may take 30+ seconds to join, so either may come first:
- Phone first, then the door: the user is back. Nothing is played (the door already chimed).
- Door first, then the phone: the user was quick to open the door, and is welcomed (late) with welcome(user).
A user's arrival is matched to one door opening, and a door opening to one user.
"""
import time

from zzmw_lib.logs import build_logger

log = build_logger("DoorPresence")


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

    def on_user_home(self, msg):
        user = msg.get("user")
        if not user:
            return
        now = self._now()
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
        self._last_user_arrived.pop(user, None)
        log.info("%s left home (device: %s)", user, msg.get("device_hostname", "?"))

    def on_door_open(self):
        now = self._now()
        for user, arrived_t in list(self._last_user_arrived.items()):
            if now - arrived_t <= self._window_secs:
                log.info("%s is back home", user)
                del self._last_user_arrived[user]
                self._last_door_open = None
                return
        self._last_door_open = now
