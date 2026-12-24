"""Spotify playlist paging and the /items -> /tracks fallback."""

import hashlib
import io
import json
import logging
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock
from urllib.parse import parse_qs, urlparse

import requests
import spotipy

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from backend.services.spotify_http import EtagSession, spotify_session
from backend.services.spotify_playlist import SpotifyPlaylist


class HttpError(Exception):
    """Shaped like spotipy's SpotifyException."""

    def __init__(self, status, message="nope", headers=None):
        super().__init__(f"http {status}: {message}")
        self.http_status = status
        self.headers = headers


def page(*names, key="item", total=None, next_url=None):
    result = {
        "items": [
            {key: {"id": name, "name": name, "artists": []}} for name in names
        ],
        "next": next_url,
    }
    result["total"] = len(names) if total is None else total
    return result


class SpotifyPlaylistTests(unittest.TestCase):
    def setUp(self):
        self.playlist = SpotifyPlaylist(
            "https://open.spotify.com/playlist/abc123", "id", "secret"
        )
        self.client = mock.Mock()

    def fetch(self):
        # fetch_tracks drops the client after an error; give it the fake again.
        self.playlist._client = self.client
        output = io.StringIO()
        with redirect_stdout(output):
            tracks = self.playlist.fetch_tracks(quiet=True)
        return [t.title for t in tracks], output.getvalue()

    def calls(self):
        return self.client.playlist_items.call_count, self.client._get.call_count

    def test_rate_limit_stops_requests_until_it_ends(self):
        self.client.playlist_items.side_effect = [
            HttpError(429, headers={"Retry-After": "7200"}), page("a"),
        ]
        with mock.patch("backend.services.spotify_playlist.time") as clock:
            clock.monotonic.return_value = 100.0
            tracks, output = self.fetch()
            self.assertEqual(tracks, [])
            self.assertIn("120 min", output)
            clock.monotonic.return_value = 7299.0
            self.assertEqual(self.fetch(), ([], ""))
            self.assertEqual(self.calls(), (1, 0))
            clock.monotonic.return_value = 7301.0
            self.assertEqual(self.fetch()[0], ["a"])

    def test_items_reads_every_page_in_both_item_shapes(self):
        self.client.playlist_items.return_value = page("a", next_url="page-2")
        self.client.next.return_value = page("b", key="track")

        self.assertEqual(self.fetch()[0], ["a", "b"])
        self.client.playlist_items.assert_called_once_with(
            "abc123", additional_types=("track",), limit=100
        )
        self.client._get.assert_not_called()

    def test_falls_back_to_tracks_and_pages(self):
        no_list = {"name": "metadata only"}
        empty_without_total = {"items": [], "next": None}
        for failure in (
            HttpError(403),
            HttpError(404),
            no_list,
            None,
            empty_without_total,
            page(total=5),
        ):
            with self.subTest(failure=failure):
                self.setUp()
                self.client.playlist_items.side_effect = [failure]
                self.client._get.return_value = page(
                    "a", key="track", next_url="page-2"
                )
                self.client.next.return_value = page("b", key="track")

                self.assertEqual(self.fetch()[0], ["a", "b"])
                self.client._get.assert_called_once_with(
                    "playlists/abc123/tracks",
                    limit=100,
                    additional_types="track",
                )
                self.client.next.assert_called_once()

    def test_remembers_the_endpoint_that_worked(self):
        self.client.playlist_items.side_effect = HttpError(403)
        self.client._get.return_value = page("a")

        for _ in range(3):
            self.assertEqual(self.fetch()[0], ["a"])

        self.assertEqual(self.calls(), (1, 3))

    def test_tries_the_other_endpoint_when_the_remembered_one_fails(self):
        self.client.playlist_items.side_effect = [HttpError(403), page("b")]
        self.client._get.side_effect = [page("a"), HttpError(404)]

        self.assertEqual(self.fetch()[0], ["a"])
        self.assertEqual(self.fetch()[0], ["b"])
        self.assertEqual(self.playlist._endpoint, "items")
        self.assertEqual(self.calls(), (2, 2))

    def test_both_failing_reports_the_first_error(self):
        self.client.playlist_items.side_effect = HttpError(403, "first")
        self.client._get.side_effect = HttpError(404, "second")
        self.playlist.tracks = ["kept"]

        titles, output = self.fetch()

        self.assertEqual(titles, [])
        self.assertIn("Error fetching Spotify playlist: http 403: first", output)
        self.assertIn("also tried /tracks: http 404: second", output)
        self.assertEqual(self.playlist.tracks, ["kept"])
        self.assertEqual(self.calls(), (1, 1))

    def test_empty_playlist_does_not_fall_back(self):
        self.client.playlist_items.return_value = page(total=0)

        self.assertEqual(self.fetch(), ([], ""))
        self.client._get.assert_not_called()

    def test_other_errors_do_not_fall_back(self):
        for error in (HttpError(429), HttpError(401), ConnectionError("down")):
            with self.subTest(error=error):
                self.setUp()
                self.client.playlist_items.side_effect = error

                self.assertIn(str(error), self.fetch()[1])
                self.client._get.assert_not_called()


