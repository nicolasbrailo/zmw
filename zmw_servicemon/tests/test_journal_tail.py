import uuid

from journal_tail import entry_service_name


THIS_MACHINE = uuid.UUID(int=2)


def test_remote_entries_named_by_host():
    entry = {'_SYSTEMD_UNIT': 'pihole.service', '_MACHINE_ID': uuid.UUID(int=1), '_HOSTNAME': 'nas'}
    assert entry_service_name(entry, THIS_MACHINE) == 'nas/pihole'


def test_local_entries_keep_plain_names():
    entry = {'_SYSTEMD_UNIT': 'zmw_lights.service', '_MACHINE_ID': THIS_MACHINE, '_HOSTNAME': 'bati'}
    assert entry_service_name(entry, THIS_MACHINE) == 'zmw_lights'


def test_entries_without_machine_are_local():
    assert entry_service_name({'_SYSTEMD_UNIT': 'zmw_lights.service'}, THIS_MACHINE) == 'zmw_lights'


def test_systemd_messages_named_after_their_unit():
    entry = {'_SYSTEMD_UNIT': 'init.scope', 'UNIT': 'zigbee2mqtt.service', '_MACHINE_ID': THIS_MACHINE}
    assert entry_service_name(entry, THIS_MACHINE) == 'zigbee2mqtt'
    remote = {'_SYSTEMD_UNIT': 'init.scope', 'UNIT': 'pihole.service', '_MACHINE_ID': uuid.UUID(int=1),
              '_HOSTNAME': 'nas'}
    assert entry_service_name(remote, THIS_MACHINE) == 'nas/pihole'
