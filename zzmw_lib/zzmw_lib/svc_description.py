""" Service self descriptions.

Used to generate the README and as a discovery mechanism for zmw_assistant.
A service describes its MQTT interface in svc_meta.json, next to its main .py file:
    {
      "description": "What the service does",
      "reads_mqtt_topic": ["other_svc_topic"],
      "writes_mqtt_topic": ["other_svc_topic"],
      "commands": {
        "cmd_name": {
          "description": "What it does",
          "params": {
            "required_param": "Description",
            "optional_param?": {"description": "Description", "values": "runtime.<key>"}
          },
          "reply": {"description": "Published on cmd_name_reply", "payload": {...}},
          "assistant_ignore": true
        }
      },
      "announcements": {
        "event_name": {"description": "Unsolicited event", "payload": {...}}
      }
    }

- A command's reply is always published on "<cmd>_reply". A command without "reply" doesn't reply.
- "announcements" are only unsolicited events, never replies.
- "values": "runtime.<key>" means the param takes one of the values in runtime_state[<key>].
- "assistant_ignore" hints a command is uninteresting to ZmwAssistant.
- Keys ending in "_comment" are free text.

Only depends on the stdlib: the README scripts use it too.
"""
import json
import os

SVC_META_FNAME = 'svc_meta.json'
_IMPLICIT_COMMANDS = {'get_mqtt_description'}


def load_svc_meta(svc_dir):
    """ The svc_meta.json in svc_dir, or None if the service doesn't have one """
    path = os.path.join(svc_dir, SVC_META_FNAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as fp:
        return json.load(fp)


def normalize(desc):
    """ Turn any service description into the svc_meta.json format (plus meta and runtime_state, if present).

    Services without an svc_meta.json build their description in code, in a different format: replies are
    announced as "<cmd>_reply" events, params are plain strings, and the assistant hints live in
    llm_skip_commands and llm_grammar_values. This converts that format; a description in svc_meta.json format
    comes back as is.
    """
    out = {k: v for k, v in desc.items() if k not in ('commands', 'announcements', 'llm_skip_commands',
                                                      'llm_grammar_values')}
    skip = set(desc.get('llm_skip_commands', []))
    grammar_values = desc.get('llm_grammar_values', {})
    announcements = dict(desc['announcements'])

    commands = {}
    for name, cmd in desc['commands'].items():
        if name in _IMPLICIT_COMMANDS:
            continue
        cmd = dict(cmd)
        params = {}
        for pname, param in cmd['params'].items():
            if not isinstance(param, dict) or not isinstance(param.get('description'), str):
                param = {'description': param if isinstance(param, str) else json.dumps(param)}
            else:
                param = dict(param)
            legacy_values = grammar_values.get(pname.rstrip('?'), grammar_values.get(pname))
            if 'values' not in param and legacy_values:
                param['values'] = legacy_values
            params[pname] = param
        cmd['params'] = params
        legacy_reply = announcements.pop(f"{name}_reply", None)
        if 'reply' not in cmd and legacy_reply is not None:
            cmd['reply'] = legacy_reply
        if name in skip:
            cmd['assistant_ignore'] = True
        commands[name] = cmd

    for name in _IMPLICIT_COMMANDS:
        announcements.pop(f"{name}_reply", None)

    out['commands'] = commands
    out['announcements'] = announcements
    return out
