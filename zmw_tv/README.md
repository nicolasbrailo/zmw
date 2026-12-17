# ZmwTv

Controls an LG WebOS TV. Service assumes a single TV needs to be controlled.

## Setup

- Power on uses Wake-on-LAN: enable "Mobile TV On" / "Turn on via Wi-Fi" in the TV's General settings.
- Everything else needs the service paired with the TV: click "Enroll" in the UI with the TV on, and accept the prompt.

## Configuration

| Key | Description |
|-----|-------------|
| `tv_mac` | MAC address of the TV |

## WWW

- `PUT /power_on`, `PUT /power_off`, `PUT /select_input/<input>`
- `GET /state` - Pairing state
- `PUT /enroll` - Pair with the TV

## MQTT

**Topic:** `zmw_tv`

### Commands

#### `power_on`

Power on the TV

_No parameters._

#### `power_off`

Power off the TV

_No parameters._

#### `select_input`

Switch the TV input. If the TV is off, powers it on first

| Param | Description |
|-------|-------------|
| `input` | Input to switch to (one of: hdmi-1, hdmi-2, hdmi-3, hdmi-4) |