class FakeSpotify(requests.adapters.BaseAdapter):
    """Serves ``names`` as a playlist, with ETags, below a real spotipy."""

    def __init__(self, names):
        super().__init__()
        self.names = names
        self.log = []  # (endpoint, offset, status) of every request
        self.status = {}  # endpoint -> error status to answer
        self.etags = True
        self.after_next = None  # called once, after the next answer

    def send(self, request, **kwargs):
        url = urlparse(request.url)
        endpoint = url.path.rsplit("/", 1)[1]
        query = parse_qs(url.query)
        offset = int(query.get("offset", ["0"])[0])
        end = offset + int(query["limit"][0])
        base = request.url.split("?")[0]
        body = json.dumps(page(
            *self.names[offset:end], total=len(self.names),
            next_url=f"{base}?offset={end}&limit={end - offset}"
            if end < len(self.names) else None,
        )).encode()
        etag = '"%s"' % hashlib.md5(body).hexdigest()

        response = requests.Response()
        response.request, response.url = request, request.url
        response.status_code = self.status.get(endpoint, 200)
        if response.status_code != 200:
            body = b"{}"
            response.headers["Retry-After"] = "7200"
        elif self.etags:
            response.headers["ETag"] = etag
            if request.headers.get("If-None-Match") == etag:
                response.status_code, body = 304, b""
        response.raw = io.BytesIO(body)
        self.log.append((endpoint, offset, response.status_code))
        if self.after_next:
            action, self.after_next = self.after_next, None
            action()
        return response

    def close(self):
        pass


class PlaylistCheckTests(unittest.TestCase):
    """A refresh asks for the last page only, and only if it changed."""

    def load(self, count):
        self.names = [f"s{i}" for i in range(count)]
        self.spotify = FakeSpotify(self.names)
        self.playlist = SpotifyPlaylist(
            "https://open.spotify.com/playlist/abc123", "id", "secret"
        )
        self.playlist._http = spotify_session(session=EtagSession())
        self.playlist._http.mount("https://", self.spotify)
        self.playlist._client = spotipy.Spotify(
            auth="t", requests_session=self.playlist._http
        )
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.assertEqual(self.refresh()[0], self.names)

    def refresh(self):
        """One refresh: the titles, and the requests it made."""
        del self.spotify.log[:]
        with redirect_stdout(io.StringIO()):
            tracks = self.playlist.fetch_tracks(quiet=True)
        return [t.title for t in tracks], list(self.spotify.log)

    def assert_unchanged(self, offset):
        self.assertEqual(self.refresh(), (self.names, [("items", offset, 304)]))

    def test_one_page_playlist_needs_one_request_either_way(self):
        self.load(67)
        self.assert_unchanged(0)
        for change in (
            lambda: self.names.append("new"),
            lambda: self.names.pop(3),
            lambda: self.names.reverse(),
            lambda: self.names.clear(),
        ):
            change()
            self.assertEqual(self.refresh(), (self.names, [("items", 0, 200)]))
            self.assert_unchanged(0)

    def test_longer_playlist_is_checked_at_its_last_page(self):
        self.load(167)
        self.assert_unchanged(100)
        for change in (
            lambda: self.names.append("new"),
            lambda: self.names.pop(3),
            lambda: (self.names.pop(3), self.names.append("newer")),
            lambda: (self.names.pop(120), self.names.append("newest")),
            lambda: self.names.extend(f"m{i}" for i in range(60)),
            lambda: self.names.__delitem__(slice(150, None)),
        ):
            change()
            titles, log = self.refresh()
            self.assertEqual(titles, self.names)
            self.assertEqual(log[1:3], [("items", 0, 200), ("items", 100, 200)])
            self.assert_unchanged((len(self.names) - 1) // 100 * 100)

    def test_growing_past_one_page_and_back(self):
        self.load(100)
        self.assert_unchanged(0)
        self.names.append("new")
        self.assertEqual(self.refresh()[0], self.names)
        self.assert_unchanged(100)
        self.names.pop()
        self.assertEqual(self.refresh()[0], self.names)
        self.assert_unchanged(0)

    def test_edit_between_two_pages_of_a_load_is_corrected_next_time(self):
        for edit in (
            lambda: (self.names.pop(3), self.names.append("swapped in")),
            lambda: self.names.pop(3),
            lambda: self.names.__delitem__(slice(67, None)),
        ):
            with self.subTest():
                self.load(250)
                self.playlist._last_etag = None  # the next refresh loads it all
                self.spotify.after_next = edit
                self.refresh()
                self.assertEqual(self.refresh()[0], self.names)

    def test_without_etags_every_refresh_is_a_complete_load(self):
        self.load(67)
        self.spotify.etags = False
        self.names.append("new")
        for _ in range(2):
            self.assertEqual(self.refresh(), (self.names, [("items", 0, 200)]))

    def test_check_falls_back_to_the_other_endpoint(self):
        for count, offset in ((67, 0), (167, 100)):
            with self.subTest(count=count):
                self.load(count)
                self.spotify.status["items"] = 404
                self.assertEqual(self.refresh()[0], self.names)
                self.assertEqual(
                    self.refresh(), (self.names, [("tracks", offset, 304)])
                )

    def test_rate_limited_check_waits_then_continues(self):
        for count, offset in ((67, 0), (167, 100)):
            with self.subTest(count=count), mock.patch(
                "backend.services.spotify_playlist.time"
            ) as clock:
                clock.monotonic.return_value = 100.0
                self.load(count)
                self.spotify.status["items"] = 429
                self.assertEqual(self.refresh(), ([], [("items", offset, 429)]))
                self.spotify.status.clear()
                clock.monotonic.return_value = 7299.0
                self.assertEqual(self.refresh(), ([], []))
                clock.monotonic.return_value = 7301.0
                self.assert_unchanged(offset)


if __name__ == "__main__":
    unittest.main()
