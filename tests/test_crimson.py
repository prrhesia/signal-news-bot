import asyncio
import json
import random
import subprocess
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import feedparser

from newsbot import crimson
from newsbot.ai import ModelPool, PoolUnavailable
from newsbot.config import validate_models
from newsbot.editorial import story_ranks, terms
from newsbot.engine import Engine
from newsbot.feeds import FeedWorker, parse_download, simple_rss
from test_bot import Base, decision


class Crimson(Base, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup_data()
        self.addCleanup(self.cleanup_data)
        self.pool = ModelPool(self.store, self.config, None)
        self.worker = FeedWorker(self.store, self.config, None)
        self.engine = Engine(self.store, self.config, self.pool, SimpleNamespace(connected=False), self.worker)

    async def test_priority_is_local_bounded_and_reversible(self):
        self.store.add_feed("https://example.net/rss", "Research")
        first = self.add_item(title="Older release")
        later = self.add_item(title="Newer release")
        self.store.execute("UPDATE items SET feed_id=2,published=published+1 WHERE id=?", (later["id"],))
        now = time.time()
        self.assertEqual(self.store.review_batch(1, now)[0]["id"], later["id"])
        before = self.config.rules_key()
        self.assertIn("📡", await self.engine.command("/watch 1 on"))
        self.assertEqual(self.store.review_batch(1, now)[0]["id"], first["id"])
        self.assertEqual(self.config.rules_key(), before)
        self.assertIn("📡", await self.engine.command("/feeds"))
        self.store.execute("UPDATE items SET discovered=? WHERE id=?", (now-125, later["id"]))
        self.assertEqual(self.store.review_batch(1, now)[0]["id"], later["id"])
        await self.engine.command("/watch 1 off")
        self.assertEqual(self.store.one("SELECT priority,interval,instant FROM feeds WHERE id=1"),
                         dict(priority=0, interval=180, instant=0))
        for command in ["/watch", "/watch 1 maybe", "/watch -1", "/watch 1 on now", "/watch ２ on"]:
            self.assertIn("Use /watch", await self.engine.command(command))

    async def test_watch_preserves_backoff_and_does_not_bypass_focus(self):
        until = time.time()+900
        self.store.execute("UPDATE feeds SET next_poll=?, failures=2,error='HTTP 429'", (until,))
        self.assertIn("backoff", await self.engine.command("/watch 1 on"))
        self.assertEqual(self.store.one("SELECT next_poll FROM feeds")["next_poll"], until)
        item = self.add_item()
        self.pool.analyze = AsyncMock(return_value=("mock", [decision(item["id"], on_focus=False, importance=100)]))
        await self.engine.process()
        self.assertIn("1 marked off-focus", await self.engine.command("/watch 1"))
        self.assertEqual(self.store.one("SELECT status FROM items")["status"], "skipped")
        self.store.remove_feed(1)
        self.assertEqual(self.store.one("SELECT priority FROM feeds")["priority"], 0)

    async def test_watch_poll_and_release_without_rewriting_interval(self):
        await self.engine.command("/watch 1 on")
        with patch.object(self.worker, "download", AsyncMock(return_value=(None, {}, "", None))):
            for expected in (60, 180):
                await self.worker.poll(self.feed)
                self.assertEqual(self.store.one("SELECT next_poll-checked AS delta FROM feeds")["delta"], expected)
                await self.engine.command("/watch 1 off")

    async def test_anonymous_kilo_never_reuses_key(self):
        for provider, model, key, host in [
            ("tokenrouter", "deepseek/deepseek-v4.1-flash-1214-free", "fixture", "api.tokenrouter.com"),
            ("kilo", "example/demo:free", "", "ai-gateway.kilo.ai")]:
            self.config.update(models=[dict(name="pilot", provider=provider, model=model, key=key, daily_requests=4)])
            item = self.add_item(title=provider)
            reply = AsyncMock(status=200, headers={})
            reply.__aenter__.return_value = reply
            data = {"choices":[{"message":{"content":json.dumps({"decisions":[decision(item["id"])]})}}]}
            with patch("newsbot.ai.read_json", AsyncMock(return_value=data)), patch.object(self.pool, "session") as session:
                session.post.return_value = reply
                await self.pool.analyze([item], [])
                args, request = session.post.call_args
                self.assertEqual(args[0], "https://" + host + ("/api" if provider == "kilo" else "") + "/v1/chat/completions")
                self.assertEqual(request["headers"], {"Authorization":"Bearer fixture"} if key else {})
                self.assertFalse(request["allow_redirects"])
                self.assertEqual(request["json"]["model"], model)

    def test_disallow_nonfree_and_ambiguous_routes(self):
        for provider, model, key in [("kilo", "vendor/paid", ""), ("kilo", "demo/name:free", "fixture"),
                                     ("kilo", "NVIDIA/model:free", ""), ("kilo", "auto:free", ""),
                                     ("tokenrouter", "deepseek/deepseek-v4.1-flash-1214", "fixture")]:
            with self.assertRaises(ValueError):
                validate_models([dict(name="pilot", provider=provider, model=model, key=key)])

    async def test_tokenrouter_echo_and_cost_are_rejected_without_logging_response(self):
        key = 'synthetic-"private-example'
        model = "deepseek/deepseek-v4.1-flash-1214-free"
        self.config.update(models=[dict(name="pilot", provider="tokenrouter", model=model, key=key, daily_requests=4)])
        item = self.add_item()
        for usage, actual in [(None, key), ({"cost": 1}, model)]:
            self.store.execute("DELETE FROM model_state")
            reply = AsyncMock(status=200, headers={})
            reply.__aenter__.return_value = reply
            data = {"choices":[{"message":{"content":json.dumps({"decisions":[decision(item["id"])]})}}],
                    "model":actual, "usage":usage}
            with patch("newsbot.ai.read_json", AsyncMock(return_value=data)), patch.object(self.pool, "session") as session:
                session.post.return_value = reply
                with self.assertRaises(PoolUnavailable):
                    await self.pool.analyze([item], [])
                session.post.assert_called_once()
            self.assertNotIn(key, str(self.store.rows("SELECT * FROM model_state")))
            self.assertNotIn(key, str(self.store.rows("SELECT * FROM events")))
        self.assertTrue(self.pool.route_state(self.config.data["models"][0])["blocked"])

    def sample(self):
        rows = []
        for i in range(160):
            title = f"Réseau {i} releases new software for 12345 users" if i % 3 else "Sample unrelated"
            row = dict(id=i+1, title=title, description="New software arrives after extended testing")
            rows.append((row, terms(title), terms("Réseau releases software")))
        return [dict(id=300, title="Réseau releases new software for 12345 users",
                     description="Software arrives after extended testing")], rows

    @unittest.skipUnless(crimson.RANKER.exists(), "source checkout without a built Blood executable")
    def test_native_ranking_and_bounded_input(self):
        items, rows = self.sample()
        scores = crimson.batch_scores(items, rows)
        expected = {m[1]:m[0] for m in story_ranks(items[0], rows)}
        self.assertEqual(scores[300], [expected.get(i+1, 0) for i in range(len(rows))])
        self.assertNotEqual(subprocess.run([str(crimson.RANKER)], input=b"{", capture_output=True, timeout=3).returncode, 0)

    def test_timeout_returns_to_original_ranking(self):
        items, rows = self.sample()
        with patch("newsbot.crimson.RANKER", new=crimson.Path(__file__)), patch("newsbot.crimson.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("rank", 2)) as run:
            self.assertEqual(crimson.batch_scores(items, rows), {})
            self.assertNotIn(b"software", run.call_args.kwargs["input"])
            self.assertEqual(run.call_args.kwargs["env"], {})

    async def test_cold_start_coalesces_and_drains_after_partial_batch(self):
        self.config.update(batch_size=2)
        for n in range(3):
            self.add_item(title=f"Release {n}")
        work = asyncio.Event()

        async def analyze(items, recent):
            if len(items) == 1:
                work.set()
            return "mock", [decision(i["id"], post=False) for i in items]

        self.pool.analyze = analyze
        task = asyncio.create_task(self.engine._analysis_loop())
        try:
            await asyncio.wait_for(work.wait(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM items WHERE status='skipped'")["n"], 3)

    @unittest.skipUnless(crimson.RANKER.exists(), "source checkout without a built Blood executable")
    def test_18000_native_scores_and_top_ten_equal_python(self):
        rng = random.Random(1517)
        words = "launch block award approve 12345 87965 9000 neural testing software 版本 réseau release".split()
        words += [f"sector{n}" for n in range(45)]

        def phrase():
            return " ".join(rng.sample(words, rng.randint(2, 17)))

        def article(index):
            return dict(id=index, title=phrase(), description=phrase())

        rows = [(row, terms(row["title"]), terms(phrase())) for row in map(article, range(600))]
        items = list(map(article, range(600, 630)))
        scores = crimson.batch_scores(items, rows)
        for item in items:
            expected = {m[1]: m[0] for m in story_ranks(item, rows)}
            actual = scores[item["id"]]
            self.assertEqual(actual, [expected.get(i, 0) for i in range(600)])
            self.assertEqual(sorted(((n, i) for i, n in enumerate(actual) if n), reverse=True)[:10],
                             sorted(((n, i) for i, n in expected.items()), reverse=True)[:10])

    async def test_decision_threshold_feedback_and_hard_vetoes(self):
        self.config.update(mode="preview", threshold=75, topic_feedback=True)
        cases = [(70, 4, {}, "skipped"), (71, 4, {}, "preview"), (79, -4, {}, "preview"),
                 (78, -4, {}, "skipped"), (75, 0, {}, "preview")]
        for veto in [dict(post=False), dict(on_focus=False), dict(duplicate=True), dict(excluded=True)]:
            cases.append((100, 4, veto, "skipped"))
        for index, (importance, shift, flags, status) in enumerate(cases):
            with self.subTest(importance=importance, shift=shift, flags=flags):
                item = self.add_item(title=f"Regional infrastructure bulletin {index}")
                result = decision(item["id"], importance=importance, **flags)
                self.pool.analyze = AsyncMock(return_value=("mock", [result]))
                with patch("newsbot.engine.preference_delta", return_value=shift):
                    await self.engine.process()
                saved = self.store.one("SELECT * FROM items WHERE id=?", (item["id"],))
                self.assertEqual(saved["status"], status)
                self.assertEqual(saved["score"], importance)
                self.assertEqual(json.loads(saved["decision"])["preference"], shift)
                self.store.execute("DELETE FROM items")

    def test_plain_rss_matches_full_parser_and_falls_back_for_rich_feeds(self):
        data = (b"<rss version='2.0'><channel><title>News</title><item><guid isPermaLink='false'>a</guid>"
                b"<link>https://example.org/a</link><title>New report</title><description>Details</description>"
                b"<pubDate>Fri, 01 Jan 2021 01:02:03 GMT</pubDate></item></channel></rss>")
        simple = simple_rss(data)
        full = feedparser.parse(data)
        for key, value in simple.entries[0].items():
            self.assertEqual(value, full.entries[0][key])
        self.worker.ingest(self.feed, simple, {}, time.time(), self.feed["url"])
        self.worker.ingest(self.feed, full, {}, time.time(), self.feed["url"])
        self.assertEqual(self.store.rows("SELECT guid,status FROM items"), [dict(guid="a", status="expired")])
        for change in [b"<enclosure url='https://example.org/photo.png' type='image/png'/>",
                       b"<category>AI</category>", b"<title>Extra</title>"]:
            rich = data.replace(b"</item>", change+b"</item>")
            self.assertIsNone(simple_rss(rich))
            self.assertTrue(parse_download(rich).entries)
        for odd in [b"<!DOCTYPE rss>"+data, data.replace(b"Details", b"&lt;img/&gt;"),
                    data.replace(b"Details", "München".encode()), data.replace(b"GMT", b"+0100"),
                    data.replace(b"<item>", b"<item xml:base='https://example.net/'>"), data[:-1]]:
            self.assertIsNone(simple_rss(odd))

    async def test_600_feed_burst_drains_once_each_with_short_expiry(self):
        self.config.update(mode="preview", batch_size=6, queue_minutes=1)
        now = time.time()
        with self.store.db:
            self.store.db.executemany("INSERT INTO feeds(id,url,title,interval,priority) VALUES(?,?,?,180,?)",
                [(i, f"https://example.org/feed/{i}", f"Feed {i}", i % 2) for i in range(2, 601)])
            self.store.db.executemany(
                "INSERT INTO items(feed_id,guid,url,title,description,published,discovered,status) "
                "VALUES(?,?,?,?,?,?,?,'queued')",
                [(i, str(i), f"https://example.org/news/{i}", f"Bulletin {i}", "", now,
                  now - (35 if i == 1 else 0)) for i in range(1, 601)])
        seen = []

        async def analyze(items, recent):
            seen.extend(i["feed_id"] for i in items)
            return "mock", [decision(i["id"], importance=50, post=False) for i in items]

        self.pool.analyze = analyze
        for _ in range(100):
            await self.engine.process()
        self.assertEqual(seen[0], 1)
        self.assertTrue(all(i % 2 for i in seen[1:300]))
        self.assertEqual(sorted(seen), list(range(1, 601)))
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM items WHERE status='skipped'")["n"], 600)

    def test_stale_instant_or_other_group_does_not_reserve_delivery_capacity(self):
        item = self.add_item(state="outbox")
        self.store.execute("UPDATE feeds SET instant=1")
        self.store.update_item(item["id"], route="instant", rules=self.config.rules_key())
        self.assertEqual(self.engine.ready_count(), 1)
        self.store.execute("UPDATE feeds SET instant=0")
        self.assertEqual(self.engine.ready_count(), 0)
        self.store.execute("UPDATE feeds SET instant=1")
        self.store.update_item(item["id"], rules=json.dumps(dict(group_id="another-group")))
        self.assertEqual(self.engine.ready_count(), 0)
