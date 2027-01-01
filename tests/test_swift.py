import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from newsbot.ai import PoolUnavailable
from newsbot.editorial import latest_posts, matches_story, recent_stories, terms
from newsbot.feeds import item_videos
from newsbot.interactions import process_expansion
from newsbot.storymute import muted_story
from test_bot import decision
from test_release_105 import NOW, SignalFixture
from test_release_107 import FeedTransport, Response, mp4


INCIDENTS = (
    ("Major Outage Hits Northstar Music and Store",
     "Northstar Music and Store down for thousands of users",
     "Northstar Music and Store back online after major outage"),
    ("Northstar confirms widespread outage hitting Music, Store and TV services",
     "Global service disruption takes Northstar Store and Music offline",
     "Northstar restores Music and Store after five-hour outage"),
    ("Pine Financial Group cyber incident locks millions out of retirement accounts for nine days",
     "Pine Financial Group reports cyberattack leaving thousands without access to retirement savings",
     "Pine Financial Group restores access to retirement accounts after cyberattack"),
    ("Skywing reports a data leak involving over 500,000 passengers across airlines",
     "Skywing and Jetvale hit by cyber breach exposing personal data across the airline industry",
     "Skywing faces a lawsuit over the airline data breach"),
)


class Swift(SignalFixture, unittest.IsolatedAsyncioTestCase):
    async def test_mute_handles_permuted_airlines_without_hiding_new_result(self):
        self.config.update(story_mute=True)
        first, _, update = INCIDENTS[-1]
        prior = self.posted(first)
        await self.react("reader", prior["signal_timestamp"], "❌")
        for title, expected in (
            ("Jetvale and Skywing hit by personal data breach across the airline industry", True),
            ("Jetvale and Westport hit by personal data breach across the airline industry", False),
            ("Skywing reports another data leak involving 800,000 passengers across airlines", False),
            (update, False),
        ):
            row = self.add_item(title=title)
            self.assertEqual(bool(muted_story(self.engine, row, "")), expected, title)

    async def test_incident_rewrites_both_orders_and_controls(self):
        for first, second, update in INCIDENTS:
            for earlier, later in ((first, second), (second, first)):
                prior = [(dict(id=1, title=earlier, summary=earlier, published=NOW), terms(earlier), terms(earlier))]
                for title, expected in ((later, True), (update, False),
                                        (later.replace(next(n for n in ("Northstar", "Pine", "Skywing") if n in first),
                                                       "Riverbend"), False)):
                    with self.subTest(earlier=earlier, title=title):
                        item = dict(id=2, title=title, published=NOW + 300)
                        for before in (True, False):
                            self.assertEqual(bool(matches_story(item, "" if before else title, prior, [],
                                                                before_ai=before)), expected)

    async def test_partial_receipt_recapped_and_supplied_unknown_excluded(self):
        old, rewrite, update = INCIDENTS[-1]
        row = self.posted(old, status="uncertain")
        self.posted("No receipt", status="uncertain", signal_timestamp="")
        self.posted("Foreign receipt", status="uncertain", rules='{"group_id":"elsewhere"}')
        with patch.object(self.pool, "recap", side_effect=PoolUnavailable):
            recap = await self.command("/summary")
        self.assertIn("Skywing", recap)
        self.assertNotIn("receipt", recap)
        self.assertEqual([s[0]["id"] for s in latest_posts(recent_stories(self.store, self.config.data))], [row["id"]])
        copy = self.add_item(title=rewrite)
        change = self.add_item(title=update)
        self.store.execute("UPDATE items SET description=''")
        with patch.object(self.pool, "analyze", return_value=("groq-20b", [decision(change["id"], text=update)])) as ai:
            await self.engine.process()
        self.assertEqual([i["id"] for i in ai.call_args.args[0]], [change["id"]])
        self.assertEqual(self.get(copy)["status"], "skipped")
        self.assertEqual(self.get(change)["status"], "outbox")
        self.assertEqual(self.get(row)["status"], "uncertain")

    async def test_slot_rolls_and_holds_ai_without_losing_delivery(self):
        self.config.update(max_posts_per_hour=2)
        self.posted("First", age=3570)
        self.posted("Second", age=60)
        row = self.add_item()
        with patch.object(self.pool, "analyze", return_value=("groq-20b", [decision(row["id"])])) as ai:
            await self.engine.process()
            ai.assert_not_awaited()
            self.assertIn("Next slot in 30s", await self.command("/queue"))
            self.clock.return_value += 30
            await self.engine.process()
            ai.assert_awaited_once()
        with patch.object(self.signal, "send", return_value={"timestamp": (NOW + 30) * 1000}):
            await self.engine.deliver()
        self.assertEqual(self.engine.hour_count(), 2)
        self.assertIn("Next slot in 3,510s", await self.command("/queue"))

    async def test_queue_expiry_not_publication_age_or_direct_delivery(self):
        self.assertIn("⚠", await self.command("/queueage 0m"))
        self.assertIn("15m", await self.command("/queueage 15m"))
        row = self.add_item()
        ready = self.add_item("outbox", "Already reviewed")
        self.store.update_item(ready["id"], rules=self.config.rules_key())
        self.clock.return_value += 900
        fresh = self.add_item(title="Freshly discovered")
        self.store.execute("UPDATE items SET published=? WHERE id=?", (NOW-1800, fresh["id"]))
        with patch.object(self.pool, "analyze", side_effect=PoolUnavailable("busy")) as ai:
            await self.engine.process()
        self.assertEqual([i["id"] for i in ai.call_args.args[0]], [fresh["id"]])
        self.assertEqual(self.get(row)["status"], "expired")
        self.assertEqual(self.get(ready)["status"], "outbox")
        self.assertIn("Oldest", await self.command("/queue"))

    async def test_fallback_budget_and_repeated_timeout(self):
        self.config.update(models=[dict(name=f"test{n}", provider="groq", model=f"model{n}", key="fixture")
                                   for n in range(5)])
        row = self.add_item()
        delays = []
        with patch.object(self.session, "post", side_effect=TimeoutError) as post:
            for attempt in range(2):
                with self.assertRaises(PoolUnavailable):
                    await self.pool.analyze([row], [])
                self.assertEqual(post.call_count, 2 * (attempt + 1))
                delays.append(self.store.model_state("test0")["until"] - self.clock.return_value)
                self.clock.return_value += 600
        self.assertGreater(delays[1], delays[0])

    async def test_exhausted_bucket_reset_outlasts_retry_after(self):
        self.config.update(models=[dict(name="test", provider="groq", model="fixture", key="fixture")])
        row = self.add_item()
        limited = Response(status=429, **{"retry-after": "90", "x-ratelimit-remaining-requests": "0",
                                         "x-ratelimit-reset-requests": "1h"})
        with patch.object(self.session, "post") as post:
            post.return_value.__aenter__.return_value = limited
            with self.assertRaises(PoolUnavailable):
                await self.pool.analyze([row], [])
            self.clock.return_value += 3599
            self.assertFalse(list(self.pool.ready_candidates()))
            self.clock.return_value += 1
            self.assertTrue(list(self.pool.ready_candidates()))
            post.assert_called_once()

    async def test_expired_in_flight_review_cannot_send_and_manual_retry_gets_fresh_wait(self):
        self.config.update(queue_minutes=1)
        row = self.add_item()
        async def slow(items, recent):
            self.clock.return_value += 61
            return "groq-20b", [decision(row["id"])]
        with patch.object(self.pool, "analyze", slow):
            await self.engine.process()
        self.assertEqual(self.get(row)["status"], "expired")
        self.store.update_item(row["id"], status="queued")
        with patch.object(self.pool, "analyze", return_value=("groq-20b", [decision(row["id"])])):
            await self.engine.process()
        self.assertEqual(self.get(row)["status"], "outbox")

    async def test_live_outbox_uses_available_slots_but_preview_can_review(self):
        self.config.update(max_posts_per_hour=1)
        self.store.execute("UPDATE feeds SET instant=1 WHERE id=1")
        self.posted("Coastal fog warning", status="outbox", route="instant", sent_at=0, signal_timestamp="")
        row = self.add_item()
        with patch.object(self.pool, "analyze", return_value=("groq-20b", [decision(row["id"])])) as ai:
            await self.engine.process()
            ai.assert_not_awaited()
            self.assertIn("ready posts", await self.command("/queue"))
            self.config.update(mode="preview")
            await self.engine.process()
            self.assertEqual(self.get(row)["status"], "preview")

    async def test_both_lenses_and_cancel_before_send(self):
        self.config.update(web_expand=True, tavily_key="fixture")
        self.engine.search = AsyncMock()
        row = self.posted("New ferry terminal opens in Westport")
        self.store.execute("UPDATE items SET description=''")
        await self.react("reader", row["signal_timestamp"], "🔍")
        self.assertEqual(self.engine.expansions.qsize(), 1)
        job = self.engine.expansions.get_nowait()
        self.config.update(paused=True)
        await process_expansion(self.engine, *job)
        self.engine.search.search.assert_not_awaited()
        self.config.update(paused=False)
        await self.react("reader2", row["signal_timestamp"], "🔎")
        self.assertEqual(self.engine.expansions.qsize(), 1)

    async def test_video_discovery_and_counts(self):
        await self.command(f"/feed instant {self.feed['id']} on")
        await self.command("/videos on")
        self.ingest(("first", "Earlier bulletin", ""))
        self.ingest(("movie", "Harbor opening", '<media:content medium="video" url="https://example.com/stream"/>'))
        row = self.store.one("SELECT * FROM items WHERE guid='movie'")
        self.assertEqual(item_videos(row)[0], ["https://example.com/stream"])
        self.worker.session = FeedTransport({"https://example.com/stream": Response(mp4())})
        with patch.object(self.signal, "rpc", return_value={"timestamp": NOW * 1000}):
            await self.engine.deliver()
        self.assertTrue(json.loads(self.get(row)["media_result"])["video_attached"])
        self.assertIn("Confirmed: 1", await self.command("/videos"))

    async def test_new_feed_item_wakes_analysis_and_delivery(self):
        self.ingest(("first", "Earlier bulletin", ""))
        delivered = asyncio.Event()
        async def analyze(items, recent):
            return "groq-20b", [decision(items[0]["id"])]
        async def send(*args):
            delivered.set()
            return {"timestamp": NOW * 1000}
        with patch.object(self.pool, "analyze", analyze), patch.object(self.signal, "send", send):
            tasks = [asyncio.create_task(loop()) for loop in (self.engine._analysis_loop, self.engine._delivery_loop)]
            try:
                await asyncio.sleep(.05)
                self.ingest(("new", "Weather alert", ""))
                await asyncio.wait_for(delivered.wait(), 2)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
