"""What each AstroDock is sent, and what it made of it.

Pure functions, so they can be tested without a broker. The document's format and the device's rules for it are
in AstroDock's MANAGED.md.
"""
import hashlib
import json

# Keys whose values the UI never shows, only whether they differ
SECRET_KEYS = {'slideshow.api_key'}


def validate_device_id(dev_id):
    """A device id (its topic prefix, without the trailing slash) that can go in a topic, or None."""
    if not isinstance(dev_id, str) or not dev_id:
        return None
    if any(c in dev_id for c in ('/', '#', '+')):
        return None
    return dev_id


def merge(base, overrides):
    """A device's settings: base, with each of its sections updated by the device's own.

    A section set to null in the overrides is left out, which leaves that section to the device. A section that
    isn't an object (in either) is taken as it is, for the device to report as invalid.
    """
    merged = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for section, values in overrides.items():
        if values is None:
            merged.pop(section, None)
        elif isinstance(values, dict) and isinstance(merged.get(section), dict):
            merged[section].update(values)
        else:
            merged[section] = values
    return merged


def payload(doc):
    """The bytes published. Always the same for the same settings, since the device compares hashes to skip what
    it already applied."""
    return json.dumps(doc, sort_keys=True, separators=(',', ':')).encode('utf-8')


def rev(doc):
    """The name of this version of a device's settings, which the device reports back once applied."""
    return hashlib.sha256(payload(doc)).hexdigest()[:12]


def device_doc(base, overrides):
    """The document a device is sent: its merged settings, plus their rev."""
    settings = merge(base, overrides)
    return {**settings, 'rev': rev(settings)}


def check_config(base, devices):
    """Mistakes in this service's config.json, as text; the devices still get whatever can be sent."""
    warnings = []
    if not isinstance(base, dict):
        return ["'base' must be an object"]
    for section, values in base.items():
        if not isinstance(values, dict):
            warnings.append(f"base.{section} must be an object")
    if not isinstance(devices, dict):
        return warnings + ["'devices' must be an object of device id to its overrides"]
    for dev_id, overrides in devices.items():
        if validate_device_id(dev_id) is None:
            warnings.append(f"'{dev_id}' isn't a device id: a topic prefix without '/', '+' or '#'")
            continue
        if not isinstance(overrides, dict):
            warnings.append(f"devices.{dev_id} must be an object")
            continue
        for section, values in overrides.items():
            if values is None:
                continue
            if section not in base:
                warnings.append(f"devices.{dev_id}.{section} isn't in base")
                continue
            if not isinstance(values, dict):
                warnings.append(f"devices.{dev_id}.{section} must be an object or null")
                continue
            for key in values:
                if key not in base[section]:
                    warnings.append(f"devices.{dev_id}.{section}.{key} isn't in base")
    return warnings


def overrides_table(base, overrides):
    """What a device has that differs from base, as rows of {key, base, device}. A section the device leaves to
    itself is one row, with device None and unmanaged True. Secrets show as '(set)' only."""
    rows = []
    for section, values in overrides.items():
        base_values = base.get(section)
        if values is None:
            if section in base:
                rows.append({'key': section, 'base': None, 'device': None, 'unmanaged': True})
            continue
        if not isinstance(values, dict) or not isinstance(base_values, dict):
            rows.append({'key': section, 'base': base_values, 'device': values, 'unmanaged': False})
            continue
        for key, value in values.items():
            if key in base_values and base_values[key] == value:
                continue
            path = f'{section}.{key}'
            shown_base = base_values.get(key)
            if path in SECRET_KEYS:
                shown_base = '(set)' if shown_base else shown_base
                value = '(set)' if value else value
            rows.append({'key': path, 'base': shown_base, 'device': value, 'unmanaged': False})
    return rows


def parse_config_report(state):
    """The device's report on its settings, from its state record (a dict), or None if it has none: it isn't an
    AstroDock that knows about managed settings."""
    if not isinstance(state, dict):
        return None
    report = state.get('config')
    return report if isinstance(report, dict) else None


def device_status(managed, desired_rev, online, report):
    """How a device stands, as (status, text) for the UI.

    status is one of: unmanaged (not in config.json), unknown (nothing heard from it), no_report (its AstroDock
    is too old to say), switched_off (its "Config managed by the MQTT broker" is off), error, in_sync, pending
    (not applied yet) or offline (not applied, and it's offline).
    """
    if not managed:
        return 'unmanaged', "Not in this service's config.json"
    if online is None:
        return 'unknown', "Never seen on the broker"
    if report is None:
        return 'no_report', "Doesn't report its settings: it needs a newer AstroDock"
    if not report.get('managed'):
        return 'switched_off', "\"Config managed by the MQTT broker\" is off on the device"
    if report.get('error'):
        return 'error', f"Couldn't use its settings: {report['error']}"
    if report.get('rev') == desired_rev:
        return 'in_sync', "Up to date"
    if not online:
        return 'offline', "Offline, will get its settings when it's back"
    return 'pending', "Hasn't applied its settings yet"
