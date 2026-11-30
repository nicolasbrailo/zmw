""" Delta Chat bot: runs the Delta Chat core (deltachat-rpc-server, as a child process) and relays the commands and voice
messages accepted senders send it; sends text and photos to chats. The bot's credentials (address, password and key)
come from the config; the core keeps its state (history, contacts, chats) in ACCOUNTS_DIR, in the run dir, and remakes
the account from the config if that's lost. """
import base64
import os
import shutil
import signal
import sys
import tempfile
import threading
import time

from deltachat_rpc_client import DeltaChat, EventType, Rpc, SpecialContactId
from deltachat_rpc_client.rpc import JsonRpcError

from zzmw_lib.logs import build_logger

from voice_msgs import MIME_EXT_MAP, MAX_VOICE_DURATION_SECS, transcode_to_wav, cleanup_old_voice_files

log = build_logger("ZmwSmsDeltaChat")

# Relative: in the run dir. Disposable: if it's lost, the account is remade from the config (losing its history). It
# also holds a copy of the bot's key, so keep it as private as config.json
ACCOUNTS_DIR = "deltachat_accounts"

_RESTART_DELAY_SECS = 60


def rpc_server_path():
    """ The deltachat-rpc-server the venv installs (pinned, with its hash, in Pipfile.lock). Not looked up in PATH: the
    unit runs the venv's python directly, so the venv's bin isn't in it """
    return os.path.join(os.path.dirname(sys.executable), 'deltachat-rpc-server')


def _armor_private_key(key_b64):
    """ The key as an armored OpenPGP block, which is what the core imports. The config has it as base64 of the binary
    key, which is how the core stores it (and how print_dchat_creds prints it) """
    data = base64.b64decode(key_b64)
    # CRC-24, for the armor's checksum line (RFC 4880, 6.1)
    crc = 0xB704CE
    for byte in data:
        crc ^= byte << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1864CFB
    body = base64.b64encode(data).decode()
    checksum = base64.b64encode((crc & 0xFFFFFF).to_bytes(3, 'big')).decode()
    return '\n'.join(['-----BEGIN PGP PRIVATE KEY BLOCK-----', '',
                      *[body[i:i + 64] for i in range(0, len(body), 64)],
                      f'={checksum}', '-----END PGP PRIVATE KEY BLOCK-----', ''])


def parse_cmd(text):
    """ (cmd, [args]) for a '/cmd args' message, or None if it isn't a command. A '@bot' suffix in cmd is dropped.
    Not the client's Bot command parser: that one splits commands at '_' (so /bot_shout would be /bot) """
    if not text or not text.startswith('/'):
        return None
    toks = text.split()
    cmd = toks[0][1:].split('@', 1)[0]
    if not cmd:
        return None
    return cmd, toks[1:]


