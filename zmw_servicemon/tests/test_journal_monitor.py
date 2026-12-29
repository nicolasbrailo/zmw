import uuid

import pytest
from systemd import id128

from journal_monitor import JournalMonitor, effective_priority, last_run_from_entries


def stdout_entry(message, priority=6, unit='svc.service'):
    return {'PRIORITY': priority, '_TRANSPORT': 'stdout', 'MESSAGE': message, '_SYSTEMD_UNIT': unit}


def monitor(recover_log_level):
    alerts = []
    mon = JournalMonitor(max_errors=100, on_error_logged=alerts.append, own_service_name='zmw_servicemon',
                         recover_log_level=recover_log_level)
    return mon, alerts


def test_recover_log_level_is_opt_in():
    mon, alerts = monitor(['pihole', 'caddy.service'])
    mon._handle_log(stdout_entry('2026-12-16 11:37:21,438 ERROR inform failed', unit='miaunifi.service'))
    mon._handle_log(stdout_entry('2026-12-16 11:37:21,438 ERROR boom', unit='caddy.service'))
    mon._handle_log(stdout_entry('2026-12-09 11:58:50.120 GMT [54/T70] WARNING: dotdoh failed',
                                 unit='pihole.service'))
    mon._handle_log(stdout_entry('2026-12-16 11:37:21,438 INFO all good', unit='pihole.service'))
    assert [(e['service'], e['priority']) for e in mon.get_recent_errors()] == [('caddy', 3), ('pihole', 4)]
    # Only errors are alerted on
    assert [e['service'] for e in alerts] == ['caddy']


def test_real_levels_kept_for_other_services():
    mon, alerts = monitor([])
    mon._handle_log(stdout_entry('boom', priority=3, unit='zmw_lights.service'))
    mon._handle_log(stdout_entry('just info', priority=6, unit='zmw_lights.service'))
    assert [(e['service'], e['priority']) for e in mon.get_recent_errors()] == [('zmw_lights', 3)]
    assert len(alerts) == 1


def test_remote_entries_named_by_host():
    mon, alerts = monitor(['nas/pihole'])
    other_machine = {'_MACHINE_ID': uuid.UUID(int=1), '_HOSTNAME': 'nas'}
    mon._handle_log({**stdout_entry('boom', priority=3, unit='pcloud_docs_sync.service'), **other_machine})
    mon._handle_log({**stdout_entry('2026-12-16 11:37:21,438 ERROR boom', unit='pihole.service'), **other_machine})
    assert [e['service'] for e in alerts] == ['nas/pcloud_docs_sync', 'nas/pihole']


def test_local_entries_keep_plain_names():
    mon, alerts = monitor([])
    mon._handle_log({**stdout_entry('boom', priority=3, unit='zmw_lights.service'),
                     '_MACHINE_ID': id128.get_machine(), '_HOSTNAME': 'bati'})
    assert [e['service'] for e in alerts] == ['zmw_lights']


@pytest.mark.parametrize('message,expected', [
    # python logging
    ('2026-12-16 11:37:21,438 ERROR inform failed: timed out', 3),
    ('2026-12-16 11:37:21,438 WARNING something odd', 4),
    ('2026-12-16 11:37:21,438 CRITICAL dying', 2),
    ('ERROR:root:boom', 3),
    # pihole FTL, behind docker compose's container prefix
    ('pihole  | 2026-12-09 11:58:50.120 GMT [54/T70] WARNING: dotdoh: connect to dns.mullvad.net#853 failed', 4),
    # serilog (jellyfin)
    ('[22:04:44.936] [WRN] [52] Emby.Server.Implementations.HttpServer.WebSocketConnection: WS error', 4),
    ('[21:52:11.464] [ERR] [23] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request', 3),
    # winston (zigbee2mqtt)
    ('[2026-11-29 19:23:04] error: \tz2m: Failed to ping', 3),
    # Go log/slog
    ('2026/12/09 12:35:56 WARN disk almost full', 4),
    # node (immich)
    ('immich_server            | Error: ffprobe exited with code 1', 3),
    # JSON (caddy), logfmt, MongoDB
    ('{"level":"warn","ts":1796831383.11,"logger":"tls","msg":"stapling OCSP"}', 4),
    ('{"level":"error","ts":1797117147.89,"msg":"dial tcp 10.0.0.10:4199: connect: connection refused"}', 3),
    ('time="2026-12-10T04:00:42Z" level=warning msg="threads argument is deprecated"', 4),
    ('unifi-db  | {"t":{"$date":"2026-11-29T19:23:00.935+00:00"},"s":"E",  "c":"NETWORK"}', 3),
])
def test_level_from_text(message, expected):
    assert effective_priority(stdout_entry(message)) == expected


