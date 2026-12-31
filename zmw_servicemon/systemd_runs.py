"""What systemd logs about the runs of a unit: when it last ran, and how that run ended."""
import itertools
import uuid

from systemd import journal

# What systemd (init.scope, with the unit in UNIT=) logs about each run of a unit, by MESSAGE_ID
RUN_STARTING = uuid.UUID('7d4958e842da4a758f6c1cdc7b36dcc5')           # Starting foo.service...
RUN_SUCCEEDED = uuid.UUID('7ad2d189f7e94e70a38c781354912448')          # foo.service: Deactivated successfully.
RUN_FAILED = uuid.UUID('d9b373ed55a64feb8242e02dbe79a49c')             # foo.service: Failed with result 'exit-code'.
RUN_DEPENDENCY_FAILED = uuid.UUID('be02cf6855d2428ba40df7e9d022f03d')  # Dependency failed for foo.service (not run)
# Restart= restarting it (never logged for a manual restart): foo.service: Scheduled restart job, restart counter is at 3.
RESTART_SCHEDULED = uuid.UUID('5eb03494b6584870a536b337290809b3')
# A run logs a handful of these: enough to find the start of the last one
_LAST_RUN_MAX_ENTRIES = 20

def last_run_from_entries(entries):
    """Last run of a unit, from systemd's messages about its runs (newest first), as {'time', 'result'}; result is
    'success', 'running', or why it failed (eg 'exit-code', 'dependency' if it never started). None if no run."""
    outcome = None
    for entry in entries:
        msg_id = entry.get('MESSAGE_ID')
        if msg_id == RUN_STARTING:
            return {'time': entry['__REALTIME_TIMESTAMP'], 'result': outcome['result'] if outcome else 'running'}
        if outcome is not None:
            continue
        if msg_id == RUN_SUCCEEDED:
            outcome = {'time': entry['__REALTIME_TIMESTAMP'], 'result': 'success'}
        elif msg_id == RUN_FAILED:
            outcome = {'time': entry['__REALTIME_TIMESTAMP'], 'result': entry.get('UNIT_RESULT', 'failed')}
        elif msg_id == RUN_DEPENDENCY_FAILED:
            return {'time': entry['__REALTIME_TIMESTAMP'], 'result': 'dependency'}
    # The start of the run is older than what we read: report when it ended
    return outcome

def get_last_runs(units):
    """Last run (see last_run_from_entries) of each (hostname, service_name), hostname None for this host, read from
    the journal. Returns {(hostname, service_name): {'time': ISO time, 'result': ...} or None}"""
    reader = journal.Reader(flags=0)  # flags=0: remote journals (systemd-journal-remote) too
    runs = {}
    try:
        for hostname, service_name in units:
            reader.flush_matches()
            if hostname is None:
                reader.this_machine()
            else:
                reader.add_match(_HOSTNAME=hostname)
            reader.add_match(_SYSTEMD_UNIT='init.scope', UNIT=f'{service_name}.service')
            for msg_id in (RUN_STARTING, RUN_SUCCEEDED, RUN_FAILED, RUN_DEPENDENCY_FAILED):
                reader.add_match(MESSAGE_ID=msg_id.hex)
            reader.seek_tail()
            newest_first = itertools.islice(iter(reader.get_previous, {}), _LAST_RUN_MAX_ENTRIES)
            run = last_run_from_entries(newest_first)
            if run is not None:
                run['time'] = run['time'].astimezone().isoformat()
            runs[(hostname, service_name)] = run
    finally:
        reader.close()
    return runs
