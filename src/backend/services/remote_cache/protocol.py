"""Shared protocol helpers for the remote preprocess/Spotify cache service."""

from __future__ import annotations

import hashlib
import json
import os
import time

PROTOCOL_VERSION = 1
API_PREFIX = "/v1/preprocess"
KINDS = ("preprocess", "spotify")
REQUIRED_FILES = {
    "preprocess": ("video.mp4", "vocals.wav", "instrumental.wav"),
    "spotify": ("raw.wav", "vocals.wav", "instrumental.wav", "meta.json"),
}
_STREAM_CHUNK = 1024 * 1024


def api_prefix(kind="preprocess"):
    kind = str(kind or "preprocess").strip().lower()
    if kind not in KINDS:
        kind = "preprocess"
    return f"/v1/{kind}"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_STREAM_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def safe_entry_name(name):
    """Return a plain basename or None for unsafe/empty names."""
    name = str(name or "").strip()
    if not name or name in (".", ".."):
        return None
    if os.path.basename(name) != name:
        return None
    if "/" in name or "\\" in name or "\x00" in name:
        return None
    return name


def entry_dir(manager, vid, kind="preprocess"):
    kind = str(kind or "preprocess").strip().lower()
    if kind == "spotify":
        return manager.cache_dir(vid)
    return manager._entry_dir(vid)


def entry_paths(manager, vid, kind="preprocess"):
    kind = str(kind or "preprocess").strip().lower()
    if kind == "spotify":
        return manager.cache_entry_paths(vid)
    return manager.entry_paths(vid)


def entry_root(manager, kind="preprocess"):
    kind = str(kind or "preprocess").strip().lower()
    if kind == "spotify":
        return manager.cache_root
    return manager.root


def read_entry_meta(manager, vid, kind="preprocess"):
    try:
        path = entry_paths(manager, vid, kind).get("meta")
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
    except Exception:
        pass
    try:
        if str(kind or "preprocess").strip().lower() == "spotify":
            return manager._cache_meta(vid)
        return manager._read_meta(vid)
    except Exception:
        return {}


def local_entry_ready(manager, vid, kind="preprocess"):
    """True when the manager has a complete local cache entry for vid."""
    if not vid:
        return False
    kind = str(kind or "preprocess").strip().lower()
    if kind not in REQUIRED_FILES:
        kind = "preprocess"
    try:
        d = entry_dir(manager, vid, kind)
        return all(
            os.path.isfile(os.path.join(d, name))
            and os.path.getsize(os.path.join(d, name)) > 0
            for name in REQUIRED_FILES[kind]
        )
    except Exception:
        return False


def entry_files(entry_dir_path):
    """Regular cache files in an entry directory (dot files excluded)."""
    out = []
    try:
        names = sorted(os.listdir(entry_dir_path))
    except Exception:
        return out
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(entry_dir_path, name)
        try:
            if os.path.isfile(path):
                st = os.stat(path)
                out.append({
                    "name": name,
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                })
        except Exception:
            continue
    return out


def entry_manifest(manager, vid, include_hashes=False, hash_cache=None, kind="preprocess"):
    """Manifest for one ready local cache entry, or None if not ready."""
    kind = str(kind or "preprocess").strip().lower()
    if not local_entry_ready(manager, vid, kind):
        return None
    d = entry_dir(manager, vid, kind)
    files = entry_files(d)
    if include_hashes:
        for item in files:
            path = os.path.join(d, item["name"])
            key = (os.path.abspath(path), item["size"], item["mtime"])
            digest = None
            if hash_cache is not None:
                digest = hash_cache.get(key)
            if digest is None:
                try:
                    digest = sha256_file(path)
                except Exception:
                    digest = None
                if hash_cache is not None and digest:
                    hash_cache[key] = digest
            if digest:
                item["sha256"] = digest
    return {"id": str(vid), "files": files, "meta": read_entry_meta(manager, vid, kind)}


def local_ready_ids(manager, kind="preprocess"):
    """Entry ids that exist completely in the local filesystem cache.

    Raises when the cache directory cannot be listed: an empty result would
    tell clients that every entry was evicted."""
    kind = str(kind or "preprocess").strip().lower()
    out = []
    root = entry_root(manager, kind)
    for name in os.listdir(root):
        if name.startswith(".") or ".old-" in name:
            continue
        path = os.path.join(root, name)
        try:
            if os.path.isdir(path) and not os.path.islink(path) and local_entry_ready(manager, name, kind):
                out.append(name)
        except Exception:
            continue
    return sorted(out)


def manifest_summary(manager, vid, kind="preprocess"):
    kind = str(kind or "preprocess").strip().lower()
    if not local_entry_ready(manager, vid, kind):
        return None
    d = entry_dir(manager, vid, kind)
    return {
        "id": str(vid),
        "files": entry_files(d),
        "meta": read_entry_meta(manager, vid, kind),
        "generated_at": time.time(),
    }
