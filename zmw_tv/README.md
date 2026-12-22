# ZmwTv

Controls an LG WebOS TV. Service assumes a single TV needs to be controlled.

## Setup

- Power on uses Wake-on-LAN: enable "Mobile TV On" / "Turn on via Wi-Fi" in the TV's General settings.
- Everything else needs the service paired with the TV: click "Enroll" in the UI with the TV on, and accept the prompt.

## Configuration

| Key | Description |
|-----|-------------|
| `tvs` | List of TVs: `{"alias": ..., "mac": ..., "app_shortcuts": ...}`. The alias is how MQTT commands and the UI refer to the TV |
| `tvs[].app_shortcuts` | Optional: apps to show launch buttons for in the UI, as `[{"package": ..., "name": ...}]`. `make test_list_apps` logs the packages installed in a TV |

## WWW

- `PUT /power_on/<alias>`, `PUT /power_off/<alias>`, `PUT /select_input/<alias>/<input>`, `PUT /launch_app/<alias>/<package>`
- `GET /ls_tvs` - TV aliases
- `GET /state` - Power and pairing state of each TV
- `PUT /enroll/<alias>` - Pair with the TV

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
