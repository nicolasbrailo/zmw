"""MQTT link to the AstroDocks, on the homeboards' broker: sends each one its settings, and keeps what they say.
"""

import json
import logging
import os
import threading

import paho.mqtt.client as mqtt

from config_doc import parse_config_report, payload

log = logging.getLogger(__name__)


def parse_json_object(raw_payload):
    """The payload as a dict, or None when it's empty or isn't a JSON object."""
    if not raw_payload:
        return None
    try:
        data = json.loads(raw_payload.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def is_astrodock_config(raw_payload):
    """Whether a retained <prefix>/config looks like one of ours (it has a rev), so a device dropped from
    config.json gets its cleared, and anything else living under that name is left alone."""
    data = parse_json_object(raw_payload)
    return data is not None and 'rev' in data


class AstrodockBroker:
    """
    Publishes each managed device's settings to `<prefix>/config`, retained, so a device gets them on every
    connect, and reads every AstroDock's `<prefix>/availability` and `<prefix>/state` to tell how it is doing.

    Every document is published again on each connect, in case the broker lost its retained messages; a device
    skips one it has already applied. A retained `<prefix>/config` of ours for a device that isn't managed any
    more is cleared, which gives that device its settings back.

    Callbacks run on the paho-mqtt loop thread; the device records are behind a lock.
    """

    def __init__(self, mqtt_ip, mqtt_port, docs):
        self._broker = (mqtt_ip, int(mqtt_port))
        # Device id -> the document it's sent
        self._docs = docs
        self._lock = threading.Lock()
        # Device id -> {'availability': dict, 'state': dict}, for every AstroDock seen
        self._devices = {}
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"zmw_astrodock_config_{os.getpid()}")
        self._client.on_connect = self._on_connect
        self._client.on_connect_fail = self._on_connect_fail
        self._client.on_message = self._on_message
        self._started = False
        # Log a failed connect as an error once per outage, not on every retry
        self._connect_fail_logged = False

    def start(self):
        if self._started:
            return
        self._started = True
        ip, port = self._broker
        log.info("Connecting to homeboard MQTT broker [%s]:%s...", ip, port)
        self._client.connect_async(ip, port, 30)
        self._client.loop_start()

    def stop(self):
        if not self._started:
            return
        self._client.loop_stop()
        self._client.disconnect()
        self._started = False

    def is_connected(self):
        return self._client.is_connected()

    def devices(self):
        """Every AstroDock seen, as {device id: {'availability': dict, 'state': dict or None}}."""
        with self._lock:
            return {dev_id: dict(rec) for dev_id, rec in self._devices.items()
                    if rec.get('availability') is not None}

    def _on_connect(self, client, _ud, _flags, ret_code, _props):
        if ret_code != 0:
            log.error("Homeboard MQTT connect to %s returned rc=%s", self._broker, ret_code)
            return
        log.info("Connected to homeboard MQTT broker %s", self._broker)
        self._connect_fail_logged = False
        client.subscribe('+/availability', qos=0)
        client.subscribe('+/state', qos=0)
        client.subscribe('+/config', qos=1)
        for dev_id, doc in self._docs.items():
            log.info("Sending '%s' its settings, rev %s", dev_id, doc['rev'])
            client.publish(f'{dev_id}/config', payload(doc), qos=1, retain=True)

    def _on_connect_fail(self, _client, _ud):
        if self._connect_fail_logged:
            return
        self._connect_fail_logged = True
        log.error("Homeboard MQTT broker %s is not reachable", self._broker)

    def _on_message(self, _client, _ud, msg):
        parts = msg.topic.split('/')
        if len(parts) != 2:
            return
        dev_id, leaf = parts
        if leaf == 'availability':
            self._on_availability(dev_id, msg.payload)
        elif leaf == 'state':
            self._on_state(dev_id, msg.payload)
        elif leaf == 'config':
            self._on_config(dev_id, msg.payload)

    def _on_availability(self, dev_id, raw_payload):
        data = parse_json_object(raw_payload)
        with self._lock:
            known = (self._devices.get(dev_id) or {}).get('availability') is not None
            # Only the online record says which app it is, so an offline one counts if the device was known, or is
            # managed: after a restart, a device that's offline has only ever said so
            ours = data is not None and (data.get('app') == 'astrodock' or known or dev_id in self._docs)
            if not ours:
                # Cleared, or not an AstroDock (a homeboard): nothing to say about it
                self._devices.pop(dev_id, None)
                return
            self._devices.setdefault(dev_id, {'state': None})['availability'] = data

    def _on_state(self, dev_id, raw_payload):
        data = parse_json_object(raw_payload)
        with self._lock:
            # Kept for any prefix: the availability record may come second
            self._devices.setdefault(dev_id, {'availability': None})['state'] = data

    def _on_config(self, dev_id, raw_payload):
        if dev_id in self._docs or not is_astrodock_config(raw_payload):
            return
        log.info("'%s' isn't in config.json any more, clearing its settings on the broker", dev_id)
        self._client.publish(f'{dev_id}/config', b'', qos=1, retain=True)


def device_summary(dev_id, record):
    """What the UI shows of a device the broker knows about: its name, whether it's online, its version and its
    report on its settings (see config_doc.parse_config_report)."""
    availability = record.get('availability') or {}
    state = record.get('state') or {}
    app = state.get('app') if isinstance(state.get('app'), dict) else {}
    seen = record.get('availability') is not None
    return {
        'id': dev_id,
        'hostname': availability.get('hostname') or dev_id,
        'online': (availability.get('state') == 'online') if seen else None,
        'version': app.get('version'),
        'version_code': app.get('version_code'),
        'report': parse_config_report(state) if record.get('state') is not None else None,
    }
