"""Loopback HTTP bridge: the lyrics extension reports transport events
(seek / pause / ended / video change) from the YouTube tab so the Python
player can resync its autoplay timer + sync clock when the user manipulates
the YouTube UI directly instead of the SYTKTV UI.

Binds 127.0.0.1 only. Requests must come from a YouTube origin (checked via
the Origin header when present) and the reported videoId must match the
currently playing track (enforced in player_core.handle_external_position).
The extension POSTs with Content-Type: text/plain (a CORS "simple request",
no preflight); the body is JSON regardless.
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ALLOWED_ORIGINS = {"https://www.youtube.com", "https://music.youtube.com"}

def _make_handler(player):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silence default logging
            pass

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            return origin is None or origin in _ALLOWED_ORIGINS

        def _send_json(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            origin = self.headers.get("Origin") or ""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if origin in _ALLOWED_ORIGINS:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            # CORS preflight: answer 204 with allow headers for YouTube
            # origins, otherwise browsers block the real request.
            origin = self.headers.get("Origin") or ""
            self.send_response(204)
            if origin in _ALLOWED_ORIGINS:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "86400")
                self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self.path.split("?")[0] == "/sytktv/health":
                self._send_json(200, {"ok": True})
            else:
                self._send_json(404, {"ok": False})

        def do_POST(self):
            if self.path.split("?")[0] != "/sytktv/position":
                self._send_json(404, {"ok": False})
                return
            if not self._origin_ok():
                self._send_json(403, {"ok": False})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                data = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                self._send_json(400, {"ok": False})
                return
            handled = player.handle_external_position(
                video_id=str(data.get("videoId") or ""),
                current_time=float(data.get("currentTime") or 0.0),
                duration=data.get("duration"),
                paused=bool(data.get("paused")),
                ended=bool(data.get("ended")),
            )
            self._send_json(200, {"ok": True, "handled": bool(handled)})

    return Handler


def start_position_bridge(player, port: int | None = None):
    """Start the bridge HTTP server in a daemon thread.

    Returns (server, thread) or (None, None) if the port is unavailable.
    Port from SYTKTV_BRIDGE_PORT env (default 8765); 0 = ephemeral (tests).
    """
    if port is None:
        try:
            port = int(os.getenv("SYTKTV_BRIDGE_PORT", "8765") or 8765)
        except ValueError:
            port = 8765
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(player))
    except OSError as e:
        print(f"[bridge] could not listen on 127.0.0.1:{port} ({e}); position reports disabled")
        return None, None
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="position-bridge")
    thread.start()
    print(f"[bridge] listening on http://127.0.0.1:{server.server_address[1]}/sytktv/position")
    return server, thread
