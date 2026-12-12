#!/usr/bin/env python3
"""Update each zmw_* service's README.md with an MQTT section generated from its self description.

Reads the service's svc_meta.json, formats it as markdown, and appends/replaces the ## MQTT section in the
service's README.md.

Usage:
    python scripts/update_readme_mqtt.py                  # update all services
    python scripts/update_readme_mqtt.py zmw_telegram     # update one service
"""
import ast
import os
import sys

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MQTT_SECTION_HEADER = "## MQTT"

# svc_description only needs the stdlib, so it's importable without the services' deps
sys.path.insert(0, os.path.join(PROJECT_DIR, "zzmw_lib"))
from zzmw_lib.svc_description import load_svc_meta, SVC_META_FNAME  # pylint: disable=wrong-import-position


def format_payload_table(payload):
    """Format a payload example as a markdown table."""
    if not payload:
        return "_No payload._\n"
    if isinstance(payload, str):
        return f"{payload}\n"
    if isinstance(payload, list):
        # payload is an example list (e.g. get_history_reply), show as-is
        return f"Payload: `{payload}`\n"
    lines = ["| Field | Description |", "|-------|-------------|"]
    for k, v in payload.items():
        lines.append(f"| `{k}` | {v} |")
    return "\n".join(lines) + "\n"


def format_params_table(params):
    """Format command params as a markdown table."""
    if not params:
        return "_No parameters._\n"
    lines = ["| Param | Description |", "|-------|-------------|"]
    for name, param in params.items():
        desc = param["description"]
        values = param.get("values")
        if isinstance(values, list):
            desc += f" (one of: {', '.join(values)})"
        elif values:
            desc += f" (one of: `{values}`)"
        lines.append(f"| `{name}` | {desc} |")
    return "\n".join(lines) + "\n"


def format_mqtt_section(svc_topic, desc):
    """Format an svc_meta.json description as a markdown section."""
    lines = [MQTT_SECTION_HEADER, "", f"**Topic:** `{svc_topic}`", ""]

    commands = desc["commands"]
    if commands:
        lines.append("### Commands")
        lines.append("")
        for cmd, info in commands.items():
            lines.append(f"#### `{cmd}`")
            lines.append("")
            lines.append(info["description"])
            lines.append("")
            lines.append(format_params_table(info["params"]))
            reply = info.get("reply")
            if reply is not None:
                lines.append(f"Reply on `{cmd}_reply`: {reply['description']}")
                lines.append("")
                payload = reply.get("payload", {})
                if payload:
                    lines.append(format_payload_table(payload))

    announcements = desc["announcements"]
    if announcements:
        lines.append("### Announcements")
        lines.append("")
        for topic, info in announcements.items():
            lines.append(f"#### `{topic}`")
            lines.append("")
            lines.append(info["description"])
            lines.append("")
            payload = info.get("payload", {})
            if payload:
                lines.append(format_payload_table(payload))

    return "\n".join(lines).rstrip() + "\n"


def get_svc_topic(py_path):
    """Extract the svc_topic string from super().__init__ call."""
    with open(py_path) as f:
        tree = ast.parse(f.read(), filename=py_path)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        # Look for super().__init__(...) calls
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == '__init__'
                and isinstance(func.value, ast.Call)
                and isinstance(func.value.func, ast.Name)
                and func.value.func.id == 'super'):
            continue
        # The svc_topic is typically the 2nd positional arg or a keyword arg
        for kw in node.keywords:
            if kw.arg == 'svc_topic' and isinstance(kw.value, ast.Constant):
                return kw.value.value
        # Check positional args (cfg, svc_topic, ...)
        if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
            return node.args[1].value

    return None


def update_readme(readme_path, mqtt_section):
    """Append or replace the ## MQTT section in a README.md."""
    with open(readme_path) as f:
        content = f.read()

    # Find existing MQTT section and remove it
    idx = content.find(f"\n{MQTT_SECTION_HEADER}\n")
    if idx != -1:
        content = content[:idx + 1]  # keep the newline before
    else:
        if not content.endswith("\n"):
            content += "\n"
        content += "\n"

    content += mqtt_section

    with open(readme_path, 'w') as f:
        f.write(content)


def process_service(svc_dir):
    """Process a single service directory."""
    svc_name = os.path.basename(svc_dir)
    py_path = os.path.join(svc_dir, f"{svc_name}.py")
    readme_path = os.path.join(svc_dir, "README.md")

    if not os.path.isfile(py_path):
        print(f"  SKIP {svc_name}: no {svc_name}.py")
        return False

    if not os.path.isfile(readme_path):
        print(f"  SKIP {svc_name}: no README.md")
        return False

    desc = load_svc_meta(os.path.join(svc_dir, SVC_META_FNAME))
    if desc is None:
        print(f"  SKIP {svc_name}: no svc_meta.json")
        return False

    topic = get_svc_topic(py_path)
    if topic is None:
        print(f"  SKIP {svc_name}: can't find svc_topic")
        return False

    mqtt_section = format_mqtt_section(topic, desc)
    update_readme(readme_path, mqtt_section)
    print(f"  OK   {svc_name}")
    return True


def main():
    targets = sys.argv[1:]

    if targets:
        dirs = [os.path.join(PROJECT_DIR, t) for t in targets]
    else:
        dirs = sorted(
            os.path.join(PROJECT_DIR, d) for d in os.listdir(PROJECT_DIR)
            if d.startswith("zmw_") and os.path.isdir(os.path.join(PROJECT_DIR, d))
        )

    ok = 0
    for svc_dir in dirs:
        if process_service(svc_dir):
            ok += 1

    print(f"\nUpdated {ok}/{len(dirs)} READMEs")


if __name__ == "__main__":
    main()
