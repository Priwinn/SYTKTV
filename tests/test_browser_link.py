"""Browser songs: the extension link over a real loopback server."""

import http.client
import json
import threading
import time
import unittest
from unittest import mock

from playback_fakes import finish, make_player, sp, wait_idle, yt

from backend.services import browser_link
from backend.services.position_bridge import start_position_bridge

ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
VIDEO = {name: f"{name:_<11}" for name in ("a", "b", "c", "d", "e", "f", "g")}


def post(port, path, body, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
        send = {"Origin": ORIGIN, "Content-Type": "text/plain"}
        send.update(headers or {})
        conn.request("POST", path, raw, {k: v for k, v in send.items() if v is not None})
        response = conn.getresponse()
        return response.status, json.loads(response.read() or b"{}")
    finally:
        conn.close()


class FakeExtension:
    """Polls like the service worker does. ``answer(command)`` returns the
    result of a command, or None to leave it unanswered."""

    def __init__(self, port, answer=None, client_id="one", tab=None):
        self.port, self.client_id, self.tab = port, client_id, tab
        self.answer = answer or (lambda command: {"ok": True, "closed": True, "paused": True})
        self.commands, self.seen, self.outbox = [], [], []
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stopped.is_set():
            sent = list(self.outbox)
            try:
                _status, data = post(self.port, "/sytktv/poll", {
                    "clientId": self.client_id, "version": "0.2.0", "tab": self.tab,
                    "seen": self.seen, "results": sent,
                })
            except OSError:
                return
            if self.stopped.is_set():
                return
            del self.outbox[:len(sent)]
            for command in data.get("commands", []):
                self.commands.append(command)
                self.seen.append(command["id"])
                result = self.answer(command)
                if result is not None:
                    self.outbox.append({"id": command["id"], **result})

    def names(self):
        return [c["cmd"] for c in self.commands]

    def opened(self):
        return [c["videoId"].rstrip("_") for c in self.commands if c["cmd"] == "open"]

    def stop(self):
        self.stopped.set()


class _Case(unittest.TestCase):
    def player(self, *tracks):
        p = make_player(*tracks)
        for name in ("browser_open", "browser_present", "browser_close",
                     "browser_toggle_pause", "_playback_sleep"):
            delattr(p, name)  # the real ones
        link = p._browser_link
        link.poll_hold = 0.2
        link.connected_grace = 0.3
        link.receipt_timeout = 0.5
        link.report_timeout = 0.8
        link.open_timeout = 1.5
        link.reply_timeout = 0.5
        server, thread = start_position_bridge(p, port=0)
        self.port = server.server_address[1]
        patcher = mock.patch("backend.playback.browser.webbrowser.open", return_value=True)
        self.webbrowser = patcher.start()
        self.addCleanup(patcher.stop)
        # Cleanups run last-first: worker, waiting polls, then the server.
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(link.close)
        self.addCleanup(finish, p)
        return p

    def extension(self, player, **kwargs):
        ext = FakeExtension(self.port, **kwargs)
        self.addCleanup(ext.stop)
        self.until(lambda: ext.client_id in player._browser_link.connected_clients())
        return ext

    def until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "condition not reached")
            time.sleep(0.01)

    def next(self, player):
        player.request_next()
        wait_idle(player)

    def title(self, player):
        return (player.current_playing_info() or {}).get("title", "")


