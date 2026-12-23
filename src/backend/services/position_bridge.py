"""Loopback HTTP bridge between the player and the SYTKTV browser extension.

POST /sytktv/poll      the extension's long poll (see browser_link)
POST /sytktv/position  transport reports (seek / pause / ended / failed /
                       closed) about a YouTube tab, so the player can resync its timer

Binds 127.0.0.1 only. The Host header must name the loopback address (DNS
rebinding), and requests with an Origin must come from an extension (or, for
position reports, from YouTube). Bodies are JSON, sent as text/plain so the
YouTube page needs no preflight.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_YOUTUBE_ORIGINS = {"https://www.youtube.com", "https://music.youtube.com"}
_EXTENSION_PREFIX = "chrome-extension://"
_MAX_BODY = 64 * 1024


def _is_extension(origin: str) -> bool:
    return origin.startswith(_EXTENSION_PREFIX)


def _parse_poll(data: dict):
    client_id = data.get("clientId")
    seen = data.get("seen", [])
    results = data.get("results", [])
    tab = data.get("tab")
    if not (isinstance(client_id, str) and 0 < len(client_id) <= 64):
        raise ValueError("clientId")
    if not (isinstance(seen, list) and all(isinstance(x, str) for x in seen)):
        raise ValueError("seen")
    if not (isinstance(results, list) and all(isinstance(r, dict) for r in results)):
        raise ValueError("results")
    if not (tab is None or isinstance(tab, dict)):
        raise ValueError("tab")
    return client_id, set(seen), results, tab


def _make_handler(player):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # a stalled client must not keep its thread

        def log_message(self, *args):  # silence default logging
            pass

        def _host_ok(self):
            port = self.server.server_address[1]
            return (self.headers.get("Host") or "").lower() in (
                f"127.0.0.1:{port}", f"localhost:{port}"
            )

        def _origin_ok(self, path):
            origin = self.headers.get("Origin")
            if origin is None or _is_extension(origin):
                return True
            return path == "/sytktv/position" and origin in _YOUTUBE_ORIGINS

        def _cors_origin(self):
            origin = self.headers.get("Origin") or ""
            return origin if origin in _YOUTUBE_ORIGINS or _is_extension(origin) else None

        def _send_json(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            origin = self._cors_origin()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the extension gave up on this poll to send a new one

        def do_OPTIONS(self):
            # CORS preflight: answer 204 with allow headers for allowed
            # origins, otherwise browsers block the real request.
            if not self._host_ok():
                self._send_json(403, {"ok": False})
                return
            origin = self._cors_origin()
            self.send_response(204)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "86400")
                self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if not self._host_ok():
                self._send_json(403, {"ok": False})
            elif self.path.split("?")[0] == "/sytktv/health":
                self._send_json(200, {"ok": True})
            else:
                self._send_json(404, {"ok": False})

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= _MAX_BODY:
                raise ValueError("body size")
            raw = self.rfile.read(length) if length else b""
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("not an object")
            return data

        def _refuse(self, code: int):
            """Answer a POST that is not going to be handled. Its body is read
            first: closing with unread data makes Windows reset the connection,
            and the client may then never see the answer."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if 0 < length <= _MAX_BODY:
                    self.rfile.read(length)
            except (OSError, ValueError):
                pass
            self._send_json(code, {"ok": False})

        def do_POST(self):
            path = self.path.split("?")[0]
            if path not in ("/sytktv/position", "/sytktv/poll"):
                self._refuse(404)
                return
            if not (self._host_ok() and self._origin_ok(path)):
                self._refuse(403)
                return
            try:
                data = self._read_json()
                if path == "/sytktv/poll":
                    poll = _parse_poll(data)
                else:
                    current_time = float(data.get("currentTime") or 0.0)
            except Exception:
                self._send_json(400, {"ok": False})
                return
            link = player._browser_link
            if path == "/sytktv/poll":
                self._send_json(200, {"ok": True, "commands": link.poll(*poll)})
                return
            link.note_position()
            handled = player.handle_external_position(
                video_id=str(data.get("videoId") or ""),
                current_time=current_time,
                duration=data.get("duration"),
                paused=bool(data.get("paused")),
                ended=bool(data.get("ended")),
                failed=bool(data.get("failed")),
                closed=bool(data.get("closed")),
            )
            self._send_json(200, {"ok": True, "handled": bool(handled)})

    return Handler


def start_position_bridge(player, port: int | None = None):
    """Start the bridge HTTP server in a daemon thread.

    Returns (server, thread) or (None, None) if the port is unavailable.
    Uses the fixed default port 8765; 0 = ephemeral (tests).
    """
    if port is None:
        port = 8765

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(player))
    except OSError as e:
        print(f"[bridge] could not listen on 127.0.0.1:{port} ({e}); browser songs disabled")
        return None, None
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="position-bridge")
    thread.start()
    print(f"[bridge] listening on http://127.0.0.1:{server.server_address[1]}/sytktv")
    return server, thread
