"""Spotify playlist paging and the /items -> /tracks fallback."""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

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

    def serve(self, names):
        """Serve ``names`` in pages; returns the (offset, limit) requested."""
        requests = []

        def items(playlist_id, additional_types, limit=100, offset=0):
            requests.append((offset, limit))
            end = offset + limit
            return page(*names[offset:end], total=len(names),
                        next_url=end if end < len(names) else None)

        self.client.playlist_items.side_effect = items
        self.client.next.side_effect = lambda result: items(
            "abc123", ("track",), offset=result["next"]
        )
        return requests

    def test_a_playlist_under_one_page_loads_in_one_request(self):
        names = [f"s{i}" for i in range(67)]
        requests = self.serve(names)
        for _ in range(2):
            self.assertEqual(self.fetch()[0], names)
        self.assertEqual(requests, [(0, 100), (58, 10)])

    def test_refresh_requests_only_the_end_until_something_changes(self):
        names = [f"s{i}" for i in range(167)]
        requests = self.serve(names)
        self.assertEqual(self.fetch()[0], names)
        self.assertEqual(requests, [(0, 100), (100, 100)])

        del requests[:]
        self.assertEqual(self.fetch()[0], names)
        self.assertEqual(requests, [(158, 10)])

        for change in (
            lambda: names.append("new"),
            lambda: names.pop(3),
            lambda: (names.pop(3), names.append("newer")),
            lambda: names.extend(f"m{i}" for i in range(60)),
        ):
            change()
            del requests[:]
            self.assertEqual(self.fetch()[0], names)
            self.assertEqual(requests[1:3], [(0, 100), (100, 100)])
            del requests[:]
            self.assertEqual(self.fetch()[0], names)
            self.assertEqual(requests, [(len(names) - 9, 10)])

    def test_items_reads_every_page_in_both_item_shapes(self):
        self.client.playlist_items.return_value = page("a", next_url="page-2")
        self.client.next.return_value = page("b", key="track")

        self.assertEqual(self.fetch()[0], ["a", "b"])
        self.client.playlist_items.assert_called_once_with(
            "abc123", additional_types=("track",), limit=100, offset=0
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
                    offset=0,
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


if __name__ == "__main__":
    unittest.main()
