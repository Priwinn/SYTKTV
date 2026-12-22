"""Shared protocol helpers for the remote preprocess cache service."""

from __future__ import annotations

import hashlib
import os
import time

PROTOCOL_VERSION = 1
API_PREFIX = "/v1/preprocess"
REQUIRED_FILES = ("video.mp4", "vocals.wav", "instrumental.wav")
_STREAM_CHUNK = 1024 * 1024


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


def local_entry_ready(manager, vid):
    """True when the manager has a complete local cache entry for vid."""
    if not vid:
        return False
    try:
        checker = getattr(manager, "_is_local_ready", None)
        if callable(checker):
            return bool(checker(vid))
        paths = manager.entry_paths(vid)
        return all(
            os.path.exists(paths[k]) and os.path.getsize(paths[k]) > 0
            for k in ("video", "vocals", "instrumental")
        )
    except Exception:
        return False


def entry_files(entry_dir):
    """Regular cache files in an entry directory (dot files excluded)."""
    out = []
    try:
        names = sorted(os.listdir(entry_dir))
    except Exception:
        return out
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(entry_dir, name)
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


def entry_manifest(manager, vid, include_hashes=False, hash_cache=None):
    """Manifest for one ready local cache entry, or None if not ready."""
    if not local_entry_ready(manager, vid):
        return None
    entry_dir = manager._entry_dir(vid)
    files = entry_files(entry_dir)
    if include_hashes:
        for item in files:
            path = os.path.join(entry_dir, item["name"])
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
    try:
        meta = manager._read_meta(vid)
    except Exception:
        meta = {}
    return {"id": str(vid), "files": files, "meta": meta}


def local_ready_ids(manager):
    """Entry ids that exist completely in the local filesystem cache."""
    out = []
    try:
        names = os.listdir(manager.root)
    except Exception:
        return out
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(manager.root, name)
        try:
            if os.path.isdir(path) and not os.path.islink(path) and local_entry_ready(manager, name):
                out.append(name)
        except Exception:
            continue
    return sorted(out)


def manifest_summary(manager, vid):
    if not local_entry_ready(manager, vid):
        return None
    entry_dir = manager._entry_dir(vid)
    try:
        meta = manager._read_meta(vid)
    except Exception:
        meta = {}
    return {
        "id": str(vid),
        "files": entry_files(entry_dir),
        "meta": meta,
        "generated_at": time.time(),
    }
