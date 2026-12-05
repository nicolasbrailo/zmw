# Fast matcher: experiment brief

## Goal

`zmw_assistant` turns free text (often from speech-to-text, so it can be garbled) into a ZMW MQTT command,
using a small local LLM. That is slow and unreliable. We want a cheap first stage that handles the common
commands with no LLM at all, and falls back to the LLM only when it can't match with confidence.

Example: `kitchen lights off`, `turn the lights off in the kitchen` and `lights of cocina` should all give
`ZmwLights/all_lights_off {"prefix": "Cocina"}`.

## Approach

A keyword and slot matcher with fuzzy and phonetic correction against a closed vocabulary. Not regexes,
and not embeddings (on and off embed almost identically, and embeddings can't extract slots).

1. **Normalize:** lowercase, strip punctuation, number words to digits, drop filler words ("please", "the",
   "can you").
2. **Correct tokens:** the vocabulary is small (command keywords plus entity names), so snap each unknown token
   to its nearest vocabulary word, using string similarity plus a phonetic key (eg "kitten" → "kitchen",
   "lites" → "lights"). Accept a correction only above a threshold and only when it clearly beats the
   runner-up.
3. **Extract entities:** fuzzy-match 1-3 word n-grams against the slot values (light names and groups) and
   their spoken aliases (CamelCase split, eg `TVRoom` → "tv room", plus a configured alias map, eg
   "kitchen" → `Cocina`).
4. **Score commands:** word order doesn't matter. Each command declares the phrases/concepts it needs, and
   on/off are mutually exclusive.
5. **Decide:** match only if every required concept and slot was found, the best command clearly beats the
   second best, few content words are left unexplained, and the input isn't a question ("are the lights
   on" must not turn them on). Otherwise output "no match" (in the real service: fall back to the LLM).
   An unexplained word near the slot must never default to "all lights": "turn off the kiten lights"
   with an unrecognized room is a no-match, not "turn off the whole house".
   STT quirks: treat "of" as "off" only when no other on/off word is present.

## Where the data comes from

Each service describes itself through `get_mqtt_description()`. The plan is to extend that description to
an MCP-like tool shape (`tools: [{name, description, inputSchema, annotations, _meta}]`), with the
matching hints inside each tool's `_meta.llm`. Services own their phrasing, and the assistant stays generic.

## Scope of this experiment: zmw_lights only

Write a standalone script, `zmw_assistant/fastmatchertest.py`:
- At the top, a hardcoded map with the **zmw_lights** description in the proposed format (below).
- Code that expands that description into the set of supported commands and slot values.
- The matcher described above.
- CLI: `python3 fastmatchertest.py turn the lights off` prints the command it would run, eg
  `ZmwLights/all_lights_off {}`, or `NO_MATCH` (ideally with a short reason or score).
- Stdlib only (eg `difflib` plus a simple hand-written phonetic key). It must run on the dev machine,
  which has no project deps.

Proposed zmw_lights description (the `enum` values are the real live ones, taken from MQTT):

```python
LIGHT_PREFIXES = ["Baticuarto", "BaticuartoBelador", "BaticuartoNicoVelador", "Batioficina",
    "BatioficinaColor", "BatioficinaWall", "Cocina", "CocinaCeiling", "CocinaCountertop", "CocinaFloorlamp",
    "CocinaSink", "Emma", "EmmaFloorlamp", "EmmaFloorlampColorBroken", "EmmaTriangleLamp", "EmmaVelador",
    "Entrada", "EntradaCeiling", "EntradaColor", "Olivia", "OliviaFloorlamp", "OliviaSonoslamp",
    "OliviaSonoslampBroken", "OliviaVelador", "TVRoom", "TVRoomFloorlampLeft", "TVRoomFloorlampRight",
    "TVRoomSnoopy", "Wtf", "WtfLamp14_IkeaOpalTemp", "WtfLamp9_E14_IkeaTemp"]
# Groups: Baticuarto, Batioficina, Cocina, Emma, Entrada, Olivia, TVRoom, Wtf. The rest are single lights.

ZMW_LIGHTS = {
    "description": "Zigbee light/switch control. Lights are grouped by name prefix (usually a room).",
    "meta": {"name": "ZmwLights", "mqtt_topic": "zmw_lights"},
    "_meta": {"llm": {"aliases": {"prefix": {"kitchen": "Cocina", "entrance": "Entrada",
                                             "office": "Batioficina", "living room": "TVRoom"}}}},
    "tools": [
        {"name": "get_lights", "description": "State of all lights",
         "inputSchema": {"type": "object", "properties": {}},
         "annotations": {"readOnlyHint": True},
         "_meta": {"reply": "get_lights_reply", "llm": {"skip": True}}},
        {"name": "get_switches", "description": "State of all switches",
         "inputSchema": {"type": "object", "properties": {}},
         "annotations": {"readOnlyHint": True},
         "_meta": {"reply": "get_switches_reply", "llm": {"skip": True}}},
        {"name": "all_lights_on",
         "description": "Turn on, at 80% brightness, all lights whose name starts with prefix. "
                        "No prefix: every light in the house",
         "inputSchema": {"type": "object", "properties": {
             "prefix": {"type": "string", "description": "Room, group or light", "enum": LIGHT_PREFIXES}}},
         "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
         "_meta": {"reply": "all_lights_on_reply", "llm": {
             "phrases": ["lights on", "turn on the lights", "switch on the lights"],
             "examples": [["{prefix} lights on", {"prefix": "{prefix}"}],
                          ["turn the lights on in the {prefix}", {"prefix": "{prefix}"}],
                          ["turn on all the lights", {}]],
             "negatives": ["are the lights on", "turn on the heating"]}}},
        {"name": "all_lights_off",
         "description": "Turn off all lights whose name starts with prefix. No prefix: every light in the house",
         "inputSchema": {"type": "object", "properties": {
             "prefix": {"type": "string", "description": "Room, group or light", "enum": LIGHT_PREFIXES}}},
         "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
         "_meta": {"reply": "all_lights_off_reply", "llm": {
             "phrases": ["lights off", "turn off the lights", "switch off the lights", "kill the lights"],
             "examples": [["{prefix} lights off", {"prefix": "{prefix}"}],
                          ["turn the lights off in the {prefix}", {"prefix": "{prefix}"}],
                          ["turn off all the lights", {}]],
             "negatives": ["are the lights off", "turn off the music"]}}},
    ],
}
```

Notes on the format:
- `_meta.llm.skip` replaces today's `llm_skip_commands`; `enum` replaces `llm_grammar_values`; optional
  params are the ones not listed in `required` (today they're marked with a `?` suffix).
- Examples are templates (`{prefix}`), never real entity names, because those are house specific. The matcher
  expands them against the enum and the aliases. Use them as the script's built-in self-test cases, along
  with `negatives`, which must produce no match.
- The alias map is a guess for the experiment; in the real service it would come from zmw_lights' config.json.

## Out of scope for now

Other services, changing any real service or `services_tracker.py`, the LLM fallback stages, and running
anything on bati.casa. Live descriptions can be fetched if ever needed with
`ssh bati.casa 'mosquitto_sub -h localhost ...'`: the broker only listens on localhost there.
