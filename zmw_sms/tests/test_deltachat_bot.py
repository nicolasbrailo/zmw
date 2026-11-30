"""Unit tests for DeltaChatBot, in deltachat_bot.py"""
import base64
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from deltachat_rpc_client.rpc import JsonRpcError

from deltachat_bot import DeltaChatBot, _armor_private_key, parse_cmd


class TestParseCmd:
    def test_not_a_command(self):
        assert parse_cmd('hola') is None
        assert parse_cmd('') is None
        assert parse_cmd(None) is None
        assert parse_cmd('/') is None

    def test_command_with_args(self):
        assert parse_cmd('/shout hola  mundo') == ('shout', ['hola', 'mundo'])

    def test_keeps_underscores(self):
        assert parse_cmd('/bot_shout_voices') == ('bot_shout_voices', [])

    def test_drops_bot_suffix(self):
        assert parse_cmd('/door_snap@bot') == ('door_snap', [])


def _snap(text='/door_snap', from_id=10, view_type='Text', **kw):
    chat = Mock(id=7)
    return SimpleNamespace(text=text, from_id=from_id, view_type=view_type, is_info=False, is_bot=False, chat=chat,
                           **kw)


class TestArmorPrivateKey:
    def test_armors_the_binary_key(self):
        key = bytes(range(256)) * 2
        lines = _armor_private_key(base64.b64encode(key).decode()).splitlines()
        assert lines[:2] == ['-----BEGIN PGP PRIVATE KEY BLOCK-----', '']
        assert lines[-1] == '-----END PGP PRIVATE KEY BLOCK-----'
        assert all(len(line) <= 64 for line in lines[2:-2])
        assert base64.b64decode(''.join(lines[2:-2])) == key

    def test_checksum(self):
        # CRC-24 of no data is its init value, 0xB704CE
        assert _armor_private_key('').splitlines()[-2] == '=twTO'


class TestDeltaChatBot:
    def setup_method(self):
        self.on_command = Mock()
        self.on_voice = Mock()
        # No thread: the tests drive the bot by hand
        with patch.object(DeltaChatBot, '_run_forever'):
            self.bot = DeltaChatBot({'addr': 'bot@relay.example', 'password': 'pw', 'private_key_b64': 'S0VZ',
                                     'bot_name': 'Bot', 'accepted_addrs': ['Mom@relay.example'],
                                     'voice_download_path': '/nonexistent', 'bcast_chat_id': 7,
                                     'reason_map_chat': {}},
                                    self.on_command, self.on_voice)
        self.account = Mock()
        self.bot._account = self.account  # pylint: disable=protected-access

    def _receive(self, snap, addr='mom@relay.example'):
        self.account.get_message_by_id.return_value.get_snapshot.return_value = snap
        self.account.get_contact_by_id.return_value.get_snapshot.return_value = SimpleNamespace(
            address=addr, display_name='Mom')
        self.bot._on_incoming(1)  # pylint: disable=protected-access

    def test_relays_registered_command(self):
        self.bot.register_command('door_snap', 'Snap the door')
        self._receive(_snap('/door_snap now'))
        self.on_command.assert_called_once()
        cmd, msg = self.on_command.call_args.args
        assert cmd == 'door_snap'
        assert msg['cmd_args'] == ['now']
        assert msg['chat'] == {'id': 7}

    def test_ignores_unknown_sender(self):
        self.bot.register_command('door_snap', 'Snap the door')
        snap = _snap()
        self._receive(snap, addr='stranger@relay.example')
        self.on_command.assert_not_called()
        snap.chat.accept.assert_not_called()
        snap.chat.send_text.assert_not_called()

    def test_unknown_command_gets_a_reply(self):
        snap = _snap('/nope')
        self._receive(snap)
        self.on_command.assert_not_called()
        snap.chat.send_text.assert_called_once()

    def test_builtins_cant_be_overridden(self):
        self.bot.register_command('ping', 'Mine')
        snap = _snap('/ping')
        self._receive(snap)
        self.on_command.assert_not_called()
        snap.chat.send_text.assert_called_once_with('PONG')

    def test_stfu_drops_sends(self):
        self._receive(_snap('/stfu 5'))
        assert not self.bot.send(7, 'Door opened')
        self.account.get_chat_by_id.assert_not_called()

    def test_send_photo(self):
        assert self.bot.send(7, 'RING!', '/allowed/snap.jpg')
        self.account.get_chat_by_id.return_value.send_message.assert_called_once_with(
            text='RING!', file='/allowed/snap.jpg')

    def test_send_while_not_running(self):
        self.bot._account = None  # pylint: disable=protected-access
        assert not self.bot.send(7, 'Door opened')

    def test_too_long_voice_message_dropped(self):
        self._receive(_snap(text='', view_type='Voice', duration=61_000, file='/x.m4a', file_mime='audio/mp4'))
        self.on_voice.assert_not_called()


class TestGetAccount:
    def setup_method(self):
        with patch.object(DeltaChatBot, '_run_forever'):
            self.bot = DeltaChatBot({'addr': 'Bot@relay.example', 'password': 'pw', 'private_key_b64': 'S0VZ',
                                     'bot_name': 'Bot', 'accepted_addrs': [], 'voice_download_path': '/nonexistent',
                                     'bcast_chat_id': 12, 'reason_map_chat': {'door_snap': 34}},
                                    Mock(), Mock())
        self.dc = Mock()

    def test_makes_account_from_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self.dc.get_all_accounts.return_value = []
        account = self.dc.add_account.return_value
        account.is_configured.return_value = False
        imported = []
        account.import_self_keys.side_effect = lambda path: imported.append(open(path, encoding='utf-8').read())
        assert self.bot._get_account(self.dc) is account  # pylint: disable=protected-access
        assert imported == [_armor_private_key('S0VZ')]
        account.add_or_update_transport.assert_called_once_with({'addr': 'Bot@relay.example', 'password': 'pw'})
        # The key file doesn't outlive the import
        assert list(tmp_path.iterdir()) == []

    def test_reuses_configured_account(self):
        account = Mock()
        account.is_configured.return_value = True
        account.list_transports.return_value = [{'addr': 'bot@relay.example'}]
        self.dc.get_all_accounts.return_value = [account]
        assert self.bot._get_account(self.dc) is account  # pylint: disable=protected-access
        account.add_or_update_transport.assert_not_called()

    def test_refuses_another_accounts_dir(self):
        account = Mock()
        account.is_configured.return_value = True
        account.list_transports.return_value = [{'addr': 'someone_else@relay.example'}]
        self.dc.get_all_accounts.return_value = [account]
        with pytest.raises(ValueError):
            self.bot._get_account(self.dc)  # pylint: disable=protected-access

    def test_known_chat_ids(self):
        account = Mock()
        self.bot._check_chat_ids(account)  # pylint: disable=protected-access
        assert {c.args[0] for c in account.get_chat_by_id.call_args_list} == {12, 34}

    def test_unknown_chat_id(self):
        account = Mock()
        def get_chat_by_id(chat_id):
            chat = Mock(id=chat_id)
            if chat_id == 34:
                chat.get_basic_snapshot.side_effect = JsonRpcError({'code': -1, 'message': 'Query returned no rows'})
            return chat
        account.get_chat_by_id.side_effect = get_chat_by_id
        account.get_chatlist.return_value = []
        with pytest.raises(ValueError, match=r'\[34\]'):
            self.bot._check_chat_ids(account)  # pylint: disable=protected-access
