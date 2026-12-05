""" Service self descriptions.

Used to generate the README and as a discovery mechanism for zmw_assistant.
A service describes its MQTT interface in svc_meta.json, next to its main .py file:
    {
      "description": "What the service does",
      "transcription_keywords": ["word", "short phrase"],
      "reads_mqtt_topic": ["other_svc_topic"],
      "writes_mqtt_topic": ["other_svc_topic"],
      "assistant_context": ["runtime_state.<key>"],
      "commands": {
        "cmd_name": {
          "description": "What it does",
          "params": {
            "required_param": {"description": "Description"},
            "optional_param?": {"description": "Description", "values": "runtime_state.<key>"}
          },
          "reply": {"description": "Published on cmd_name_reply", "payload": {...}},
          "transcription_keywords": ["word", "short phrase"],
          "assistant_ignore": true
        }
      },
      "announcements": {
        "event_name": {"description": "Unsolicited event", "payload": {...}}
      }
    }

- A command's reply is always published on "<cmd>_reply". A command without "reply" doesn't reply.
- "announcements" are only unsolicited events, never replies.
- "values" is a list, or a dotted path into the get_mqtt_description reply that resolves to a list: eg
  "runtime_state.<key>" means the param takes one of the values in runtime_state[<key>].
- "transcription_keywords" help ZmwAssistant match a spoken or typed request without an LLM. At the top level they
  name the service's domain (eg "heating", "boiler"); in a command, its action (eg "on", "warm up"). A command
  without them is matched by the words in its name.
- "assistant_ignore" hints a command is uninteresting to ZmwAssistant.
- "assistant_context" lists runtime state ZmwAssistant should know about (eg the sensors and what they measure).
  Only stable state (names, capabilities), never readings: the assistant only refreshes it on rediscovery.
- Keys ending in "_comment" are free text.

Only depends on the stdlib: the README scripts use it too.
"""
import json
import os

SVC_META_FNAME = 'svc_meta.json'


def load_svc_meta(svc_dir):
    """ The svc_meta.json in svc_dir, or None if the service doesn't have one """
    path = os.path.join(svc_dir, SVC_META_FNAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as fp:
        return json.load(fp)
