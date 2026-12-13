""" Tracks every ZMW service: its metadata, and its self description (svc_meta.json plus runtime state).

A service's description is requested when the service comes up: the first time it's seen, when it comes back after
going down, or when it restarted (its meta has a new started_at). It's also requested again on any announcement of
a service whose description hasn't arrived yet, in case a request or its reply was lost.
"""
import json
import threading
import time

from zzmw_lib.logs import build_logger

log = build_logger("ZmwAssistantSvcTracker")

# Every service replies to get_mqtt_description on <its topic>/get_mqtt_description_reply
_DESCRIPTION_REPLY_WILDCARD = "+/get_mqtt_description_reply"


class ServicesTracker:
    def __init__(self, mqtt_client, on_description):
        """ on_description(service name, description) is called on every description received """
        self._mqtt = mqtt_client
        self._on_description_cb = on_description
        self._lock = threading.Lock()
        # Service name -> {meta, alive, last_seen, description, description_received_at}
        self._svcs = {}
        # subscribe_with_cb only matches topic prefixes, so use paho's callbacks for the '+' wildcard
        mqtt_client.client.message_callback_add(_DESCRIPTION_REPLY_WILDCARD, self._on_description)

    def on_mqtt_connected(self, client):
        """ Subscribing is async: do it on connect, before any service is discovered, or replies may be missed """
        client.subscribe(_DESCRIPTION_REPLY_WILDCARD, qos=1)

    def on_service_up(self, svc_meta):
        """ A service announced itself: on start, or as a reply to a ping """
        name = svc_meta['name']
        meta = {k: v for k, v in svc_meta.items() if k not in ('alive', 'last_seen')}
        with self._lock:
            known = self._svcs.get(name)
            came_up = (known is None or not known['alive']
                       or known['meta'].get('started_at') != meta.get('started_at'))
            if came_up:
                log.info("Service %s came up", name)
                self._svcs[name] = {'meta': meta, 'description': None, 'description_received_at': None}
            svc = self._svcs[name]
            svc['meta'] = meta
            svc['alive'] = True
            svc['last_seen'] = time.time()
            needs_description = svc['description'] is None
        if needs_description:
            self._request_description(meta)

    def on_service_down(self, name):
        """ A service is leaving, or stopped answering pings """
        with self._lock:
            if name in self._svcs:
                log.info("Service %s went down", name)
                self._svcs[name]['alive'] = False

    def _request_description(self, meta):
        if meta.get('mqtt_topic') is None:
            log.debug("Service %s has no MQTT topic, so no description", meta['name'])
            return
        log.info("Requesting description of %s", meta['name'])
        self._mqtt.broadcast(f"{meta['mqtt_topic']}/get_mqtt_description", {})

    def _on_description(self, _client, _userdata, msg):
        try:
            desc = json.loads(msg.payload)
            name = desc['meta']['name']
        except (TypeError, ValueError, KeyError):
            log.warning("Ignoring malformed description on '%s'", msg.topic)
            return
        with self._lock:
            if name not in self._svcs:
                # A description we didn't ask for, from a service we haven't seen announce itself yet
                self._svcs[name] = {'meta': desc['meta'], 'alive': True, 'last_seen': time.time()}
            log.info("Received description of %s", name)
            self._svcs[name]['description'] = desc
            self._svcs[name]['description_received_at'] = time.time()
        self._on_description_cb(name, desc)

    def get_services(self):
        """ Service name -> {meta, alive, last_seen, description, description_received_at} """
        with self._lock:
            return {name: dict(svc) for name, svc in self._svcs.items()}
