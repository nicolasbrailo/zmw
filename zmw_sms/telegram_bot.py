"""Telegram bot: long polls Telegram, downloads and transcodes voice messages, and batches command registrations."""
import os
import subprocess
import time
import threading

from zzmw_lib.logs import build_logger

import pytelegrambot
from pytelegrambot import TelegramLongpollBot, TelegramRateLimitError, TelegramHttpError
import requests.exceptions

log = build_logger("ZmwSmsTelegram")

_MIME_EXT_MAP = {
    'audio/ogg': '.ogg',
    'audio/mpeg': '.mp3',
    'audio/mp4': '.m4a',
    'audio/x-wav': '.wav',
    'audio/wav': '.wav',
    'audio/flac': '.flac',
    'audio/aac': '.aac',
}


def _voice_dest_path(download_dir, voice_msg):
    """ Build the local destination path for a voice/audio message """
    from_id = voice_msg['from']['id']
    if voice_msg['type'] == 'voice':
        ext = '.ogg'
    else:
        ext = _MIME_EXT_MAP.get(voice_msg['mime_type'], '.bin')
    ts = int(time.time())
    return os.path.join(download_dir, f'voice_{from_id}_{ts}{ext}')


# pytelegrambot discards incoming messages over 150 chars or 20 words. Raise it so bots (eg an LLM sending
# /bot_shout with a daily report) can send long commands: a ~160 word report is ~1K chars with its JSON, so
# this leaves ~2x headroom. The lib reads these per message, so overriding the module globals is enough
pytelegrambot._MAX_USER_MESSAGE_LEN = 2048  # pylint: disable=protected-access
pytelegrambot._MAX_USER_CMD_TOKS = 500  # pylint: disable=protected-access

_MAX_VOICE_DURATION_SECS = 60
_MAX_WAV_SIZE_BYTES = 5 * 1024 * 1024
_MAX_VOICE_FILES = 30


def _transcode_to_wav(src_path):
    """ Transcode an audio file to WAV (PCM 16-bit, 16kHz mono) for STT compatibility.
    Returns the wav path on success, or None on failure or if the result is too large. """
    wav_path = os.path.splitext(src_path)[0] + '.wav'
    try:
        subprocess.run(
            ['ffmpeg', '-i', src_path, '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', '-y', wav_path],
            check=True, capture_output=True, timeout=30)
    except FileNotFoundError:
        log.warning("ffmpeg not found, can't transcode to wav")
        return None
    except subprocess.TimeoutExpired:
        log.error("ffmpeg transcode timed out for %s", src_path)
        return None
    except subprocess.CalledProcessError as ex:
        log.error("ffmpeg transcode failed for %s: %s", src_path, ex.stderr, exc_info=True)
        return None

    wav_size = os.path.getsize(wav_path)
    if wav_size > _MAX_WAV_SIZE_BYTES:
        log.warning("Transcoded WAV too large (%d bytes), removing %s", wav_size, wav_path)
        os.remove(wav_path)
        return None

    return wav_path


def _cleanup_old_voice_files(download_dir):
    """ Remove oldest files in download_dir, keeping at most _MAX_VOICE_FILES """
    try:
        files = [os.path.join(download_dir, f) for f in os.listdir(download_dir)
                 if os.path.isfile(os.path.join(download_dir, f))]
    except FileNotFoundError:
        return
    if len(files) <= _MAX_VOICE_FILES:
        return
    files.sort(key=os.path.getmtime)
    for f in files[:len(files) - _MAX_VOICE_FILES]:
        try:
            os.remove(f)
            log.debug("Cleaned up old voice file %s", f)
        except OSError:
            log.warning("Failed to remove old voice file %s", f, exc_info=True)

