import pytest

from log_level import LogLevels, effective_priority


def stdout_entry(message, priority=6, unit='svc.service'):
    return {'PRIORITY': priority, '_TRANSPORT': 'stdout', 'MESSAGE': message, '_SYSTEMD_UNIT': unit}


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


def test_recover_log_level_is_opt_in():
    levels = LogLevels(['pihole', 'caddy.service'])
    error_line = stdout_entry('2026-12-16 11:37:21,438 ERROR boom')
    assert levels.priority('caddy', error_line) == 3
    assert levels.priority('pihole', error_line) == 3
    # Not listed: journald's INFO stands
    assert levels.priority('miaunifi', error_line) == 6


def test_real_levels_kept_for_other_services():
    levels = LogLevels([])
    assert levels.priority('zmw_lights', stdout_entry('boom', priority=3)) == 3
    assert levels.priority('zmw_lights', stdout_entry('2026-12-16 11:37:21,438 ERROR x')) == 6


def test_recover_log_level_of_remote_units():
    levels = LogLevels(['nas/pihole'])
    error_line = stdout_entry('2026-12-16 11:37:21,438 ERROR boom')
    assert levels.priority('nas/pihole', error_line) == 3
    # Same unit on another host isn't listed
    assert levels.priority('pihole', error_line) == 6
