""" SMS backends. SmsBackend rate limits what's sent and checks photo paths against allowed_paths; each backend only
implements how its API sends text and photos. """
import os
import time
from collections import deque

from zzmw_lib.logs import build_logger

from deltachat_bot import DeltaChatBot
from telegram_bot import TelBot
from whatsapp import WhatsApp

log = build_logger("ZmwSmsBackends")


class SmsBackend:
    """ Base for SMS backends. Subclasses set name, and implement _send_text, _send_photo and register_command; they
    may extend get_alerts. """
    name = None

    _RATE_LIMIT_MAX_MSGS = 3
    _RATE_LIMIT_WINDOW_SECS = 60

    def __init__(self, photos_allowlist):
        """
        Args:
            photos_allowlist: PathAllowlist for send_photo
        """
        self._photos_allowlist = photos_allowlist
        self._msg_times = deque(maxlen=self._RATE_LIMIT_MAX_MSGS)

    def _is_rate_limiting(self):
        if len(self._msg_times) < self._RATE_LIMIT_MAX_MSGS:
            return False
        return time.time() - self._msg_times[0] < self._RATE_LIMIT_WINDOW_SECS

    def _rate_limit_allows(self):
        """ Allows max 3 SMS per minute. Continued attempts reset the cooldown window. """
        now = time.time()
        oldest = self._msg_times[0] if len(self._msg_times) == self._RATE_LIMIT_MAX_MSGS else None
        # Append message first, so that if spamming never stops we don't enable messaging again
        # Only after a minute of no-messages we'll allow now ones to go through
        self._msg_times.append(now)
        if oldest is not None and now - oldest < self._RATE_LIMIT_WINDOW_SECS:
            # A warning: the limiter doing its job. As an error, zmw_servicemon would send it over SMS as well,
            # adding to the burst that is being dropped
            log.warning("%s rate limit exceeded: %d SMS in the last %d seconds, dropping SMS",
                        self.name, self._RATE_LIMIT_MAX_MSGS, self._RATE_LIMIT_WINDOW_SECS)
            return False
        return True

    def get_alerts(self):
        return [f"{self.name}: currently rate limiting"] if self._is_rate_limiting() else []

    def send_text(self, msg, reason):
        """ True if sent, False if rate limited or the backend couldn't send it """
        if not self._rate_limit_allows():
            return False
        log.info("Sending text over %s: %s", self.name, msg)
        return self._send_text(msg, reason)

    def send_photo(self, path, msg, reason):
        """ True if sent, False if rate limited, the photo isn't allowed or the backend couldn't send it """
        if not self._photos_allowlist.check(path):
            return False
        if not os.path.isfile(path):
            log.error("Received request to send image but path is not a file: '%s'", path)
            return False
        if not self._rate_limit_allows():
            return False
        log.info("Sending photo over %s: %s (%s)", self.name, path, msg)
        return self._send_photo(path, msg, reason)

    def register_command(self, cmd, descr):
        """ Register an SMS command; a backend with no commands can ignore it """
        raise NotImplementedError()

    def _send_text(self, msg, reason):
        """ Send it over the backend's API; True if sent """
        raise NotImplementedError()

    def _send_photo(self, path, msg, reason):
        """ Send it over the backend's API; True if sent """
        raise NotImplementedError()


class TelegramBackend(SmsBackend):
    """ Sends SMS over a Telegram bot, and relays the commands and voice messages users send it """
    name = 'telegram'

    def __init__(self, cfg, sched, photos_allowlist, on_command, on_voice):
        """
        Args:
            cfg: The 'telegram' section of the config
            on_command: fn(cmd, msg), when a user invokes a registered command
            on_voice: fn(voice_data), when a user sends a voice message
        """
        super().__init__(photos_allowlist)
        self._bcast_chat_id = cfg['bcast_chat_id']
        self._reason_map_chat = cfg['reason_map_chat']
        self._on_command = on_command
        self._bot = TelBot(cfg, sched, on_voice_callback=on_voice)

    def get_alerts(self):
        alerts = super().get_alerts()
        if self._bot.is_rate_limited():
            alerts.append("Telegram is rate limiting us, requests paused")
        return alerts

    def _chat_id_for(self, reason):
        """ The chat for this reason, or the broadcast chat """
        return self._reason_map_chat.get(reason, self._bcast_chat_id)

    def _send_text(self, msg, reason):
        self._bot.send_message(self._chat_id_for(reason), msg)
        return True

    def _send_photo(self, path, msg, reason):
        self._bot.send_photo(self._chat_id_for(reason), path, msg)
        return True

    def register_command(self, cmd, descr):
        log.info("Registered new user command '%s' for mqtt-relaying: '%s'", cmd, descr)
        self._bot.add_commands([(cmd, descr, self._relay_cmd)])

    def _relay_cmd(self, _bot, msg):
        """ Relay a registered command. The Telegram client already validates this command is known, so we can just
        relay the command itself. """
        if 'cmd' not in msg:
            log.warning("Received user message but can't find associated cmd. Ignoring. Full message:\n\t%s", msg)
            return
        log.info("Received Telegram command '%s', relaying over mqtt", msg['cmd'])
        # Commands may have a / as a prefix, strip it to ensure we only send a single slash
        cmd = msg['cmd'][1:] if msg['cmd'][0] == '/' else msg['cmd']
        self._on_command(cmd, msg)


class WhatsappBackend(SmsBackend):
    """ Sends photos over the WhatsApp Business Cloud API. Text isn't implemented; there are no commands """
    name = 'whatsapp'

    def __init__(self, cfg, photos_allowlist):
        """
        Args:
            cfg: The 'whatsapp' section of the config
        """
        super().__init__(photos_allowlist)
        self._wa = WhatsApp(cfg, test_mode=False)

    def _send_text(self, msg, _reason):
        log.warning("User requested WhatsApp text, but this isn't implemented: '%s'", msg)
        return False

    def _send_photo(self, path, msg, _reason):
        self._wa.send_photo(path, msg)
        return True

    def register_command(self, cmd, _descr):
        pass



class DeltaChatBackend(SmsBackend):
    """ Sends SMS over a Delta Chat bot, and relays the commands and voice messages accepted senders send it """
    name = 'deltachat'

    def __init__(self, cfg, photos_allowlist, on_command, on_voice):
        """
        Args:
            cfg: The 'deltachat' section of the config
            on_command: fn(cmd, msg), when a user invokes a registered command
            on_voice: fn(voice_data), when a user sends a voice message
        """
        super().__init__(photos_allowlist)
        self._bcast_chat_id = cfg['bcast_chat_id']
        self._reason_map_chat = cfg['reason_map_chat']
        self._bot = DeltaChatBot(cfg, on_command, on_voice)

    def get_alerts(self):
        return super().get_alerts() + self._bot.get_alerts()

    def _chat_id_for(self, reason):
        """ The chat for this reason, or the broadcast chat """
        return self._reason_map_chat.get(reason, self._bcast_chat_id)

    def _send_text(self, msg, reason):
        return self._bot.send(self._chat_id_for(reason), msg)

    def _send_photo(self, path, msg, reason):
        return self._bot.send(self._chat_id_for(reason), msg, path)

    def register_command(self, cmd, descr):
        log.info("Registered new user command '%s' for mqtt-relaying: '%s'", cmd, descr)
        self._bot.register_command(cmd, descr)
