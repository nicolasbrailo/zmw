from beszel import systems_from_records


def system(name, status, **info):
    return {'id': f'id_{name}', 'name': name, 'status': status, 'updated': '2026-12-29 23:23:17.244Z', 'info': info}


def test_up_system_summary():
    systems = [system('nas', 'up', mp=7.29, dp=9.5, efs={'NAS mirror': 11.44}, la=[2.15, 2.3, 2.07], t=8,
                      bb=11958, dt=63, sv=[74, 1], pu=[44, 7], u=383593, cpu=1.94, v='0.21.1')]
    failed = [{'system': 'id_nas', 'name': 'zfoo'}, {'system': 'id_nas', 'name': 'bar'},
              {'system': 'id_other', 'name': 'baz'}]
    assert systems_from_records(systems, failed, [], [], []) == [{
        'id': 'id_nas', 'name': 'nas', 'status': 'up', 'updated': '2026-12-29 23:23:17.244Z',
        'mem_pct': 7.29, 'disk_pct': 9.5, 'extra_fs_pct': {'NAS mirror': 11.44}, 'load_avg': [2.15, 2.3, 2.07],
        'threads': 8, 'net_bytes_per_sec': 11958, 'temp': 63, 'services': [74, 1], 'updates': [44, 7],
        'uptime_secs': 383593, 'failed_units': ['bar', 'zfoo'], 'disks': [], 'unhealthy_pools': [],
        'unhealthy_containers': [],
    }]


def test_down_system_has_no_stale_stats():
    assert systems_from_records([system('laptop', 'down', mp=98.88)], [], [], [], []) == [
        {'id': 'id_laptop', 'name': 'laptop', 'status': 'down', 'updated': '2026-12-29 23:23:17.244Z'}]


def test_optional_info_missing():
    summary, = systems_from_records([system('bati', 'up')], [], [], [], [])
    assert summary['extra_fs_pct'] == {}
    assert summary['updates'] is None
    assert summary['failed_units'] == []


def test_sorted_by_name():
    names = [s['name'] for s in systems_from_records([system('nas', 'up'), system('bati.casa', 'up')], [], [], [], [])]
    assert names == ['bati.casa', 'nas']


def test_disks_sorted_per_system():
    disks = [{'system': 'id_nas', 'name': '/dev/sdb', 'model': 'WD', 'state': 'WARNING', 'temp': 43},
             {'system': 'id_nas', 'name': '/dev/sda', 'model': 'SSD', 'state': 'PASSED', 'temp': 33},
             {'system': 'id_other', 'name': '/dev/sda', 'model': 'X', 'state': 'FAILED', 'temp': 30}]
    summary, = systems_from_records([system('nas', 'up')], [], disks, [], [])
    assert summary['disks'] == [{'name': '/dev/sda', 'model': 'SSD', 'state': 'PASSED', 'temp': 33},
                                {'name': '/dev/sdb', 'model': 'WD', 'state': 'WARNING', 'temp': 43}]


def test_only_unhealthy_pools():
    pools = [{'system': 'id_nas', 'display_name': 'ok', 'health': 'ONLINE',
              'vdevs': [{'name': 'devid 1', 'state': 'ONLINE'}, {'name': 'devid 2', 'state': 'ONLINE'}]},
             # A mirror missing a disk
             {'system': 'id_nas', 'display_name': 'mirror', 'health': 'DEGRADED',
              'vdevs': [{'name': 'devid 1', 'state': 'ONLINE'}, {'name': 'devid 2', 'state': 'MISSING'}]},
             {'system': 'id_nas', 'display_name': 'bad_device', 'health': 'ONLINE',
              'vdevs': [{'name': 'devid 1', 'state': 'FAULTED'}]}]
    summary, = systems_from_records([system('nas', 'up')], [], [], pools, [])
    assert summary['unhealthy_pools'] == [{'name': 'mirror', 'health': 'DEGRADED', 'bad_devices': ['devid 2']},
                                          {'name': 'bad_device', 'health': 'ONLINE', 'bad_devices': ['devid 1']}]


def test_unhealthy_containers():
    containers = [{'system': 'id_bati', 'name': 'pihole'}, {'system': 'id_bati', 'name': 'immich_server'}]
    summary, = systems_from_records([system('bati', 'up')], [], [], [], containers)
    assert summary['unhealthy_containers'] == ['immich_server', 'pihole']