class DeltaChatBot:
    """ Delta Chat bot, on a background thread that restarts the core if it fails """

    def __init__(self, cfg, on_command, on_voice):
        """
        Args:
            cfg: The 'deltachat' section of the config
            on_command: fn(cmd, msg), when an accepted sender invokes a registered command
            on_voice: fn(voice_data), when an accepted sender sends a voice message
        """
        self._addr = cfg['addr']
        self._password = cfg['password']
        self._private_key = _armor_private_key(cfg['private_key_b64'])
        self._bot_name = cfg['bot_name']
        self._accepted_addrs = {addr.lower() for addr in cfg['accepted_addrs']}
        # Every chat the backend sends to; checked on startup
        self._chat_ids = {cfg['bcast_chat_id'], *cfg['reason_map_chat'].values()}
        self._voice_download_path = cfg['voice_download_path']
        self._on_command = on_command
        self._on_voice = on_voice
        self._builtin_cmds = {
            'ping': ('Replies PONG, or echoes its args', self._ping),
            'stfu': ('Suppress messages for N minutes (default 10)', self._stfu),
            'help': ('List commands', self._help),
        }
        # cmd => descr, for the commands other services register
        self._cmds = {}
        self._cmds_lock = threading.Lock()
        self._stfu_until = 0

        # The client's thread safety isn't documented: every call into it takes this lock, except waiting for events
        # (so sends from the MQTT thread don't race the event thread)
        self._rpc_lock = threading.Lock()
        self._rpc = None
        self._account = None
        self._error = "Delta Chat starting"
        threading.Thread(target=self._run_forever, name="deltachat", daemon=True).start()

    def get_alerts(self):
        if self._error is not None:
            return [self._error]
        proc = getattr(self._rpc, 'process', None)
        if proc is not None and proc.poll() is not None:
            # The event loop may now wait forever: restart the service to recover
            return [f"Delta Chat: deltachat-rpc-server exited ({proc.returncode}), restart zmw_sms"]
        return []

    def register_command(self, cmd, descr):
        if cmd in self._builtin_cmds:
            log.warning("Ignoring registration of Delta Chat command '%s': it's a built-in", cmd)
            return
        with self._cmds_lock:
            self._cmds[cmd] = descr

    def send(self, chat_id, text, path=None):
        """ Send text, or a photo (path) with text as its caption; True if sent """
        if time.time() < self._stfu_until:
            log.info("Message skipped, stfu active: %s (photo: %s)", text, path)
            return False
        with self._rpc_lock:
            if self._account is None:
                log.warning("Delta Chat isn't running, dropping message: %s (photo: %s)", text, path)
                return False
            try:
                chat = self._account.get_chat_by_id(chat_id)
                if path is None:
                    chat.send_text(text)
                else:
                    chat.send_message(text=text, file=path)
            except Exception:  # pylint: disable=broad-except
                log.error("Delta Chat failed to send to chat %s: %s (photo: %s)", chat_id, text, path, exc_info=True)
                return False
        return True

    def _run_forever(self):
        while True:
            try:
                self._run()
            except Exception as ex:  # pylint: disable=broad-except
                log.error("Delta Chat bot failed, restarting in %d seconds", _RESTART_DELAY_SECS, exc_info=True)
                self._error = f"Delta Chat bot failed, restarting: {ex}"
            with self._rpc_lock:
                self._account = None
                self._rpc = None
            time.sleep(_RESTART_DELAY_SECS)

    def _run(self):
        with Rpc(accounts_dir=ACCOUNTS_DIR, rpc_server_path=rpc_server_path()) as rpc:
            with self._rpc_lock:
                account = self._get_account(DeltaChat(rpc))
                try:
                    self._check_chat_ids(account)
                except ValueError as ex:
                    # Not recoverable by restarting the core: crash, so the bad config shows up now and not on a send
                    log.critical("%s. Shutting down the service", ex)
                    os.kill(os.getpid(), signal.SIGTERM)
                    return
                account.start_io()
                log.info("Delta Chat bot running as %s. Invite link: %s",
                         self._addr, account.get_qr_code())
                self._rpc = rpc
                self._account = account
            self._error = None

            while True:
                event = account.wait_for_event()
                if event.kind == EventType.INCOMING_MSG:
                    self._on_incoming(event.msg_id)
                elif event.kind == EventType.ERROR:
                    log.error("Delta Chat core: %s", event.msg)
                elif event.kind == EventType.WARNING:
                    log.warning("Delta Chat core: %s", event.msg)

    def _get_account(self, dc):
        """ The bot's account; made from the config's credentials if the accounts dir doesn't have it (first run, or the
        dir was lost) """
        accounts = dc.get_all_accounts()
        account = accounts[0] if accounts else dc.add_account()
        if account.is_configured():
            # The address is its transport's: config key "addr" is unset for accounts set up with a transport
            addrs = sorted(transport['addr'].lower() for transport in account.list_transports())
            if self._addr.lower() not in addrs:
                raise ValueError(f"{ACCOUNTS_DIR} has the account of {addrs}, but the config's is {self._addr}: move "
                                 f"{ACCOUNTS_DIR} away to switch accounts")
        else:
            log.info("Setting up Delta Chat account %s from the config", self._addr)
            # Key first: configuring the transport without one makes the core generate a new key. The core imports
            # keys from files; this one only exists while it's imported, in a dir only this user can read
            with tempfile.TemporaryDirectory(dir='.') as key_dir:
                key_path = os.path.join(key_dir, 'private-key-default.asc')
                with open(key_path, 'w', encoding='utf-8') as fp:
                    fp.write(self._private_key)
                account.import_self_keys(key_path)
            account.add_or_update_transport({"addr": self._addr, "password": self._password})
        account.set_config("bot", "1")
        account.set_config("displayname", self._bot_name)
        return account

    def _check_chat_ids(self, account):
        """ Raises ValueError if a chat id in the config isn't one of the account's chats. Each account numbers its own
        chats, so ids from the Delta Chat app on another device, or from an accounts dir that was lost, don't work """
        missing = []
        for chat_id in sorted(self._chat_ids):
            try:
                account.get_chat_by_id(chat_id).get_basic_snapshot()
            except JsonRpcError:
                missing.append(chat_id)
        if missing:
            known = ', '.join(f"{chat.id} ({chat.get_basic_snapshot().name})" for chat in account.get_chatlist())
            raise ValueError(f"Delta Chat chat ids {missing} (bcast_chat_id or reason_map_chat) aren't chats of "
                             f"{self._addr}. Its chats: {known or 'none'}")

    def _on_incoming(self, msg_id):
        with self._rpc_lock:
            msg = self._account.get_message_by_id(msg_id)
            snap = msg.get_snapshot()
            if snap.from_id == SpecialContactId.SELF or snap.is_info or snap.is_bot:
                return
            sender = self._account.get_contact_by_id(snap.from_id).get_snapshot()
        addr = (sender.address or '').lower()
        if addr not in self._accepted_addrs:
            # Anyone with the bot's address can message it: only accepted_addrs get through
            log.warning("Delta Chat message from unknown sender '%s' (contact %s) in chat %s, ignoring. To accept "
                        "them, add them to accepted_addrs", addr, snap.from_id, snap.chat.id)
            return

        chat = snap.chat
        with self._rpc_lock:
            # A new sender's first message is a contact request: accept it, or replies don't go out
            chat.accept()
            msg.mark_seen()

        if snap.view_type in ("Voice", "Audio"):
            self._on_voice_msg(snap, chat, sender)
            return

        parsed = parse_cmd(snap.text)
        if parsed is None:
            # With the chat id: a way to find the one for bcast_chat_id
            log.info("Delta Chat message from %s in chat %s isn't a command, ignoring: %s", addr, chat.id, snap.text)
            return
        cmd, args = parsed
        if cmd in self._builtin_cmds:
            self._builtin_cmds[cmd][1](chat, args)
            return
        with self._cmds_lock:
            known = cmd in self._cmds
        if not known:
            self._reply(chat, f"Unknown command /{cmd}, try /help")
            return
        log.info("Received Delta Chat command '%s', relaying over mqtt", cmd)
        self._on_command(cmd, {
            'cmd': cmd,
            'cmd_args': args,
            'from': {'id': snap.from_id, 'addr': addr, 'name': sender.display_name},
            'chat': {'id': chat.id},
        })

    def _on_voice_msg(self, snap, chat, sender):
        # Delta Chat durations are in ms
        duration = (snap.duration or 0) / 1000
        if duration > MAX_VOICE_DURATION_SECS:
            log.warning("Voice message too long (%ds > %ds), skipping", duration, MAX_VOICE_DURATION_SECS)
            return
        if not snap.file:
            log.error("Delta Chat voice message has no file, skipping")
            return

        # The core keeps the file in the accounts dir; consumers read it by path, from the shared scratch dir
        ext = MIME_EXT_MAP.get(snap.file_mime, os.path.splitext(snap.file)[1] or '.bin')
        os.makedirs(self._voice_download_path, exist_ok=True)
        dest_path = os.path.join(self._voice_download_path, f'voice_dc{snap.from_id}_{int(time.time())}{ext}')
        try:
            shutil.copyfile(snap.file, dest_path)
        except OSError:
            log.error("Failed to copy Delta Chat voice file %s", snap.file, exc_info=True)
            return

        wav_path = transcode_to_wav(dest_path)
        cleanup_old_voice_files(self._voice_download_path)
        log.info("Voice message received: %s (wav: %s, from %s)", dest_path, wav_path, sender.address)
        self._on_voice({
            'path': dest_path,
            'wav_path': wav_path,
            'from_id': snap.from_id,
            'from_name': sender.display_name,
            'chat_id': chat.id,
            'duration': duration,
            'original_mime_type': snap.file_mime,
        })

    def _reply(self, chat, text):
        """ Answer a user's command; goes through even while stfu is active """
        with self._rpc_lock:
            try:
                chat.send_text(text)
            except Exception:  # pylint: disable=broad-except
                log.error("Delta Chat failed to reply: %s", text, exc_info=True)

    def _ping(self, chat, args):
        self._reply(chat, f"Echo: {' '.join(args)}" if args else "PONG")

    def _stfu(self, chat, args):
        minutes = 10
        if args:
            try:
                minutes = int(args[0])
            except ValueError:
                self._reply(chat, f"Invalid argument: {args[0]}")
                return
        self._stfu_until = time.time() + minutes * 60
        self._reply(chat, f"Messages suppressed for {minutes} minutes")

    def _help(self, chat, _args):
        with self._cmds_lock:
            cmds = {**{cmd: descr for cmd, (descr, _) in self._builtin_cmds.items()}, **self._cmds}
        self._reply(chat, '\n'.join(f"/{cmd} - {descr}" for cmd, descr in sorted(cmds.items())))
