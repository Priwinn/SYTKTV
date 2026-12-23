"""HTTP server exposing local preprocess/Spotify caches and centralizing eviction."""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .protocol import (
    KINDS,
    PROTOCOL_VERSION,
    api_prefix,
    entry_dir,
    entry_paths,
    local_entry_ready,
    local_ready_ids,
    manifest_summary,
    read_entry_meta,
    safe_entry_name,
    sha256_file,
)

_CHUNK = 1024 * 1024


class _ThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _Handler(BaseHTTPRequestHandler):
    server_version = "SYTKTVRemoteCache/1"

    def log_message(self, fmt, *args):
        return

    @property
    def svc(self):
        return self.server.remote_service

    def _send_json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except Exception:
            pass

    def _error(self, code, message):
        self._send_json(code, {"error": str(message)})

    def _authorized(self):
        token = self.svc.token
        if not token:
            return True
        auth = self.headers.get("Authorization") or ""
        supplied = ""
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if not supplied:
            supplied = (self.headers.get("X-SYTKTV-Token") or "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, token)

    def _parts(self):
        raw = urllib.parse.urlsplit(self.path).path
        return [urllib.parse.unquote(p) for p in raw.strip("/").split("/") if p]

    def _route(self, parts):
        """Return (kind, rest, manager) for a /v1/<kind>/... API path."""
        if len(parts) < 2 or parts[0] != "v1":
            return None, None, None
        kind = parts[1]
        mgr = self.svc.manager_for(kind)
        if mgr is None:
            return kind, None, None
        rest = parts[2:]
        # Entry ids are joined into cache paths: reject separators/"..".
        if len(rest) >= 2 and rest[0] == "entries" and not safe_entry_name(rest[1]):
            return kind, None, None
        return kind, rest, mgr

    def do_GET(self):
        try:
            if not self._authorized():
                return self._error(401, "unauthorized")
            parts = self._parts()
            if parts == ["v1", "health"]:
                return self._send_json(200, {
                    "ok": True,
                    "protocol": PROTOCOL_VERSION,
                    "kinds": sorted(self.svc.managers.keys()),
                })
            kind, rest, mgr = self._route(parts)
            if mgr is None or rest is None:
                return self._error(404, "not found")
            if rest == ["entries"]:
                with self.svc.op_lock:
                    entries = {}
                    for vid in local_ready_ids(mgr, kind):
                        summary = manifest_summary(mgr, vid, kind)
                        if summary is not None:
                            entries[vid] = summary
                return self._send_json(200, {"entries": entries})
            if rest == ["status"]:
                try:
                    prog = mgr.progress_snapshot()
                except Exception:
                    prog = None
                enabled = True
                if hasattr(mgr, "get_enabled"):
                    enabled = bool(mgr.get_enabled())
                elif hasattr(mgr, "get_preprocess_enabled"):
                    enabled = bool(mgr.get_preprocess_enabled())
                return self._send_json(200, {
                    "ok": True,
                    "kind": kind,
                    "enabled": enabled,
                    "progress": prog,
                })
            if len(rest) == 2 and rest[0] == "entries":
                vid = rest[1]
                with self.svc.op_lock:
                    if not local_entry_ready(mgr, vid, kind):
                        return self._error(404, "entry not found")
                    manifest = self.svc.entry_manifest(kind, vid)
                return self._send_json(200, manifest)
            if len(rest) == 4 and rest[0] == "entries" and rest[2] == "files":
                return self._serve_file(kind, mgr, rest[1], rest[3])
            return self._error(404, "not found")
        except Exception as exc:
            return self._error(500, f"server error: {exc}")

    def _serve_file(self, kind, mgr, vid, filename):
        name = safe_entry_name(filename)
        if not name:
            return self._error(400, "invalid filename")
        if not local_entry_ready(mgr, vid, kind):
            return self._error(404, "entry not found")
        base = os.path.realpath(entry_dir(mgr, vid, kind))
        path = os.path.realpath(os.path.join(base, name))
        if os.path.dirname(path) != base or not os.path.isfile(path):
            return self._error(404, "file not found")
        try:
            size = os.path.getsize(path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("X-Content-SHA256", self.svc.file_sha256(path))
            self.end_headers()
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            pass

    def do_POST(self):
        try:
            if not self._authorized():
                return self._error(401, "unauthorized")
            parts = self._parts()
            kind, rest, mgr = self._route(parts)
            if mgr is None or rest is None:
                return self._error(404, "not found")
            if len(rest) == 3 and rest[0] == "entries" and rest[2] == "played":
                return self._mark_played(kind, mgr, rest[1])
            return self._error(404, "not found")
        except Exception as exc:
            return self._error(500, f"server error: {exc}")

    def _mark_played(self, kind, mgr, vid):
        length = int(self.headers.get("Content-Length") or 0)
        body = {}
        if length > 0:
            raw = self.rfile.read(min(length, 1024 * 1024))
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
        played_at = body.get("played_at") if isinstance(body, dict) else None
        try:
            played_at = float(played_at) if played_at is not None else time.time()
        except Exception:
            played_at = time.time()
        with self.svc.op_lock:
            if not local_entry_ready(mgr, vid, kind):
                return self._error(404, "entry not found")
            meta = read_entry_meta(mgr, vid, kind) or {}
            meta["last_played_at"] = played_at
            meta_path = entry_paths(mgr, vid, kind).get("meta")
            if not meta_path:
                return self._error(500, "entry has no meta path")
            tmp = os.path.join(
                os.path.dirname(meta_path),
                f".meta.{os.getpid()}.{threading.get_ident()}.tmp",
            )
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(meta, fh, ensure_ascii=False, indent=2)
                os.replace(tmp, meta_path)
            except Exception as exc:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
                return self._error(500, f"could not update meta: {exc}")
            before = set(local_ready_ids(mgr, kind))
            try:
                mgr.enforce_limit()
            except Exception as exc:
                return self._error(500, f"eviction failed: {exc}")
            after = set(local_ready_ids(mgr, kind))
            evicted = sorted(before - after)
        if evicted:
            self.svc.log(
                f"[remote-cache] {kind} played {vid}; evicted {', '.join(evicted)}"
            )
        return self._send_json(200, {
            "ok": True,
            "kind": kind,
            "id": vid,
            "played_at": played_at,
            "evicted": evicted,
            "remaining": sorted(after),
        })


class RemoteCacheServer:
    """Background HTTP service around local preprocess (+ optional Spotify) caches."""

    def __init__(self, manager=None, spotify_manager=None, host="0.0.0.0", port=8790,
                 token="", log=print):
        self.manager = manager
        self.managers = {}
        if manager is not None:
            self.managers["preprocess"] = manager
        if spotify_manager is not None:
            self.managers["spotify"] = spotify_manager
        if not self.managers:
            raise ValueError("at least one cache manager is required")
        self.host = str(host or "0.0.0.0")
        self.port = int(8790 if port is None else port)
        self.token = str(token or "").strip()
        self.op_lock = threading.RLock()
        self._hash_cache = {}
        self._httpd = None
        self._thread = None
        self.log = log or (lambda *_a, **_k: None)

    def manager_for(self, kind):
        return self.managers.get(str(kind or "").strip().lower())

    def file_sha256(self, path):
        try:
            st = os.stat(path)
            key = (os.path.abspath(path), int(st.st_size), float(st.st_mtime))
        except Exception:
            return ""
        digest = self._hash_cache.get(key)
        if digest is None:
            try:
                digest = sha256_file(path)
            except Exception:
                return ""
            self._hash_cache[key] = digest
        return digest

    def entry_manifest(self, kind, vid):
        mgr = self.manager_for(kind)
        if mgr is None or not local_entry_ready(mgr, vid, kind):
            return None
        d = entry_dir(mgr, vid, kind)
        files = []
        try:
            names = sorted(os.listdir(d))
        except Exception:
            names = []
        for name in names:
            if name.startswith("."):
                continue
            path = os.path.join(d, name)
            try:
                if not os.path.isfile(path):
                    continue
                st = os.stat(path)
                item = {
                    "name": name,
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                }
                digest = self.file_sha256(path)
                if digest:
                    item["sha256"] = digest
                files.append(item)
            except Exception:
                continue
        return {
            "id": str(vid),
            "files": files,
            "meta": read_entry_meta(mgr, vid, kind),
        }

    def start(self):
        if self._httpd is not None:
            return self
        httpd = _ThreadingHTTPServer((self.host, self.port), _Handler)
        httpd.remote_service = self
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
            name="remote-cache-server",
        )
        self._thread.start()
        return self

    def stop(self):
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