class TelBot(TelegramLongpollBot):
    """Telegram bot wrapper that handles messages and commands."""

    _CMD_BATCH_DELAY_SECS = 5
    _RATE_LIMIT_BACKOFF_SECS = 5 * 60

    def __init__(self, cfg, scheduler, on_voice_callback=None):
        # Set before super().__init__, which schedules the first poll immediately
        self._rate_limited_until = 0
        cmds = [
            ('ping', 'Usage: /ping', self._ping),
        ]
        super().__init__(
            cfg['tok'],
            accepted_chat_ids=cfg['accepted_chat_ids'],
            short_poll_interval_secs=cfg['short_poll_interval_secs'],
            long_poll_interval_secs=cfg['long_poll_interval_secs'],
            cmds=cmds,
            bot_name=cfg['bot_name'],
            bot_descr=cfg['bot_name'],
            terminate_on_unauthorized_access=True,
            try_parse_msg_as_cmd=True,
            scheduler=scheduler)
        self._pending_cmds = []
        self._cmd_timer = None
        self._cmd_lock = threading.Lock()
        self._stfu_until = 0
        self._on_voice_callback = on_voice_callback
        self._voice_download_path = cfg['voice_download_path']
        self.add_commands([('stfu', 'Suppress messages for N minutes (default 10)', self._stfu)])

    def _stfu(self, _bot, msg):
        """Suppress outgoing messages for a specified number of minutes."""
        minutes = 10
        if msg['cmd_args']:
            try:
                minutes = int(msg['cmd_args'][0])
            except ValueError:
                self.send_message(msg['from']['id'], f"Invalid argument: {msg['cmd_args'][0]}")
                return
        self._stfu_until = time.time() + minutes * 60
        self._telegram_call("send stfu ack",
            lambda: super(TelBot, self).send_message(msg['from']['id'], f"Messages suppressed for {minutes} minutes"))

    def _is_stfu_active(self):
        return time.time() < self._stfu_until

    def is_rate_limited(self):
        """True while we're backing off after Telegram rate limited us."""
        return time.time() < self._rate_limited_until

    def _telegram_call(self, what, fn):
        """Run a Telegram request, swallowing transient failures. If Telegram rate limits us, stop
        all requests for _RATE_LIMIT_BACKOFF_SECS. Returns True if the request went through."""
        if self.is_rate_limited():
            log.info("Skipping %s, backing off from Telegram rate limit", what)
            return False
        try:
            fn()
            return True
        except TelegramRateLimitError:
            self._rate_limited_until = time.time() + self._RATE_LIMIT_BACKOFF_SECS
            log.error("Telegram rate limited us on %s, pausing all requests for %d seconds",
                      what, self._RATE_LIMIT_BACKOFF_SECS)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            log.warning("Can't connect to Telegram server: %s", e)
        except TelegramHttpError as e:
            if not e.is_downstream_error():
                raise
            log.warning("Telegram unavailable on %s: %s", what, e)
        return False

    def _poll_updates(self):
        self._telegram_call("poll updates", super()._poll_updates)

    def send_message(self, chat_id, text, disable_notifications=False):
        if self._is_stfu_active():
            log.info("Message skipped, stfu active: %s", text)
            return
        self._telegram_call("send message",
            lambda: super(TelBot, self).send_message(chat_id, text, disable_notifications))

    def send_photo(self, chat_id, fpath, caption=None, disable_notifications=False):
        if self._is_stfu_active():
            log.info("Message skipped, stfu active: %s (caption: %s)", fpath, caption)
            return
        self._telegram_call("send photo",
            lambda: super(TelBot, self).send_photo(chat_id, fpath, caption, disable_notifications))

    def add_commands(self, cmds):
        """Batch commands and register them after a delay.

        Commands are collected and set_commands is called after 5 seconds.
        If new commands arrive during the delay, the timer is reset.
        """
        with self._cmd_lock:
            if self._cmd_timer is not None:
                self._cmd_timer.cancel()
            self._pending_cmds.extend(cmds)
            self._cmd_timer = threading.Timer(self._CMD_BATCH_DELAY_SECS, self._flush_pending_commands)
            self._cmd_timer.start()

    def _flush_pending_commands(self):
        """Called after timeout to register all pending commands."""
        with self._cmd_lock:
            if not self._pending_cmds:
                return
            cmds_to_register = self._pending_cmds
            self._pending_cmds = []
            self._cmd_timer = None
        cmd_names = [cmd[0] for cmd in cmds_to_register]
        log.info("Flushing %d batched commands to Telegram: %s", len(cmds_to_register), cmd_names)
        if not self._telegram_call("add commands", lambda: super(TelBot, self).add_commands(cmds_to_register)):
            # Don't lose the commands, retry once Telegram is reachable again
            with self._cmd_lock:
                self._pending_cmds = cmds_to_register + self._pending_cmds
                if self._cmd_timer is None:
                    retry_in = max(self._CMD_BATCH_DELAY_SECS, self._rate_limited_until - time.time())
                    self._cmd_timer = threading.Timer(retry_in, self._flush_pending_commands)
                    self._cmd_timer.start()

    def _ping(self, _bot, msg):
        log.info('Received user ping, sending pong')
        if len(msg['cmd_args']) == 0:
            self.send_message(msg['from']['id'], "PONG")
        else:
            t = ' '.join(msg['cmd_args'])
            self.send_message(msg['from']['id'], f"Echo: {t}")

    def on_bot_received_voice_message(self, voice_msg):
        log.info("Telegram bot received voice message: type=%s, file_id=%s",
                 voice_msg.get('type'), voice_msg.get('file_id'))

        duration = voice_msg.get('duration')
        if duration is not None and duration > _MAX_VOICE_DURATION_SECS:
            log.warning("Voice message too long (%ds > %ds), skipping",
                        duration, _MAX_VOICE_DURATION_SECS)
            return

        dest_path = _voice_dest_path(self._voice_download_path, voice_msg)

        try:
            self.download_file(voice_msg['file_id'], dest_path)
        except Exception:
            log.error("Failed to download Telegram voice file %s", voice_msg['file_id'], exc_info=True)
            return

        wav_path = _transcode_to_wav(dest_path)
        _cleanup_old_voice_files(self._voice_download_path)

        from_id = voice_msg['from']['id']
        from_name = voice_msg['from'].get('first_name', str(from_id))
        log.info("Voice message downloaded: %s (wav: %s, from %s)", dest_path, wav_path, from_name)

        if self._on_voice_callback:
            self._on_voice_callback({
                'path': dest_path,
                'wav_path': wav_path,
                'from_id': from_id,
                'from_name': from_name,
                'chat_id': voice_msg['chat']['id'],
                'duration': duration,
                'original_mime_type': voice_msg['mime_type'],
            })

    def on_bot_received_non_cmd_message(self, msg):
        """ Called when a message not in the list of commands is received. This is benign, it just means someone
        set a message in Telegram, but it's a known recipient """
        log.warning("Telegram bot received unknown message: %s", msg)