@pytest.mark.parametrize('message', [
    '2026-12-16 11:39:08,459 INFO reply noop (flags=0x9)',
    '[2026-11-29 19:23:04] info:         z2m:mqtt: MQTT publish',
    '{"level":"info","msg":"served"}',
    'unifi-db  | {"t":{"$date":"2026-11-29T19:23:00.935+00:00"},"s":"I",  "c":"NETWORK"}',
    # Mentions of errors aren't levels
    'Retrying after error, 3 attempts left',
    'Homeboard displaying: error_screen.jpg',
    # pihole's banner: FTL is its daemon's name
    '      FTL',
])
def test_info_stays_info(message):
    assert effective_priority(stdout_entry(message)) == 6


def test_explicit_priority_is_trusted():
    # A <N> prefix (or native journal logging) set the level: the text doesn't override it
    assert effective_priority(stdout_entry('2026-12-16 11:37:21,438 ERROR x', priority=4)) == 4
    assert effective_priority(stdout_entry('2026-12-16 11:37:21,438 INFO x', priority=3)) == 3


def test_only_stdout_lines_are_inferred():
    entry = {'PRIORITY': 6, '_TRANSPORT': 'journal', 'MESSAGE': 'ERROR: not a stream line'}
    assert effective_priority(entry) == 6


def test_binary_message():
    assert effective_priority({'PRIORITY': 6, '_TRANSPORT': 'stdout', 'MESSAGE': b'\xff ERROR'}) == 6


def run_msg(msg_id, minute, **fields):
    # What systemd logs about a run of a unit
    return {'MESSAGE_ID': uuid.UUID(msg_id), '__REALTIME_TIMESTAMP': minute, **fields}

STARTING = '7d4958e842da4a758f6c1cdc7b36dcc5'
SUCCEEDED = '7ad2d189f7e94e70a38c781354912448'
FINISHED = '39f53479d3a045ac8e11786248231fbf'
FAILED = 'd9b373ed55a64feb8242e02dbe79a49c'
DEPENDENCY_FAILED = 'be02cf6855d2428ba40df7e9d022f03d'


def test_last_run_succeeded():
    # Newest first: an older failed run, then a run that succeeded
    entries = [run_msg(FINISHED, 3), run_msg(SUCCEEDED, 3), run_msg(STARTING, 2),
               run_msg(FAILED, 1, UNIT_RESULT='exit-code'), run_msg(STARTING, 0)]
    assert last_run_from_entries(entries) == {'time': 2, 'result': 'success'}


def test_last_run_failed():
    entries = [run_msg(FAILED, 3, UNIT_RESULT='exit-code'), run_msg(STARTING, 2), run_msg(SUCCEEDED, 1),
               run_msg(STARTING, 0)]
    assert last_run_from_entries(entries) == {'time': 2, 'result': 'exit-code'}


def test_last_run_still_running():
    assert last_run_from_entries([run_msg(STARTING, 2), run_msg(SUCCEEDED, 1)]) == {'time': 2, 'result': 'running'}


def test_last_run_never_started():
    # A dependency failed (eg a mount): the timer fired, but the service didn't run
    entries = [run_msg(DEPENDENCY_FAILED, 3), run_msg(SUCCEEDED, 1), run_msg(STARTING, 0)]
    assert last_run_from_entries(entries) == {'time': 3, 'result': 'dependency'}


def test_last_run_start_not_read():
    assert last_run_from_entries([run_msg(SUCCEEDED, 3)]) == {'time': 3, 'result': 'success'}
    assert last_run_from_entries([]) is None
