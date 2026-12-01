""" Manages the door's sounds: rings, open door chimes, welcoming a user back

ZmwContactmon can play chimes for sensors, but we manage the door here so that we can merge it with presence data (camera, wifi).
Skipping chimes here (web UI or MQTT) is relayed to ZmwContactmon, so that it may also skip chimes at the same time. This is one
way, we don't listen for ZmwContactmon's skips, should someone set it there. Doorbell rings are never skipped.
"""
import os
import time
from datetime import datetime

from zzmw_lib.logs import build_logger

log = build_logger("DoorChimes")

# Range for skipping chimes. ZmwContactmon's shortest skip is 5s too.
_SKIP_MIN_SECS = 5
_SKIP_MAX_SECS = 600


class DoorChimes:
    def __init__(self, cfg, www_path, public_url_base, message_svc, now=time.time):
        """
        Args:
            cfg: Service config (door_open_chime, door_chime_volume, doorbell_announce_sound,
                 doorbell_announce_volume, chime_skip_secs)
            www_path: Local dir served at public_url_base; chimes configured as /file.mp3 are looked up here
            public_url_base: Public URL of www_path
            message_svc: fn(svc_name, cmd, payload), to message other services
            now: Clock
        """
        self._www_path = www_path
        self._public_url_base = public_url_base
        self._message_svc = message_svc
        self._now = now

        self._chime_door_open_url = self._chime_url(cfg, 'door_open_chime')
        self._chime_door_open_vol = cfg['door_chime_volume']
        self._chime_doorbell_url = self._chime_url(cfg, 'doorbell_announce_sound')
        self._chime_doorbell_vol = cfg['doorbell_announce_volume']

        self._skip_secs = int(cfg['chime_skip_secs'])
        if not _SKIP_MIN_SECS <= self._skip_secs <= _SKIP_MAX_SECS:
            raise ValueError(f"chime_skip_secs must be between {_SKIP_MIN_SECS} and {_SKIP_MAX_SECS} "
                             f"seconds, not {self._skip_secs}")
        # Chimes are skipped until this time (epoch)
        self._skip_until = 0

    def _chime_url(self, cfg, cfg_key):
        """A chime's public URL: cfg_key is null (no chime), a path in our www dir (eg /chime.mp3) or a full URL"""
        path = cfg[cfg_key]
        if path is None or not path.startswith('/'):
            return path
        if not os.path.isfile(os.path.join(self._www_path, '.' + path)):
            raise ValueError(f"{cfg_key} '{path}' is not a file in {self._www_path}")
        return self._public_url_base + path

    def play_door_open(self):
        if self._chime_door_open_url is None:
            return
        if self._skip_remaining_secs() > 0:
            log.info("Skipping chimes, not playing door open chime")
            return
        log.info("Door open, playing chime '%s'", self._chime_door_open_url)
        self._message_svc("ZmwSpeakerAnnounce", "play_asset", {'vol': self._chime_door_open_vol,
                                                               'public_www': self._chime_door_open_url})

    def play_doorbell_ring(self):
        if self._chime_doorbell_url is None:
            return
        log.info("Doorbell reports button pressed, announce '%s' over speakers", self._chime_doorbell_url)
        self._message_svc("ZmwSpeakerAnnounce", "play_asset", {'vol': self._chime_doorbell_vol,
                                                               'public_www': self._chime_doorbell_url})

    def play_welcome(self, user):
        """A user just came home through the door"""
        if self._skip_remaining_secs() > 0:
            log.info("Skipping chimes, not welcoming %s", user)
            return
        self._message_svc("ZmwSpeakerAnnounce", "tts", {"msg": f"Welcome back, {user}", "lang": "en"})

    def _skip_remaining_secs(self):
        return max(self._skip_until - self._now(), 0)

    def get_state(self):
        remaining = self._skip_remaining_secs()
        return {'skipping_chimes': remaining > 0,
                'skipping_chimes_timeout_secs': remaining or None}

    def skip(self, secs=None, source='web UI'):
        """Skip chimes for secs (None: chime_skip_secs; clamped into range); source is who asked, for logs. Returns the
        chimes state, or None if secs isn't a number (logged). The defaults are the web UI's: its route calls this."""
        try:
            secs = int(secs or self._skip_secs)
        except (ValueError, TypeError):
            log.error("Ignoring request (%s) to skip chimes with invalid timeout '%s'", source, secs)
            return None
        clamped = min(max(secs, _SKIP_MIN_SECS), _SKIP_MAX_SECS)
        if clamped != secs:
            # Still skip: the requester wanted silence, ignoring the request would chime anyway
            log.error("Request (%s) to skip chimes for %d seconds is out of range [%d, %d], skipping for %d seconds",
                      source, secs, _SKIP_MIN_SECS, _SKIP_MAX_SECS, clamped)
        log.info("Skipping chimes for %ds, requested via %s", clamped, source)
        self._skip_until = self._now() + clamped
        self._message_svc("ZmwContactmon", "skip_chimes", {'timeout': clamped})
        return self.get_state()

    def enable(self, source='web UI'):
        """Stop skipping chimes; source is who asked, for logs. Returns the chimes state."""
        log.info("Re-enabling chimes, requested via %s", source)
        self._skip_until = 0
        self._message_svc("ZmwContactmon", "enable_chimes", {})
        return self.get_state()

    def get_alerts(self):
        if self._skip_remaining_secs() <= 0:
            return []
        # The dashboard polls alerts every 30s: a countdown would be stale, the end time isn't
        until = datetime.fromtimestamp(self._skip_until).strftime('%H:%M:%S')
        return [f"Skipping door chimes until {until}"]
