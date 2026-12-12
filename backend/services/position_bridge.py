"""Loopback HTTP bridge: the lyrics extension reports transport events
(seek / pause / ended / video change) from the YouTube tab so the Python
player can resync its autoplay timer + sync clock when the user manipulates
the YouTube UI directly instead of the SYTKTV UI. Also serves
POST /sytktv/parse: LLM title extraction via Gemini (GEMINI_API_KEY env),
so no separate proxy deployment is needed when the app is running.

Binds 127.0.0.1 only. Requests must come from a YouTube origin (checked via
the Origin header when present) and the reported videoId must match the
currently playing track (enforced in player_core.handle_external_position).
The extension POSTs with Content-Type: text/plain (a CORS "simple request",
no preflight); the body is JSON regardless.
"""

import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ALLOWED_ORIGINS = {"https://www.youtube.com", "https://music.youtube.com"}

_PARSE_PROMPT = (
    "You extract the song artist and title from a YouTube music video.\n"
    "Reply with ONLY a JSON object, no other text:\n"
    '{"artist": "...", "title": "..."}\n'
    "Rules:\n"
    "- artist: the performing artist/band (not the record label/channel if that differs)\n"
    "- title: the song title only, without 'Official Video', 'MV', brackets, feat. credits, or album info\n"
    "- preserve the original language/script of the title\n"
    "- if you cannot tell, make your best guess from context"
)


def llm_parse_title(payload: dict) -> dict | None:
    """Ask Gemini (Google AI Studio key from env GEMINI_API_KEY) to extract
    artist/title from messy YouTube metadata. Returns {"artist", "title"}
    or None on any failure (unconfigured, upstream error, bad reply).
    Model overridable via SYTKTV_PARSE_MODEL (default gemma-4-26b-a4b-it)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[llm-parse] skipped: GEMINI_API_KEY not configured")
        return None
    try:
        duration = float(payload.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration > 10800:
        print(f"[llm-parse] skipped: duration {duration:.0f}s too long")
        return None
    model = os.getenv("SYTKTV_PARSE_MODEL", "").strip() or "gemma-4-26b-a4b-it"
    print(f"[llm-parse] request model={model} title={str(payload.get('rawTitle') or '')[:80]!r} channel={str(payload.get('channelName') or '')[:40]!r}")
    prompt = (
        _PARSE_PROMPT
        + "\n\nVideo title: " + str(payload.get("rawTitle") or "")[:300]
        + "\nChannel: " + str(payload.get("channelName") or "")[:200]
        + "\nDescription: " + str(payload.get("description") or "")[:1500]
        + "\nDuration seconds: " + (str(int(duration)) if duration else "unknown")
    )
    # Gemma 4 spends part of its output on thinking parts; the budget must
    # cover thinking + final answer or the reply comes back empty.
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 1024},
    }).encode("utf-8")
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + urllib.request.quote(model, safe="")
        + ":generateContent?key=" + urllib.request.quote(api_key, safe="")
    )
    data = None
    for attempt in range(2):
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as e:
            code = getattr(e, "code", None)
            if code in (429, 503) and attempt == 0:
                print(f"[llm-parse] upstream {code}, retrying once")
                time.sleep(3)
                continue
            print(f"[llm-parse] upstream request failed: {e}")
            return None
    if data is None:
        return None
    parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    # Exclude thinking parts (Gemma 4 returns reasoning in separate parts).
    text = "".join(p.get("text") or "" for p in parts if not p.get("thought"))
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        print(f"[llm-parse] unparsable reply: {text[:160]!r}")
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except Exception as e:
        print(f"[llm-parse] bad JSON in reply ({e}): {text[:160]!r}")
        return None
    title = str(parsed.get("title") or "").strip()
    if not title:
        print(f"[llm-parse] reply missing title: {text[:160]!r}")
        return None
    result = {"artist": str(parsed.get("artist") or "").strip(), "title": title}
    print(f"[llm-parse] -> artist={result['artist']!r} title={result['title']!r}")
    return result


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
            # CORS preflight (triggered by application/json POSTs such as
            # /sytktv/parse): answer 204 with allow headers for YouTube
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
            path = self.path.split("?")[0]
            if path not in ("/sytktv/position", "/sytktv/parse"):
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
            if path == "/sytktv/parse":
                # Local LLM title parse (Gemini via env key). 503 when no
                # key is configured so the extension falls back silently.
                if not os.getenv("GEMINI_API_KEY", "").strip():
                    print("[llm-parse] 503: GEMINI_API_KEY not configured")
                    self._send_json(503, {"error": "GEMINI_API_KEY not configured"})
                    return
                result = llm_parse_title(data)
                if result is None:
                    self._send_json(502, {"error": "unparsable response"})
                else:
                    self._send_json(200, result)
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
