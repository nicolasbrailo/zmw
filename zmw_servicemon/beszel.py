"""Machines Beszel (a hardware monitor) knows, read from its hub's PocketBase API."""
import json
import urllib.parse
import urllib.request

# systemd_services.state: 0 active, 1 inactive, 2 failed, 3 activating, 4 deactivating, 5 reloading
_UNIT_FAILED = 2
# containers.health: 0 none (no healthcheck), 1 starting, 2 healthy, 3 unhealthy
_CONTAINER_UNHEALTHY = 3
# Health of a pool (zfs_pools has Btrfs too), and of each of its devices
_POOL_HEALTHY = 'ONLINE'
_TIMEOUT_SECS = 5


def _get_records(hub_url, table, **params):
    # The hub runs with AUTO_LOGIN: requests need no auth
    query = urllib.parse.urlencode({'perPage': 500, **params})
    with urllib.request.urlopen(f"{hub_url}/api/collections/{table}/records?{query}", timeout=_TIMEOUT_SECS) as res:
        return json.load(res)['items']


def _by_system(records):
    by_system = {}
    for record in records:
        by_system.setdefault(record['system'], []).append(record)
    return by_system


def _unhealthy_pool(pool):
    bad_devices = [vdev['name'] for vdev in pool.get('vdevs') or [] if vdev['state'] != _POOL_HEALTHY]
    if pool['health'] == _POOL_HEALTHY and not bad_devices:
        return None
    return {'name': pool['display_name'], 'health': pool['health'], 'bad_devices': bad_devices}


def systems_from_records(systems, failed_units, disks, pools, unhealthy_containers):
    """ One summary per system (stats only if it's up: those of a down system are from its last report) """
    failed_by_system = _by_system(failed_units)
    disks_by_system = _by_system(disks)
    pools_by_system = _by_system(pools)
    containers_by_system = _by_system(unhealthy_containers)

    summaries = []
    for system in sorted(systems, key=lambda s: s['name']):
        summary = {'id': system['id'], 'name': system['name'], 'status': system['status'], 'updated': system['updated']}
        info = system.get('info') or {}
        if system['status'] == 'up':
            summary.update({
                'mem_pct': info.get('mp'),
                'disk_pct': info.get('dp'),
                'extra_fs_pct': info.get('efs', {}),
                'load_avg': info.get('la'),
                'threads': info.get('t'),
                'net_bytes_per_sec': info.get('bb'),
                'temp': info.get('dt'),
                # [total, failed]
                'services': info.get('sv'),
                # [total, security]; security is missing if the agent can't tell
                'updates': info.get('pu'),
                'uptime_secs': info.get('u'),
                'failed_units': sorted(unit['name'] for unit in failed_by_system.get(system['id'], [])),
                # SMART state is PASSED, WARNING, FAILED (anything else is unknown)
                'disks': sorted(({'name': disk['name'], 'model': disk['model'], 'state': disk['state'],
                                  'temp': disk.get('temp')} for disk in disks_by_system.get(system['id'], [])),
                                key=lambda disk: disk['name']),
                'unhealthy_pools': [bad for bad in map(_unhealthy_pool, pools_by_system.get(system['id'], [])) if bad],
                'unhealthy_containers': sorted(c['name'] for c in containers_by_system.get(system['id'], [])),
            })
        summaries.append(summary)
    return summaries


def get_systems(hub_url):
    systems = _get_records(hub_url, 'systems', fields='id,name,status,updated,info')
    failed_units = _get_records(hub_url, 'systemd_services', filter=f'state={_UNIT_FAILED}', fields='system,name')
    disks = _get_records(hub_url, 'smart_devices', fields='system,name,model,state,temp')
    pools = _get_records(hub_url, 'zfs_pools', fields='system,display_name,health,vdevs')
    unhealthy_containers = _get_records(hub_url, 'containers', filter=f'health={_CONTAINER_UNHEALTHY}',
                                        fields='system,name')
    return systems_from_records(systems, failed_units, disks, pools, unhealthy_containers)
