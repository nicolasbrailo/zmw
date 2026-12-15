# ZmwAstrodockConfig

Sets up the Portals running AstroDock (`~/src/AstroDock`) from one file. Each device listed in `config.json` is sent
its settings over the homeboard MQTT broker (the one zmw_homeboard talks to), and the UI shows how each device stands.
What a device does with them, and the rules that let a server and a device of different ages work together, are in
AstroDock's `MANAGED.md`.

The settings are only edited in `config.json`: the service restarts by itself when it changes, and sends every device
its settings again. A device only takes them while its MQTT tab's "Config managed by the MQTT broker" is on
(`tools/push-config.sh --config-managed true`).

## Configuration

| Key | Description |
|-----|-------------|
| `homeboard.mqtt_ip`, `homeboard.mqtt_port` | The broker the Portals use |
| `base` | The settings every managed device gets, by section (`slideshow`, `albums`, `weather`, `night`, `announcements`, `calls`, `wakeword`). A section left out is left to each device |
| `devices` | The managed devices, by topic prefix without the slash (`portaloficina`), each with where it differs from `base` |

A device's own entry is merged into `base` section by section: `{"night": {"enabled": false}}` changes that one key,
and `{"night": null}` leaves the whole section to the device. A key or section in a device's entry that `base` doesn't
have is reported as a warning on the UI and in the log, being most likely a typo.

`base` was first written from a Portal's own settings, read over adb (`run-as` on its preference files).

## How it works

- Each device's settings are published retained to `<prefix>/config`, at QoS 1, with a `rev` that is a hash of them,
  on every connect to the broker. The device keeps the payload's hash, so the same settings sent again change nothing.
- A device reports what it made of them in its `<prefix>/state` record's `config`: the `rev` it applied, and any
  `missing`, `unknown` or `invalid` keys, or an `error`.
- A device that is taken out of `config.json` has its retained `<prefix>/config` cleared, which gives it its settings
  back (it keeps their values). Only a retained config that looks like ours (it has a `rev`) is cleared.
- It reads every AstroDock's `<prefix>/availability` too, so a device that isn't managed is still listed.

## WWW

- `/` - The devices: whether each is up to date with its settings, what it reported about them, and where its settings
  differ from `base`. Read only.
- `/devices` - The same, as JSON: `broker_connected`, `warnings` (mistakes in config.json) and one entry per
  device, with its `status` (unmanaged, unknown, no_report, switched_off, error, in_sync, pending or offline), its
  `report` (its `state.config`) and its `overrides` (where its settings differ from `base`).

## Testing

`make test_fake_device` publishes a made-up AstroDock (`fake-portal`) to the homeboard broker, and
`make test_fake_device_clear` removes it. `make test_listen_device HB=<prefix>` shows what a device is sent and its
state record.

## MQTT

**Topic:** `zmw_astrodock_config`
