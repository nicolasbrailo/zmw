from error_log import ErrorLog
from log_level import LogLevels


def stdout_entry(message, priority=6):
    return {'PRIORITY': priority, '_TRANSPORT': 'stdout', 'MESSAGE': message}


def error_log(log_levels=None):
    alerts = []
    errs = ErrorLog(max_errors=100, on_error_logged=alerts.append, own_service_name='zmw_servicemon',
                    log_levels=log_levels)
    return errs, alerts


def test_keeps_warnings_alerts_errors():
    errs, alerts = error_log()
    errs.handle('zmw_lights', stdout_entry('boom', priority=3))
    errs.handle('zmw_lights', stdout_entry('odd', priority=4))
    errs.handle('zmw_lights', stdout_entry('just info', priority=6))
    assert [(e['service'], e['priority']) for e in errs.get_recent()] == [('zmw_lights', 3), ('zmw_lights', 4)]
    # Only errors are alerted on
    assert [e['service'] for e in alerts] == ['zmw_lights']


def test_priority_decided_by_log_levels():
    errs, alerts = error_log(LogLevels(['pihole']))
    errs.handle('pihole', stdout_entry('2026-12-09 11:58:50.120 GMT [54/T70] ERROR: dotdoh failed'))
    errs.handle('miaunifi', stdout_entry('2026-12-16 11:37:21,438 ERROR inform failed'))
    assert [(e['service'], e['priority']) for e in errs.get_recent()] == [('pihole', 3)]
    assert [e['service'] for e in alerts] == ['pihole']


def test_own_errors_kept_not_alerted():
    errs, alerts = error_log()
    errs.handle('zmw_servicemon', stdout_entry('boom', priority=3))
    assert [e['service'] for e in errs.get_recent()] == ['zmw_servicemon']
    assert not alerts
