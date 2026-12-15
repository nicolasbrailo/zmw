from config_doc import (check_config, device_doc, device_status, merge, overrides_table, parse_config_report,
                        payload, rev, validate_device_id)

BASE = {
    'slideshow': {'server_url': 'http://immich', 'api_key': 'k1', 'slide_seconds': 30},
    'night': {'enabled': True, 'start_hour': 0, 'end_hour': 6},
}


def test_device_ids_are_single_topic_levels():
    assert validate_device_id('portaloft-portal') == 'portaloft-portal'
    for bad in ('', 'a/b', 'a+', '#', None, 3):
        assert validate_device_id(bad) is None


def test_merge_updates_sections_key_by_key():
    merged = merge(BASE, {'night': {'enabled': False}})
    assert merged['night'] == {'enabled': False, 'start_hour': 0, 'end_hour': 6}
    assert merged['slideshow'] == BASE['slideshow']
    # The base is left alone
    assert BASE['night']['enabled'] is True


def test_merge_null_section_leaves_it_to_the_device():
    assert 'night' not in merge(BASE, {'night': None})


def test_merge_adds_sections_base_lacks():
    assert merge(BASE, {'calls': {'enabled': True}})['calls'] == {'enabled': True}


def test_rev_is_stable_and_follows_the_settings():
    assert rev(merge(BASE, {})) == rev(merge(BASE, {}))
    assert rev(merge(BASE, {})) != rev(merge(BASE, {'night': {'enabled': False}}))
    # Key order doesn't change the bytes, which the device hashes
    reordered = {'night': BASE['night'], 'slideshow': BASE['slideshow']}
    assert payload(reordered) == payload(BASE)


def test_device_doc_carries_its_rev():
    doc = device_doc(BASE, {})
    assert doc['rev'] == rev(BASE)
    assert doc['night'] == BASE['night']


def test_check_config_flags_overrides_not_in_base():
    warnings = check_config(BASE, {
        'good': {'night': {'enabled': False}},
        'typo': {'night': {'enabeld': False}},
        'newsection': {'weather': {'enabled': True}},
        'bad/id': {},
        'notdict': [],
        'unmanaged-night': {'night': None},
    })
    assert warnings == [
        "devices.typo.night.enabeld isn't in base",
        "devices.newsection.weather isn't in base",
        "'bad/id' isn't a device id: a topic prefix without '/', '+' or '#'",
        "devices.notdict must be an object",
    ]


def test_check_config_flags_a_bad_base():
    assert check_config([], {}) == ["'base' must be an object"]
    assert check_config({'night': 3}, {}) == ["base.night must be an object"]


def test_overrides_table_lists_only_differences():
    rows = overrides_table(BASE, {'night': {'enabled': False, 'start_hour': 0}, 'slideshow': None})
    assert rows == [
        {'key': 'night.enabled', 'base': True, 'device': False, 'unmanaged': False},
        {'key': 'slideshow', 'base': None, 'device': None, 'unmanaged': True},
    ]


def test_overrides_table_hides_secrets():
    rows = overrides_table(BASE, {'slideshow': {'api_key': 'k2'}})
    assert rows == [{'key': 'slideshow.api_key', 'base': '(set)', 'device': '(set)', 'unmanaged': False}]


def test_parse_config_report():
    assert parse_config_report({'config': {'managed': True}}) == {'managed': True}
    assert parse_config_report({'app': {}}) is None
    assert parse_config_report(None) is None


def test_device_status():
    report = {'managed': True, 'rev': 'r1', 'error': None}
    assert device_status(False, None, True, report)[0] == 'unmanaged'
    assert device_status(True, 'r1', None, None)[0] == 'unknown'
    assert device_status(True, 'r1', True, None)[0] == 'no_report'
    assert device_status(True, 'r1', True, {**report, 'managed': False})[0] == 'switched_off'
    assert device_status(True, 'r1', True, {**report, 'error': 'not a JSON object'})[0] == 'error'
    assert device_status(True, 'r1', True, report)[0] == 'in_sync'
    assert device_status(True, 'r2', True, report)[0] == 'pending'
    assert device_status(True, 'r2', False, report)[0] == 'offline'
