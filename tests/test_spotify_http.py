"""spotipy with our session: a rate limit is raised at once, not slept on."""

import logging
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import spotipy

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from backend.services.spotify_http import retry_after_seconds, spotify_session


class SpotifySessionTests(unittest.TestCase):
    def setUp(self):
        self.replies = replies = []
        self.requests = requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                status, headers = replies.pop(0)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/me"
        session = spotify_session(retries=2)
        self.addCleanup(session.close)
        self.client = spotipy.Spotify(auth="t", requests_session=session)
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_rate_limit_is_raised_at_once_with_its_wait(self):
        self.replies.append((429, {"Retry-After": "30"}))
        started = time.monotonic()
        with self.assertRaises(spotipy.SpotifyException) as caught:
            self.client._get(self.url)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(caught.exception.http_status, 429)
        self.assertEqual(retry_after_seconds(caught.exception), 30.0)
        self.assertEqual(len(self.requests), 1)

    def test_server_errors_are_still_retried(self):
        self.replies += [(503, {"Retry-After": "30"}), (200, {})]
        started = time.monotonic()
        self.assertEqual(self.client._get(self.url), {})
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(len(self.requests), 2)

    def test_missing_or_bad_header_uses_the_default(self):
        for headers in (None, {}, {"Retry-After": "soon"}):
            error = spotipy.SpotifyException(429, -1, "", headers=headers)
            self.assertEqual(retry_after_seconds(error, default=9.0), 9.0)


if __name__ == "__main__":
    unittest.main()
