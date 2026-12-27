"""Parsed reading tables shared with the browser extension."""

import json
import os
import re

_REPO_ROOT = os.path.dirname(
    os.path.dirname(
        os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    )
)
_ROMANIZATION_JS = os.path.join(_REPO_ROOT, "extension", "romanization.js")
_DATA_JS = os.path.join(_REPO_ROOT, "extension", "romanization_data.js")

_cache = {}


def _extract_object(src, const_name):
    """Parse a `const NAME = { ... };` JS object literal of string pairs."""
    m = re.search(r"const\s+" + re.escape(const_name) + r"\s*=\s*\{", src)
    if not m:
        return {}
    depth = 0
    start = m.end() - 1
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                block = src[start:i + 1]
                break
    else:
        return {}
    return dict(re.findall(r'"([^"]*)"\s*:\s*"([^"]*)"', block))


def _load_tables():
    if "tables" in _cache:
        return _cache["tables"]
    tables = {"han": {}, "kanji": {}, "kana": {}, "kana_combo": {},
              "macron": {}, "word_readings": {}, "kanji_overrides": {},
              "zh_phrases": {}}
    try:
        with open(_DATA_JS, encoding="utf-8") as f:
            raw = f.read()
        obj = raw[raw.index("=") + 1:].strip().rstrip(";")
        data = json.loads(obj)
        tables["han"] = data.get("han") or {}
        tables["kanji"] = data.get("kanji") or {}
    except Exception:
        pass
    try:
        with open(_ROMANIZATION_JS, encoding="utf-8") as f:
            src = f.read()
        tables["kana"] = _extract_object(src, "KANA")
        tables["kana_combo"] = _extract_object(src, "KANA_COMBO")
        tables["macron"] = _extract_object(src, "MACRON")
        tables["word_readings"] = _extract_object(src, "WORD_READINGS")
        tables["kanji_overrides"] = _extract_object(src, "KANJI_OVERRIDES")
        tables["zh_phrases"] = {
            phrase: reading
            for reading, phrases in _extract_object(src, "ZH_PHRASES").items()
            for phrase in phrases.split()
        }
    except Exception:
        pass
    tables["max_word_len"] = max(
        (len(k) for k in tables["word_readings"]), default=0
    )
    _cache["tables"] = tables
    return tables