class ConnectedTests(_Case):
    def test_open_is_sent_and_counted_after_the_report(self):
        p = self.player(yt("a"), yt("b"))
        ext = self.extension(p)
        self.next(p)
        self.assertEqual(ext.opened(), ["a"])
        command = ext.commands[0]
        self.assertEqual((command["fullscreen"], command["adopt"]), (True, False))
        self.assertNotIn("url", command)
        self.webbrowser.assert_not_called()
        self.assertEqual(list(p.play_counts), [p._current_track.url])

    def test_a_finished_song_keeps_the_tab_for_the_next_browser_song(self):
        p = self.player(yt("a"), yt("b"), sp("s"))
        ext = self.extension(p)
        self.next(p)
        p.notify_track_ended(p._session_token)
        wait_idle(p)
        self.assertEqual(ext.names(), ["open", "open"])
        p.notify_track_ended(p._session_token)  # Spotify is next
        wait_idle(p)
        self.assertEqual(ext.names(), ["open", "open", "close"])

    def test_a_video_that_cannot_play_is_skipped_as_a_failure(self):
        p = self.player(yt("a"), yt("b"))
        self.extension(p, answer=lambda c: (
            {"ok": False, "error": "unavailable"} if c.get("videoId") == VIDEO["a"]
            else {"ok": True}
        ))
        self.next(p)
        self.assertEqual(p._current_track.title, "b")
        self.assertEqual(list(p.play_counts), [p._current_track.url])
        self.assertIsNone(p._browser_link.unavailable)

    def test_next_during_the_wait_interrupts_it(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        p._browser_link.open_timeout = 30
        ext = self.extension(p, answer=lambda c: (
            None if c.get("videoId") == VIDEO["a"] else {"ok": True}
        ))
        p.request_next()
        self.until(lambda: ext.opened() == ["a"])
        started = time.monotonic()
        self.next(p)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(p._current_track.title, "b")
        self.assertEqual(list(p.play_counts), [p._current_track.url])

    def test_stop_during_the_wait_closes_the_tab(self):
        p = self.player(yt("a"))
        p._browser_link.open_timeout = 30
        ext = self.extension(p, answer=lambda c: None if c["cmd"] == "open" else {"ok": True})
        p.request_next()
        self.until(lambda: ext.opened() == ["a"])
        p.request_stop(wait_after=False)
        wait_idle(p)
        self.until(lambda: "close" in ext.names())
        self.assertIsNone(p.current_playing_info())

    def test_browser_that_closed_since_its_last_poll_falls_back(self):
        p = self.player(yt("a"))
        p._browser_link.connected_grace = 30
        ext = self.extension(p)
        ext.stop()
        ext.thread.join(5)
        self.next(p)
        self.webbrowser.assert_called_once()

    def test_pause_follows_the_resulting_state(self):
        p = self.player(yt("a"))
        state = {"paused": False}

        def answer(command):
            if command["cmd"] == "toggle":
                state["paused"] = not state["paused"]
            return {"ok": True, "paused": state["paused"]}

        self.extension(p, answer=answer)
        p._start_autoplay_timer = p.__class__._start_autoplay_timer.__get__(p)
        self.next(p)
        p.request_toggle_pause()
        wait_idle(p)
        self.assertTrue(p._autoplay_paused)
        # Resumed in the browser, then paused there again, unreported.
        state["paused"] = False
        p.request_toggle_pause()
        wait_idle(p)
        self.assertTrue(p._autoplay_paused)
        p.request_toggle_pause()
        wait_idle(p)
        self.assertFalse(p._autoplay_paused)
        p._clear_autoplay_bookkeeping()

    def test_unanswered_pause_is_not_reported_as_done_nor_delivered_later(self):
        p = self.player(yt("a"))
        self.extension(p, answer=lambda c: {"ok": True} if c["cmd"] != "toggle" else None)
        self.next(p)
        self.assertFalse(p.browser_toggle_pause("a"))
        self.assertNotIn("toggle", [c.name for c in p._browser_link._commands])

    def test_shutdown_closes_the_tab_quickly(self):
        p = self.player(yt("a"))
        ext = self.extension(p)
        self.next(p)
        started = time.monotonic()
        p.shutdown(timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(ext.names(), ["open", "close"])


class AdoptTests(_Case):
    def test_opens_the_browser_once_and_adopts_the_tab(self):
        p = self.player(yt("a"), yt("b"))
        started = []

        def open_browser(url):
            started.append(self.extension_later(p))
            return True

        self.webbrowser.side_effect = open_browser
        self.next(p)
        self.webbrowser.assert_called_once_with(yt("a").url)
        self.assertTrue(started[0].commands[0]["adopt"])
        self.assertEqual(p._current_track.title, "a")
        self.assertEqual(len(p.play_counts), 1)

    def extension_later(self, player):
        ext = FakeExtension(self.port)
        self.addCleanup(ext.stop)
        return ext

    def test_a_browser_without_the_tab_does_not_decide_for_another(self):
        link = browser_link.BrowserLink()
        link.poll_hold = 0
        link.poll("x", set(), [], None)
        link.poll("y", set(), [], None)
        command = link.send("open", adopt=True)
        link.poll("x", set(), [{"id": command.id, "ok": False, "error": "no-report"}], None)
        self.assertIsNone(command.result)
        link.poll("y", set(), [{"id": command.id, "ok": True}], None)
        self.assertTrue(command.result["ok"])
        self.assertEqual(link.connected_client(), "y")

    def test_received_commands_are_not_repeated_but_lost_ones_are(self):
        link = browser_link.BrowserLink()
        link.poll_hold = 0
        command = link.send("toggle")
        self.assertEqual([c["id"] for c in link.poll("x", set(), [], None)], [command.id])
        self.assertEqual([c["id"] for c in link.poll("x", set(), [], None)], [command.id])
        self.assertEqual(link.poll("x", {command.id}, [], None), [])
        other = browser_link.BrowserLink().send("toggle")
        self.assertNotEqual(other.id, command.id)


class AutoplayHintTests(_Case):
    HINT = "a · click the video once to start it"

    def blocked(self, *tracks):
        p = self.player(*tracks)
        ext = self.extension(p, answer=lambda c: {
            "ok": True, "closed": True, "blocked": c.get("videoId") == VIDEO["a"],
        })
        self.next(p)
        return p, ext

    def position(self, player, paused, name="a"):
        post(self.port, "/sytktv/position",
             {"videoId": VIDEO[name], "currentTime": 1, "paused": paused})
        wait_idle(player)

    def test_hint_stays_until_the_video_plays(self):
        p, _ext = self.blocked(yt("a"))
        self.assertEqual(self.title(p), self.HINT)
        self.position(p, paused=True)
        self.assertEqual(self.title(p), self.HINT)
        self.position(p, paused=False, name="b")  # another video
        self.assertEqual(self.title(p), self.HINT)
        self.position(p, paused=False)
        self.assertEqual(self.title(p), "a")

    def test_hint_ends_with_the_song(self):
        p, _ext = self.blocked(yt("a"), yt("b"))
        self.next(p)
        self.assertEqual(self.title(p), "b")

    def test_no_hint_when_autoplay_works(self):
        p = self.player(yt("a"))
        self.extension(p)
        self.next(p)
        self.assertEqual(self.title(p), "a")


class NoExtensionTests(_Case):
    def test_all_browser_queue_stops_with_one_tab_and_a_message(self):
        p = self.player(*[yt(n) for n in "abcdefg"])
        self.next(p)
        self.webbrowser.assert_called_once()
        self.assertEqual(self.title(p), browser_link.NEEDS_EXTENSION)
        self.assertEqual(p.play_counts, {})
        self.assertIsNone(p._current_track)
        self.assertEqual(len(p._queue), 7)

    def test_cached_and_spotify_songs_keep_playing(self):
        p = self.player(yt("a"), yt("b"), yt("c"), yt("d"), yt("e"), yt("f"), sp("s"))
        self.next(p)
        self.assertEqual(p._current_track.title, "s")
        self.webbrowser.assert_called_once()
        self.assertIn(browser_link.NEEDS_EXTENSION, self.title(p))
        # The next one is skipped to Spotify again without opening tabs.
        p.notify_track_ended(p._session_token)
        wait_idle(p)
        self.assertEqual(p._current_track.title, "s")
        self.webbrowser.assert_called_once()

    def test_cached_youtube_song_is_played_while_skipping(self):
        p = self.player(yt("a"), yt("b"))
        p._preprocess = mock.Mock()
        p._preprocess.is_ready.side_effect = lambda vid: vid == VIDEO["b"]
        p._try_play_preprocessed = lambda track, vid: p.events.append(("mpv", track.title)) or True
        with mock.patch("backend.services.mpv_sync_player.find_mpv", return_value="mpv"):
            self.next(p)
        self.assertIn(("mpv", "b"), p.events)
        self.webbrowser.assert_called_once()

    def test_next_by_hand_tries_once_more(self):
        p = self.player(yt("a"), yt("b"))
        self.next(p)
        self.next(p)
        self.assertEqual(self.webbrowser.call_count, 2)

    def test_play_by_hand_tries_once_more(self):
        p = self.player(yt("a"), sp("s"))
        self.next(p)
        p.request_play(yt("a"))
        wait_idle(p)
        self.assertEqual(self.webbrowser.call_count, 2)
        self.assertEqual(p._current_track.title, "s")

    def test_a_heartbeat_ends_the_skipping(self):
        p = self.player(yt("a"), yt("b"))
        self.next(p)
        ext = self.extension(p)
        self.assertIsNone(p._browser_link.unavailable)
        p.notify_track_ended(p._session_token)  # nothing is playing: ignored
        self.next(p)
        self.assertEqual(len(ext.opened()), 1)
        self.assertIsNotNone(p._current_track)

    def test_old_extension_is_told_to_reload(self):
        p = self.player(yt("a"))

        def open_browser(url):
            threading.Timer(0.1, post, (self.port, "/sytktv/position", {
                "videoId": VIDEO["a"], "currentTime": 1,
            }, {"Origin": "https://www.youtube.com"})).start()
            return True

        self.webbrowser.side_effect = open_browser
        self.next(p)
        self.assertEqual(self.title(p), browser_link.OLD_EXTENSION)

    def test_busy_port_disables_browser_songs(self):
        p = self.player(yt("a"), sp("s"))
        p._browser_link.disabled = "port in use"
        self.next(p)
        self.assertEqual(p._current_track.title, "s")
        self.webbrowser.assert_not_called()


class BridgeSecurityTests(_Case):
    POLL = {"clientId": "c", "seen": [], "results": [], "tab": None}

    def test_origins(self):
        self.player()
        for origin, poll, position in (
            (ORIGIN, 200, 200),
            (None, 200, 200),
            ("https://www.youtube.com", 403, 200),
            ("https://evil.example", 403, 403),
            ("null", 403, 403),
        ):
            headers = {"Origin": origin}
            self.assertEqual(post(self.port, "/sytktv/poll", self.POLL, headers)[0], poll, origin)
            self.assertEqual(
                post(self.port, "/sytktv/position", {"videoId": "x"}, headers)[0], position, origin
            )

    def test_host_must_be_the_loopback_address(self):
        self.player()
        for host, code in (
            (f"127.0.0.1:{self.port}", 200),
            (f"localhost:{self.port}", 200),
            (f"evil.example:{self.port}", 403),
            ("127.0.0.1", 403),
        ):
            self.assertEqual(
                post(self.port, "/sytktv/poll", self.POLL, {"Host": host})[0], code, host
            )

    def test_malformed_and_oversized_bodies(self):
        self.player()
        for body in ("{", "[1]", '{"clientId": 5}', '{"clientId": "c", "seen": 1}',
                     '{"clientId": "c", "results": [1]}', b"\xff\xfe"):
            self.assertEqual(post(self.port, "/sytktv/poll", body)[0], 400, body)
        self.assertEqual(post(self.port, "/sytktv/position", '{"currentTime": "x"}')[0], 400)
        big = {"clientId": "c", "pad": "x" * 70000}
        for headers in ({}, {"Content-Length": "-1"}):
            try:
                status = post(self.port, "/sytktv/poll", big if not headers else "", headers)[0]
            except OSError:
                status = 400  # the server closed while the body was being sent
            self.assertEqual(status, 400)

    def closed(self, name):
        return post(self.port, "/sytktv/position", {"videoId": VIDEO[name], "closed": True})[1]

    def test_closed_tab_moves_on_at_once(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        ext = self.extension(p)
        self.next(p)
        self.assertFalse(self.closed("b")["handled"])  # not the current song
        self.assertTrue(self.closed("a")["handled"])
        self.until(lambda: ext.opened() == ["a", "b"])
        wait_idle(p)
        self.assertFalse(self.closed("a")["handled"])  # late: b stays
        wait_idle(p)
        self.assertEqual(p._current_track.title, "b")

    def test_tabs_closed_right_after_start_stop_the_queue(self):
        p = self.player(*[yt(n) for n in "abcdefg"])
        ext = self.extension(p)
        self.next(p)
        for count in range(5):
            self.assertTrue(self.closed(ext.opened()[count])["handled"])
            wait_idle(p)
        self.assertEqual(len(ext.opened()), 5)
        self.assertIsNone(p._current_track)
        self.assertIn("Stopped", self.title(p))

    def test_closed_report_while_the_app_is_opening_is_ignored(self):
        p = self.player(yt("a"), yt("a"))
        p._browser_link.open_timeout = 30
        answers = []
        ext = self.extension(p, answer=lambda c: answers.pop(0) if answers else None)
        p.request_next()
        self.until(lambda: ext.opened() == ["a"])
        self.assertFalse(self.closed("a")["handled"])

    def test_next_wins_over_a_closed_report(self):
        p = self.player(yt("a"), yt("b"), yt("c"))
        ext = self.extension(p)
        self.next(p)
        release = threading.Event()
        p._playback_worker().submit("block", release.wait, 10)
        p.request_next()
        self.closed("a")
        release.set()
        wait_idle(p)
        self.assertEqual(ext.opened(), ["a", "b"])

    def test_failed_report_moves_on(self):
        p = self.player(yt("a"), yt("b"))
        ext = self.extension(p)
        self.next(p)
        post(self.port, "/sytktv/position", {"videoId": VIDEO["a"], "failed": True})
        self.until(lambda: ext.opened() == ["a", "b"])


if __name__ == "__main__":
    unittest.main()
