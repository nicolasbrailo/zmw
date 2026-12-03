# ZmwContactMon

Contact sensor monitoring with timeout and curfew alerts. Monitors Zigbee contact sensors (doors, windows) and triggers configured actions when sensors change state, time out, or violate curfew.

## Configuration

| Key | Description |
|-----|-------------|
| `actions` | Dict of sensor_name -> event -> action mappings (see Actions below) |
| `curfew_hour` | (optional) Time in `HH:MM` format for daily curfew check |
| `chime_skip_default_secs` | Default duration (seconds) for skip-chimes requests |
| `chime_skip_max_secs` | Maximum skip-chimes duration (seconds). Longer requests (and ones under 5s) are clamped into range, logging an error |

### Actions

Each sensor in `actions` maps event types to action handlers:

**Events:** `open`, `close`, `timeout`, `curfew`
**Metadata:** `normal_state` (bool, required), `timeout_secs` (int, required if `timeout` event is defined)

**Action types:**

| Action | Description | Required params |
|--------|-------------|-----------------|
| `sms` | Send a short message (Telegram, WhatsApp...) via ZmwSms, with `msg_source` `zmw_contactmon` and `msg_reason` from the config (default `contact_<event>`, eg `contact_open`) | `msg`, `msg_reason?` |
| `tts_announce` | Broadcast a TTS message via ZmwSpeakerAnnounce | `msg`, `lang` |
| `sound_asset_announce` | Play a sound file via ZmwSpeakerAnnounce | `public_www` |

## WWW

- `/` - React monitoring UI (served from `www/` directory)
- `/get_runtime_state` - JSON: current sensor states, contact history, chime skip status
- `/skip_chimes` - Skip chime notifications for the default duration
- `/skip_chimes_with_timeout/<secs>` - Skip chime notifications for specified seconds
- `/enable_chimes` - Re-enable chime notifications immediately
- `/test_curfew` - Manually trigger a curfew check (debug)

## Curfew

When `curfew_hour` is configured, a daily check runs at that time. Any sensor in a non-normal state triggers its `curfew` action (if defined).

## Dependencies

- `ZmwSpeakerAnnounce` - for TTS and sound asset announcements
- `ZmwSms` - for SMS notifications (it picks Telegram, WhatsApp... from `msg_reason`)

## MQTT

**Topic:** `zmw_contactmon`

### Commands

#### `skip_chimes`

Temporarily disable/silence/mute this service's contact sensor chimes. Some doors' chimes may be played by another service (eg ZmwDoorman's front door): use that service's skip_chimes, which also relays to this one

| Param | Description |
|-------|-------------|
| `timeout?` | Seconds to skip chimes (clamped to 5..chime_skip_max_secs) |

Reply on `skip_chimes_reply`: Chimes are now skipped. Service state, same as get_runtime_state_reply

(see get_runtime_state_reply)

#### `enable_chimes`

Re-enable chimes immediately

_No parameters._

Reply on `enable_chimes_reply`: Chimes are now enabled. Service state, same as get_runtime_state_reply

(see get_runtime_state_reply)

#### `get_runtime_state`

Get open/closed state of monitored contact sensors

_No parameters._

Reply on `get_runtime_state_reply`: Service state

| Field | Description |
|-------|-------------|
| `sensors` | Dict of sensor_name -> {in_normal_state, contact, ...} |
| `history` | Recent contact state changes |
| `skipping_chimes` | true if chimes currently suppressed |
| `skipping_chimes_timeout_secs?` | Seconds until chimes re-enable |

### Announcements

#### `<sensor_name>/contact`

Published when a contact sensor changes state

| Field | Description |
|-------|-------------|
| `sensor` | Name |
| `contact` | Contact state |
| `prev_contact` | Previous contact state |
| `entering_non_normal` | True if entering non-default state (eg true if a door is open) |
