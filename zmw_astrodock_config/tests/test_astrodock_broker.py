from astrodock_broker import device_summary, is_astrodock_config, parse_json_object


def test_parse_json_object():
    assert parse_json_object(b'{"a": 1}') == {'a': 1}
    assert parse_json_object(b'') is None
    assert parse_json_object(b'[1]') is None
    assert parse_json_object(b'\xff') is None


def test_only_our_configs_are_cleared():
    assert is_astrodock_config(b'{"rev": "abc", "night": {}}')
    assert not is_astrodock_config(b'{"brightness": 3}')
    assert not is_astrodock_config(b'')


def test_device_summary():
    record = {
        'availability': {'state': 'online', 'hostname': 'Portaloft Portal', 'app': 'astrodock'},
        'state': {'app': {'version': '17', 'version_code': 17}, 'config': {'managed': True, 'rev': 'r1'}},
    }
    assert device_summary('portaloft-portal', record) == {
        'id': 'portaloft-portal',
        'hostname': 'Portaloft Portal',
        'online': True,
        'version': '17',
        'version_code': 17,
        'report': {'managed': True, 'rev': 'r1'},
    }


def test_device_summary_of_a_device_never_seen():
    summary = device_summary('kitchen-portal', {})
    assert summary['online'] is None
    assert summary['hostname'] == 'kitchen-portal'
    assert summary['report'] is None
