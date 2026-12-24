"""HTTP client for the remote preprocess cache service."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .protocol import api_prefix


class RemoteCacheError(RuntimeError):
    """Raised when the remote cache service is unreachable or returns an error."""


class RemoteCacheClient:
    """Small stdlib HTTP client for the remote cache service."""

    def __init__(self, base_url, token="", timeout=30.0, download_timeout=600.0):
        base = str(base_url or "").strip().rstrip("/")
        if not base:
            raise ValueError("remote cache base_url is required")
        if not base.lower().startswith(("http://", "https://")):
            base = "http://" + base
        self.base_url = base
        self.token = str(token or "").strip()
        self.timeout = float(timeout or 30.0)
        self.download_timeout = float(download_timeout or 600.0)

    def _headers(self, extra=None):
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            headers["X-SYTKTV-Token"] = self.token
        if extra:
            headers.update(extra)
        return headers

    def _url(self, path):
        return self.base_url + path

    def _request_json(self, method, path, payload=None, timeout=None):
        data = None
        headers = self._headers()
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self._url(path), data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(
                req, timeout=timeout if timeout is not None else self.timeout
            ) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace").strip()
            except Exception:
                body = ""
            if len(body) > 300:
                body = body[:300] + "..."
            raise RemoteCacheError(
                f"HTTP {exc.code}" + (f": {body}" if body else "")
            ) from exc
        except urllib.error.URLError as exc:
            raise RemoteCacheError(f"network error: {exc.reason}") from exc
        except Exception as exc:
            raise RemoteCacheError(str(exc)) from exc
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception as exc:
            raise RemoteCacheError(f"invalid JSON response: {exc}") from exc

    def health(self, timeout=5.0):
        return self._request_json("GET", "/v1/health", timeout=timeout)

    def list_entries(self, timeout=None, kind="preprocess"):
        prefix = api_prefix(kind)
        data = self._request_json("GET", f"{prefix}/entries", timeout=timeout)
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            raise RemoteCacheError("malformed entry listing from remote cache")
        return entries

    def get_entry(self, vid, timeout=None, kind="preprocess"):
        prefix = api_prefix(kind)
        path = f"{prefix}/entries/{urllib.parse.quote(str(vid), safe='')}"
        return self._request_json("GET", path, timeout=timeout)

    def download_file(self, vid, filename, dest_path, expected_size=None,
                      expected_sha256=None, timeout=None, kind="preprocess",
                      progress_cb=None):
        prefix = api_prefix(kind)
        path = (
            f"{prefix}/entries/{urllib.parse.quote(str(vid), safe='')}"
            f"/files/{urllib.parse.quote(str(filename), safe='')}"
        )
        req = urllib.request.Request(
            self._url(path), headers=self._headers(), method="GET"
        )
        dest_path = str(dest_path)
        parent = os.path.dirname(dest_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        part_path = dest_path + ".part"
        h = hashlib.sha256()
        size = 0
        try:
            total_hint = expected_size
            with urllib.request.urlopen(
                req, timeout=timeout if timeout is not None else self.download_timeout
            ) as resp, open(part_path, "wb") as out:
                if total_hint is None:
                    try:
                        total_hint = int(resp.headers.get("Content-Length") or 0) or None
                    except Exception:
                        total_hint = None
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
                    if progress_cb is not None:
                        try:
                            progress_cb(size, total_hint)
                        except Exception:
                            pass
            if expected_size is not None and int(expected_size) != size:
                raise RemoteCacheError(
                    f"size mismatch for {vid}/{filename}: got {size}, expected {expected_size}"
                )
            digest = h.hexdigest()
            if expected_sha256 and str(expected_sha256).lower() != digest:
                raise RemoteCacheError(
                    f"checksum mismatch for {vid}/{filename}"
                )
            os.replace(part_path, dest_path)
            return {"size": size, "sha256": digest}
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace").strip()
            except Exception:
                body = ""
            if len(body) > 300:
                body = body[:300] + "..."
            msg = f"HTTP {exc.code}" + (f": {body}" if body else "")
            raise RemoteCacheError(msg) from exc
        except urllib.error.URLError as exc:
            raise RemoteCacheError(f"network error: {exc.reason}") from exc
        except RemoteCacheError:
            raise
        except Exception as exc:
            raise RemoteCacheError(str(exc)) from exc
        finally:
            try:
                if os.path.exists(part_path):
                    os.remove(part_path)
            except Exception:
                pass

    def mark_played(self, vid, played_at=None, timeout=None, kind="preprocess"):
        prefix = api_prefix(kind)
        path = f"{prefix}/entries/{urllib.parse.quote(str(vid), safe='')}/played"
        payload = {}
        if played_at is not None:
            payload["played_at"] = float(played_at)
        return self._request_json("POST", path, payload=payload, timeout=timeout)

    def status(self, timeout=None, kind="preprocess"):
        return self._request_json(
            "GET", f"{api_prefix(kind)}/status", timeout=timeout
        )
