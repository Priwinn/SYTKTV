"""Update key=value entries in a .env file while preserving other content."""

import os
import re

_KEY_RE = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*)=")


def _format_env_value(value):
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    if text == "":
        return ""
    if any(ch.isspace() or ch in '#"\'\\' for ch in text):
        quoted = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{quoted}"'
    return text


def update_env_file(path, updates):
    """Update/add keys in path from updates without touching comments or
    unrelated entries. Values are written without logging their contents."""
    if not path:
        return
    updates = {str(k): v for k, v in (updates or {}).items()}
    if not updates:
        return
    lines = []
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
    except Exception as e:
        # Never rewrite a file we could not read: that would drop every
        # comment and key not present in ``updates``.
        raise RuntimeError(f"cannot read {path}: {e}") from e
    seen = set()
    out = []
    for line in lines:
        match = _KEY_RE.match(line)
        if match and match.group(2) in updates:
            key = match.group(2)
            if key in seen:
                continue
            out.append(f"{match.group(1)}{key}={_format_env_value(updates[key])}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={_format_env_value(value)}")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out).rstrip("\n") + "\n")
    os.replace(tmp, path)
