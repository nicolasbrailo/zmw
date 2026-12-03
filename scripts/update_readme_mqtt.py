#!/usr/bin/env python3
"""Update each zmw_* service's README.md with an MQTT section generated from its self description.

Reads the service's svc_meta.json. Services without one build their description in code: for
those, parses the service's main .py file using ast and extracts the dict literal returned by
get_mqtt_description(). Either way, formats it as markdown, and appends/replaces the ## MQTT section in the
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
from zzmw_lib.svc_description import load_svc_meta, normalize  # pylint: disable=wrong-import-position


def _module_constants(tree):
    """Module-level `NAME = <literal>` assignments, so comprehensions over them can be evaluated."""
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                consts[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return consts


class _ReplaceNonLiterals(ast.NodeTransformer):
    """Replace non-literal expressions (calls, comprehensions, etc.) with their value when it can be
    computed from module-level constants, or with None otherwise, so ast.literal_eval can handle the rest."""

    def __init__(self, consts):
        self._consts = consts

    def _try_eval(self, node):
        try:
            expr = ast.fix_missing_locations(ast.Expression(body=node))
            value = eval(compile(expr, "<mqtt_description>", "eval"), {"__builtins__": {}, **self._consts})
        except Exception:  # pylint: disable=broad-except
            value = None
        return ast.copy_location(ast.Constant(value=value), node)

    visit_Call = _try_eval
    visit_ListComp = _try_eval
    visit_DictComp = _try_eval
    visit_SetComp = _try_eval
    visit_GeneratorExp = _try_eval

    def visit_Dict(self, node):
        """Expand `**spread` entries (key is None) when the spread resolved to a dict; drop them otherwise."""
        self.generic_visit(node)
        keys, values = [], []
        for k, v in zip(node.keys, node.values):
            if k is not None:
                keys.append(k)
                values.append(v)
            elif isinstance(v, ast.Constant) and isinstance(v.value, dict):
                for sk, sv in v.value.items():
                    keys.append(ast.copy_location(ast.Constant(value=sk), v))
                    values.append(ast.copy_location(ast.Constant(value=sv), v))
        node.keys, node.values = keys, values
        return node

    def visit_JoinedStr(self, node):
        """Render f-strings as plain strings, keeping placeholders as `{expr}`."""
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            else:
                parts.append("{" + ast.unparse(v.value) + "}")
        return ast.copy_location(ast.Constant(value="".join(parts)), node)


def extract_mqtt_description(py_path):
    """Parse a .py file and extract the dict literal from get_mqtt_description()."""
    with open(py_path) as f:
        tree = ast.parse(f.read(), filename=py_path)

    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != 'get_mqtt_description':
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Return) and child.value is not None:
                cleaned = _ReplaceNonLiterals(_module_constants(tree)).visit(child.value)
                try:
                    return ast.literal_eval(cleaned)
                except ValueError as e:
                    # Find the non-literal nodes to help diagnose the issue
                    bad_nodes = []
                    for n in ast.walk(cleaned):
                        if isinstance(n, ast.Call):
                            bad_nodes.append(f"line {n.lineno}: call to {ast.unparse(n.func)}()")
                        elif isinstance(n, (ast.Name, ast.Attribute)) and not isinstance(
                                getattr(n, '_parent', None), ast.Call):
                            bad_nodes.append(f"line {n.lineno}: variable ref {ast.unparse(n)}")
                    detail = "; ".join(bad_nodes[:5]) if bad_nodes else "unknown non-literal"
                    raise ValueError(
                        f"{py_path}: can't literal_eval get_mqtt_description() return value: "
                        f"{e} — non-literal expressions found: {detail}"
                    ) from e

    return None


def load_mqtt_description(svc_dir):
    """The service's description in svc_meta.json format, or None if it has none."""
    desc = load_svc_meta(svc_dir)
    if desc is None:
        py_path = os.path.join(svc_dir, f"{os.path.basename(svc_dir)}.py")
        desc = extract_mqtt_description(py_path)
        if desc is None:
            return None
        # Values the service computes at runtime can't be read from its source, and come back as None
        desc = {k: v for k, v in desc.items() if v is not None}
    return normalize(desc)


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
    """Format (normalized) command params as a markdown table."""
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
    """Format a (normalized) description as a markdown section."""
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

    desc = load_mqtt_description(svc_dir)
    if desc is None:
        print(f"  SKIP {svc_name}: no svc_meta.json or get_mqtt_description()")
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
