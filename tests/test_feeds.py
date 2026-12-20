"""What the bar reads and when it speaks up: quotes, headlines, notifications
and edits, against a TradingView that answers what each test tells it to.

Run: python3 -m unittest discover -s tests
"""

import contextlib
import io
import json
import shutil
import subprocess
import unittest
import urllib.parse
from unittest import mock

from cli import omatrade

NOON = 1_800_000_000
NVDA, TSLA, BTC = "NASDAQ:NVDA", "NASDAQ:TSLA", "BINANCE:BTCUSDT"


def story(story_id, published, urgency=2, symbol=NVDA, **fields):
    return {
        "id": story_id,
        "title": f"Title of {story_id}",
        "provider": "reuters",
        "source": "Reuters",
        "published": published,
        "urgency": urgency,
        "storyPath": f"/news/{story_id}/",
        "relatedSymbols": [{"symbol": symbol}],
        **fields,
    }


def quote(symbol, last, pct=1.0):
    return {"s": symbol, "d": [last, pct, 2.0, f"Name of {symbol}", "USD", "stock"]}


def no_constants(name):
    raise AssertionError(f"{name} is not JSON the panel can read")


class Offline(OSError):
    pass


class Desktop(unittest.TestCase):
    """A watchlist, a clock and a network that are all the test's own."""

    def setUp(self):
        for directory in (omatrade.STATE_DIR, omatrade.CONFIG_DIR):
            shutil.rmtree(directory, ignore_errors=True)
        self.now = NOON
        self.quotes = {"data": []}
        self.feeds = {}
        self.asked, self.sent, self.pokes = [], [], []
        for target, name, stand_in in (
            (omatrade, "start_json", self.start_json),
            (omatrade, "send_notification", lambda item: self.sent.append(item["id"])),
            (omatrade, "poke_bar", lambda: self.pokes.append(1)),
            (omatrade.time, "time", lambda: self.now),
        ):
            patcher = mock.patch.object(target, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.watch(NVDA)

    def start_json(self, url, body=None, timeout=None):
        if url == omatrade.TV_SCAN_URL:
            self.asked.append("quotes")
            answer = self.quotes
        else:
            symbol = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["symbol"][
                0
            ]
            self.asked.append(symbol)
            answer = self.feeds.get(symbol, [])
            answer = {"items": answer} if isinstance(answer, list) else answer

        def finish():
            if isinstance(answer, Exception):
                raise answer
            return answer

        return finish

    def watch(self, *symbols):
        omatrade.write_tv_list([{"name": "", "symbols": list(symbols)}])

    def run_cli(self, *args):
        self.asked.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(omatrade.main(list(args)), 0)
        return out.getvalue()

    def poll(self, *args, after=0):
        self.now += after
        self.sent.clear()
        return json.loads(
            self.run_cli("summary", "--json", *(args or ("--notify",))),
            parse_constant=no_constants,
        )


class Quotes(Desktop):
    def entries(self, data):
        return {
            e["symbol"]: e
            for sec in data["watchlist"]["sections"]
            for e in sec["entries"]
        }

    def test_an_odd_row_costs_only_itself(self):
        self.watch(NVDA, TSLA, BTC)
        self.quotes = {
            "data": [
                "what",
                None,
                {"d": [1]},
                {"s": 7, "d": []},
                {"s": TSLA, "d": None},
                {"s": BTC, "d": ["12", float("nan"), 10**400, None, True]},
                quote(NVDA, 141.5),
            ]
        }
        seen = self.entries(self.poll())
        self.assertEqual(seen[NVDA]["last"], 141.5)
        self.assertFalse(seen[TSLA]["found"])
        self.assertEqual(
            [seen[BTC][k] for k in ("last", "changePct", "change", "name")],
            [None, None, None, ""],
        )

    def test_an_answer_that_is_not_one_keeps_the_last_quotes(self):
        self.quotes = {"data": [quote(NVDA, 141.5)]}
        self.poll()
        for broken in (
            {"error": "busy"},
            [],
            {"data": {}},
            None,
            Offline("no route"),
            ValueError("not json"),
        ):
            with self.subTest(answer=broken):
                self.quotes = broken
                data = self.poll(after=60)
                self.assertEqual(self.entries(data)[NVDA]["last"], 141.5)
                self.assertIn("showing last quotes", data["watchlist"]["error"])

    def test_every_poll_of_the_bar_is_live_but_a_burst_shares_one(self):
        self.quotes = {"data": [quote(NVDA, 141.5)]}
        self.poll()
        self.poll(after=2)
        self.assertNotIn("quotes", self.asked)
        self.poll(after=15)
        self.assertIn("quotes", self.asked)

    def test_a_cache_from_the_future_is_not_trusted(self):
        self.poll()
        self.poll(after=-86400)
        self.assertIn("quotes", self.asked)


class News(Desktop):
    def test_an_odd_story_costs_only_itself(self):
        self.feeds[NVDA] = [
            "what",
            None,
            {},
            {"id": "untitled"},
            {"title": "no id"},
            {"id": None, "title": None},
            story(
                "odd",
                "yesterday",
                urgency=None,
                relatedSymbols=None,
                storyPath=7,
                source=None,
            ),
            story("long", NOON - 5, title="long " * 5000),
            story("link", NOON - 4, storyPath=None, link="javascript:alert(1)"),
            story("bad-link", NOON - 3, storyPath=None, link="https://[oops"),
            story("good", NOON - 2),
        ]
        items = {i["id"]: i for i in self.poll()["news"]["items"]}
        self.assertEqual(list(items), ["good", "bad-link", "link", "long", "odd"])
        self.assertEqual(items["good"]["url"], "https://www.tradingview.com/news/good/")
        self.assertEqual(
            {items[i]["url"] for i in ("link", "bad-link")},
            {"https://www.tradingview.com/news/"},
        )
        self.assertLessEqual(len(items["long"]["title"]), 300)
        self.assertEqual(
            (
                items["odd"]["published"],
                items["odd"]["urgency"],
                items["odd"]["source"],
            ),
            (0, 2, "reuters"),
        )

    def test_a_story_in_two_feeds_is_one_story(self):
        self.watch(NVDA, TSLA)
        both = story(
            "both", NOON - 9, relatedSymbols=[{"symbol": TSLA}, {"symbol": NVDA}]
        )
        self.feeds = {NVDA: [both], TSLA: [both, story("own", NOON - 5, symbol=TSLA)]}
        items = self.poll()["news"]["items"]
        self.assertEqual(
            [(i["id"], i["symbols"]) for i in items],
            [("own", ["TSLA"]), ("both", ["TSLA", "NVDA"])],
        )

    def test_only_a_new_symbol_is_fetched(self):
        self.watch(NVDA, TSLA)
        self.poll()
        self.watch(TSLA, NVDA)
        self.poll(after=20)
        self.assertEqual(self.asked, ["quotes"])
        self.watch(NVDA)
        self.poll(after=20)
        self.assertEqual(self.asked, ["quotes"])
        self.watch(BTC, NVDA)
        self.poll(after=20)
        self.assertEqual(self.asked, ["quotes", BTC])

    def test_one_feed_down_is_retried_alone(self):
        self.watch(NVDA, TSLA)
        self.feeds = {NVDA: [story("up", NOON)], TSLA: Offline("down")}
        data = self.poll()
        self.assertEqual([i["id"] for i in data["news"]["items"]], ["up"])
        self.assertEqual(data["news"]["error"], "")
        self.poll(after=60)
        self.assertEqual(self.asked, ["quotes", TSLA])

    def test_all_feeds_down_keeps_the_last_headlines(self):
        self.feeds[NVDA] = [story("kept", NOON)]
        self.poll()
        self.feeds[NVDA] = {"unexpected": True}
        data = self.poll(after=600)
        self.assertEqual([i["id"] for i in data["news"]["items"]], ["kept"])
        self.assertIn("unreachable", data["news"]["error"])


class Notifications(Desktop):
    def test_breaking_news_is_announced_once(self):
        self.feeds[NVDA] = [story("history", NOON - 60, urgency=1)]
        self.poll()
        self.assertEqual(self.sent, [])
        self.feeds[NVDA] = [
            story("broke", NOON + 200, urgency=1),
            story("routine", NOON + 100),
        ] + self.feeds[NVDA]
        self.poll(after=301)
        self.assertEqual(self.sent, ["broke"])
        self.poll(after=60)
        self.poll(after=301)
        self.assertEqual(self.sent, [])

    def test_coming_online_does_not_announce_the_whole_feed(self):
        self.feeds[NVDA] = Offline("no network yet")
        self.poll()
        self.feeds[NVDA] = [story(f"old{i}", NOON - i, urgency=1) for i in range(20)]
        self.poll(after=60)
        self.assertEqual(self.sent, [])

    def test_a_new_symbol_brings_history_not_news(self):
        self.poll()
        self.watch(NVDA, TSLA)
        self.feeds[TSLA] = [
            story("last week", NOON - 7 * 86400, urgency=1, symbol=TSLA)
        ]
        self.poll(after=60)
        self.assertEqual(self.sent, [])

    def test_a_story_that_reaches_the_feed_late_still_counts(self):
        self.poll()
        self.feeds[NVDA] = [story("late", NOON - 8 * 60, urgency=1)]
        self.poll(after=301)
        self.assertEqual(self.sent, ["late"])

    def test_a_night_of_news_is_three_notifications(self):
        self.poll()
        self.feeds[NVDA] = [
            story(f"n{i}", NOON + 3600 * i, urgency=1) for i in range(9)
        ]
        self.poll(after=10 * 3600)
        self.assertEqual(self.sent, ["n6", "n7", "n8"])

    def test_reading_the_news_in_a_terminal_does_not_silence_the_bar(self):
        self.poll()
        self.feeds[NVDA] = [story("broke", NOON + 200, urgency=1)]
        self.now += 301
        self.run_cli("news")
        self.run_cli("positions")
        self.poll(after=5)
        self.assertEqual(self.sent, ["broke"])

    def test_notifications_turned_back_on_start_from_now(self):
        self.poll("--json")
        self.feeds[NVDA] = [story("while off", NOON + 200, urgency=1)]
        self.poll("--json", after=301)
        self.assertEqual(self.sent, [])
        self.poll(after=301)
        self.assertEqual(self.sent, [])

    def test_state_is_written_only_when_there_is_something_to_remember(self):
        self.poll()
        state = omatrade.STATE_DIR / "state.json"
        before = state.stat().st_ino, state.read_text()
        self.poll(after=60)
        self.assertEqual((state.stat().st_ino, state.read_text()), before)

    def test_state_from_an_earlier_version_or_broken_by_hand(self):
        for left in (
            '{"seenNews": ["x"], "questflow": {"connected": true}}',
            '{"news": 7}',
            '{"news": {"at": 1}}',
            "[]",
            "{",
        ):
            with self.subTest(state=left):
                omatrade.private_write(omatrade.STATE_DIR / "state.json", left)
                self.feeds[NVDA] = [story("old", NOON - 60, urgency=1)]
                self.poll(after=301)
                self.assertEqual(self.sent, [])
                self.assertNotIn("seenNews", omatrade.load_state())
        self.assertFalse(omatrade.load_state().get("questflow"))


class Notification(unittest.TestCase):
    def test_a_headline_is_text_whatever_is_in_it(self):
        item = {
            "symbols": [],
            "source": "--icon=/etc/passwd",
            "title": "AT&T <b>up</b>",
            "url": "file:///etc/passwd",
        }
        with (
            mock.patch("shutil.which", return_value="/usr/bin/notify-send"),
            mock.patch.object(subprocess, "Popen") as popen,
        ):
            omatrade.send_notification(item)
        args, env = popen.call_args.args[0], popen.call_args.kwargs["env"]
        self.assertEqual(
            args[-3:], ["--", "--icon=/etc/passwd", "AT&amp;T &lt;b&gt;up&lt;/b&gt;"]
        )
        self.assertEqual(env["OMATRADE_URL"], "https://www.tradingview.com/news/")


    def test_a_story_can_always_be_handed_to_another_program(self):
        for fields in (
            {"title": "a\0b"},
            {"title": "half a pair \ud83d"},
            {"title": "\x1b[31mred\x07"},
            {"source": "a\0b"},
            {"source": "", "provider": "\udc00"},
            {"relatedSymbols": [{"symbol": "X:\0"}, {"symbol": "X:\ud800"}]},
            {"storyPath": "/news/" + "x" * 200_000},
            {"storyPath": "/news/a\0b"},
            {"storyPath": "/news/\ud800"},
        ):
            with self.subTest(fields=ascii(fields)[:60]):
                kept = omatrade.read_story(story("s", NOON, **fields))
                for text in (kept["title"], kept["source"], kept["url"], *kept["related"]):
                    self.assertTrue(text.isprintable(), ascii(text[:60]))
                    self.assertLessEqual(len(text), 2000)

    def test_one_that_cannot_be_sent_does_not_end_the_poll(self):
        item = {"symbols": [], "source": "Reuters", "title": "Up", "url": ""}
        for failure in (OSError("no more processes"), ValueError("embedded null byte")):
            with (
                self.subTest(failure=failure),
                mock.patch("shutil.which", return_value="/usr/bin/notify-send"),
                mock.patch.object(subprocess, "Popen", side_effect=failure),
            ):
                omatrade.send_notification(item)


class Edits(Desktop):
    def test_the_bar_gets_its_edit_written_and_nothing_else(self):
        for args in (
            ("tv", "add", "--", TSLA),
            ("tv", "move", f"--after={NVDA}", "--", TSLA),
            ("tv", "remove", "--", NVDA),
            ("login",),
            ("logout",),
        ):
            with self.subTest(edit=args):
                self.assertEqual(self.run_cli("--from-bar", *args), "")
                self.assertEqual((self.asked, self.pokes), ([], []))
        self.assertEqual(omatrade.tv_symbols(), [TSLA])

    def test_an_edit_from_a_terminal_tells_the_bar_and_shows_the_list(self):
        self.quotes = {"data": [quote(TSLA, 400.0)]}
        self.assertIn("400.00", self.run_cli("tv", "add", "--", TSLA))
        self.assertEqual((self.asked, len(self.pokes)), (["quotes"], 1))

    def test_positions_and_news_fetch_only_their_own(self):
        self.run_cli("positions", "--json")
        self.assertEqual(self.asked, [])
        self.run_cli("news", "--json")
        self.assertEqual(self.asked, [NVDA])

    def test_a_failed_write_leaves_the_list_and_no_litter(self):
        before = omatrade.TV_WATCHLIST.read_text()
        with (
            mock.patch.object(
                omatrade.Path, "replace", side_effect=OSError("disk full")
            ),
            self.assertRaises(OSError),
        ):
            omatrade.tv_add(TSLA)
        self.assertEqual(omatrade.TV_WATCHLIST.read_text(), before)
        self.assertEqual(
            [f.name for f in omatrade.CONFIG_DIR.iterdir()], ["tradingview.txt"]
        )


class Theme(unittest.TestCase):
    def test_colours_written_another_way_fall_back(self):
        for written in ("#fff", "rgb(1, 2, 3)", "", "red"):
            with (
                self.subTest(colour=written),
                mock.patch.object(
                    omatrade.Path,
                    "read_text",
                    return_value=f'green = "{written}"\ncolor2 = "#50fa7b"\nbackground = "#101010"',
                ),
            ):
                self.assertEqual(omatrade.theme_colors()["up"], "#50fa7b")


if __name__ == "__main__":
    unittest.main()
