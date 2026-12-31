import uuid

from systemd_runs import last_run_from_entries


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
