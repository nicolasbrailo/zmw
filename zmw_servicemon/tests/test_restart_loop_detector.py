import uuid
from datetime import datetime, timedelta

from restart_loop_detector import RestartLoopDetector


RESTART_SCHEDULED = '5eb03494b6584870a536b337290809b3'
FAILED = 'd9b373ed55a64feb8242e02dbe79a49c'
T0 = datetime(2026, 12, 31, 6, 33)


def at(minute):
    return T0 + timedelta(minutes=minute)


def restarted(minute):
    # What systemd logs when Restart= restarts a unit
    return {'MESSAGE_ID': uuid.UUID(RESTART_SCHEDULED), '__REALTIME_TIMESTAMP': at(minute)}


def failed(minute, result='exit-code'):
    return {'MESSAGE_ID': uuid.UUID(FAILED), '__REALTIME_TIMESTAMP': at(minute), 'UNIT_RESULT': result}


def detector(restarts=3, window_mins=10):
    loops = []
    # Not monitoring anything, so no journal tail nor check thread: entries and checks are fed by hand
    det = RestartLoopDetector(restarts=restarts, window_mins=window_mins,
                              on_loop=lambda svc, msg: loops.append((svc, msg)))
    return det, loops


def crash_loop(det, service, minutes):
    # Each run fails, then systemd restarts it
    for minute in minutes:
        det._on_entry(service, failed(minute))
        det._on_entry(service, restarted(minute + 0.1))


def check(det, minute):
    det._check(now=at(minute).timestamp())


def test_loop_starts_at_nth_restart_in_window():
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 1])
    assert not loops
    crash_loop(det, 'zigbee2mqtt', [2, 3])
    # Told once, when the 3rd restart came in
    assert loops == [('zigbee2mqtt', "zigbee2mqtt is crash-looping: 3 automatic restarts in 2 min, "
                                       "last run failed with 'exit-code'")]
    assert det.looping() == {'zigbee2mqtt': {'restarts': 4, 'mins': 3, 'last_result': 'exit-code'}}
    assert det.alerts() == ["zigbee2mqtt is crash-looping: 4 automatic restarts in 3 min, "
                            "last run failed with 'exit-code'"]


def test_spread_out_restarts_arent_a_loop():
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 6, 12, 18])
    assert not loops
    assert not det.looping()


def test_units_counted_apart():
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 1])
    crash_loop(det, 'nas/pihole', [2])
    assert not loops


def test_failures_alone_arent_restarts():
    # Restart=no units fail without being restarted
    det, loops = detector()
    for minute in range(5):
        det._on_entry('photos_backup', failed(minute))
    assert not loops


def test_loop_ends_after_a_window_without_restarts():
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 1, 2])
    check(det, 11)
    assert det.looping()
    # A whole window since the last restart
    check(det, 12.2)
    assert not det.looping()
    assert not det.alerts()
    # Ending isn't told
    assert len(loops) == 1


def test_loop_can_start_again():
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 1, 2])
    check(det, 15)
    crash_loop(det, 'zigbee2mqtt', [20, 21, 22])
    assert [svc for svc, _ in loops] == ['zigbee2mqtt', 'zigbee2mqtt']


def test_replayed_entries_are_ignored():
    # The journal tail replays the last window each time it restarts (eg a unit was added)
    det, loops = detector()
    crash_loop(det, 'zigbee2mqtt', [0, 1, 2])
    crash_loop(det, 'zigbee2mqtt', [0, 1, 2])
    assert len(loops) == 1
    assert det.looping()['zigbee2mqtt']['restarts'] == 3
    # And a replay doesn't restart a loop that ended
    check(det, 15)
    crash_loop(det, 'zigbee2mqtt', [0, 1, 2])
    assert len(loops) == 1
    assert not det.looping()


def test_callback_errors_dont_propagate():
    def boom(_svc, _msg):
        raise RuntimeError('boom')
    det = RestartLoopDetector(restarts=1, window_mins=10, on_loop=boom)
    det._on_entry('zigbee2mqtt', restarted(0))
    assert det.looping()
