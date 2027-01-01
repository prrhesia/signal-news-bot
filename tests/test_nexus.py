import asyncio
import base64
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.test_utils import TestClient, TestServer
from bs4 import BeautifulSoup

from newsbot.config import Config
from newsbot.feeds import inline_media, video_candidates
from newsbot.media import MAX_VIDEO_BYTES
from newsbot.nexus import Hub
from newsbot.signal import SignalNotSent
from newsbot.store import Store
from newsbot.web import create_app

A, B, C = (base64.b64encode(bytes([n]) * 32).decode() for n in range(3))


class Nexus(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cfg = Config(root / "config.json")
        self.model = dict(name="demo", provider="groq", model="free", daily_requests=10, key="fixture")
        self.cfg.update(group_id=A, signal_account="+12025550123", focus="transport", models=[self.model])
        self.store = Store(root / "news.db")
        self.store.add_feed("https://example.org/rss", "test")
        self.hub = Hub(self.cfg, self.store, None, None)
        self.hub.register(dict(label="Second", destination=B, feeds=True, editorial=True))
        self.one, self.two = self.hub.groups.values()
        self.scheduler = self.hub.scheduler
        self.addCleanup(lambda: [e.store.close() for e in self.hub.groups.values()])
        self.user = str(uuid.uuid4())

    def message(self, body, group=None):
        msg = {"message": body}
        if group:
            msg["groupInfo"] = {"groupId": group}
        return {
            "account": "+12025550123",
            "envelope": {"sourceUuid": self.user, "timestamp": int(time.time() * 1000), "dataMessage": msg},
        }

    async def test_group_routing(self):
        for e in (self.one, self.two):
            e.inbox = asyncio.Queue()
        await self.hub.route(self.message("/pause", C))
        await self.hub.route(self.message("/pause", B))
        self.assertTrue(self.two.inbox.empty())
        self.two.config.update(members=True)
        await self.hub.route(self.message("/limit 8", B))
        self.assertTrue(self.one.inbox.empty())
        with patch.object(self.two.signal, "send", AsyncMock()) as send:
            await self.two.signal.handle(self.two.inbox.get_nowait()[0], self.two.command)
            send.assert_awaited_once()
        self.assertEqual(self.two.config.data["max_posts_per_hour"], 8)
        self.assertNotEqual(self.cfg.data["max_posts_per_hour"], 8)
        self.assertEqual(Config(self.cfg.path).data["profiles"]["G2"]["max_posts_per_hour"], 8)
        self.assertNotIn("models", self.cfg.data["profiles"]["G2"])
        self.assertTrue(self.two.config.data["paused"])
        self.assertEqual(self.two.config.data["mode"], "preview")
        self.assertEqual(self.two.store.one("SELECT initialized FROM feeds")["initialized"], 0)
        self.two.config.update(enabled=False)
        with self.assertRaises(SignalNotSent):
            await self.two.signal.send("blocked")

    async def test_pairing_and_revocation(self):
        self.hub.direct = asyncio.Queue()
        self.hub.manage(dict(op="pair"))
        token = self.hub.pair[0]
        await self.hub.route(self.message("/pair " + token, A))
        self.assertIsNone(self.hub.pair[2])
        await self.hub.route(self.message("/pair " + token))
        self.assertFalse(self.hub.authorized(self.user))
        self.hub.manage(dict(op="approve", attempt=token))
        event = self.message("/group G2 mode live")
        await self.hub.route(event)
        with patch.object(self.hub.signal, "rpc", AsyncMock()) as send:
            await self.hub.dm(*self.hub.direct.get_nowait())
            self.assertEqual(send.await_args.args[1]["recipient"], [self.user])
        self.assertEqual(self.two.config.data["mode"], "preview")
        self.assertTrue(self.hub.pending)
        self.hub.manage(dict(op="revoke"))
        self.assertFalse(self.hub.authorized(self.user))
        self.assertFalse(self.hub.pending)

    async def test_scheduler(self):
        self.two.config.update(paused=False)
        s = self.scheduler
        s.priority("borrowing off")
        for i in range(5):
            self.assertTrue(s.reserve("G1", self.model, "analysis", 3))
        self.assertFalse(s.reserve("G1", self.model, "fallback", 1))
        self.assertIn("75.00%", s.priority("weights G1=3 G2=1"))
        self.assertTrue(s.reserve("G2", self.model, "recap", 0))
        self.assertEqual(self.store.usage("demo")["requests"], 6)
        s.cool("groq", time.time() + 60)
        self.assertFalse(s.available("G2", self.model))
        self.assertFalse(s.available("G1", self.model))
        self.assertIn("5 calls", type(s)(self.hub).usage("G1"))

    async def test_shared_fetch(self):
        fetch = AsyncMock(return_value="parsed")
        results = await asyncio.gather(*(self.hub.shared.fetch("k", fetch, "url", {}) for i in range(3)))
        self.assertEqual(results, ["parsed"] * 3)
        fetch.assert_awaited_once()

    async def test_dashboard(self):
        app = create_app(self.cfg, self.store, self.one.pool, self.hub.signal, self.one, self.hub)
        async with TestClient(TestServer(app)) as client:
            headers = {"Authorization": aiohttp.encode_basic_auth("admin", self.cfg.data["dashboard_password"])}
            with patch.object(self.hub.signal, "rpc", AsyncMock(return_value=[])):
                for path, word in [
                    ("/groups", "Second"),
                    ("/G2/?page=settings", "/G2/settings"),
                    ("/G2/export", "example.org"),
                ]:
                    r = await client.get(path, headers=headers)
                    self.assertEqual(r.status, 200)
                    self.assertIn(word, await r.text())
            r = await client.post("/manage", headers=headers, data=dict(op="global"))
            self.assertEqual(r.status, 403)
            r = await client.post(
                "/G2/settings",
                headers=headers,
                data=dict(
                    csrf=self.cfg.data["csrf"],
                    group_id=B,
                    signal_account="+12025550123",
                    focus="local",
                    exclude="",
                    preferred_model="auto",
                    mode="preview",
                    threshold=80,
                    max_posts_per_hour=10,
                    max_age_hours=6,
                ),
                allow_redirects=False,
            )
            self.assertEqual(r.status, 303)
            self.assertEqual(r.headers["Location"], "/G2/?page=settings")
            self.assertEqual(self.cfg.data["focus"], "transport")

    def test_nitter(self):
        url = "https://example.org/user/status/123"
        html = BeautifulSoup(
            '<a href="/user/status/123">Video</a><blockquote><a href="/wrong.mp4">Video</a></blockquote>', "html.parser"
        )
        _, clips, page, _ = inline_media(html, url, "https://example.org/user/rss")
        self.assertEqual(page, url)
        self.assertFalse(clips)
        self.assertEqual(MAX_VIDEO_BYTES, 10_000_000)
        self.assertFalse(video_candidates({"media_content": [dict(url="/big.mp4", filesize="10000001")]}, url))

    async def test_competing_groups_and_separate_provider_budgets(self):
        self.two.config.update(paused=False)
        s = self.scheduler
        s.priority("rank G2 G1")
        order = []

        async def run(key):
            await s.enter(key)
            try:
                order.append(key)
                self.assertTrue(s.reserve(key, self.model, "analysis", 1))
            finally:
                s.lock.release()

        await asyncio.wait_for(asyncio.gather(run("G1"), run("G2")), 2)
        self.assertEqual(order, ["G2", "G1"])
        other = dict(self.model, name="other", provider="gemini")
        self.cfg.update(models=[self.model, other])
        s.cool("groq", time.time() + 600)
        self.assertTrue(s.reserve("G1", other, "fallback", 2))
        self.assertFalse(s.reserve("G1", self.model, "analysis", 1))
        self.assertIn("gemini", s.usage("G1"))
        self.assertNotIn("gemini", s.usage("G2"))

    async def test_admin_replay_and_wrong_account(self):
        self.hub.direct = asyncio.Queue()
        self.cfg.update(dm=True, admin=self.user)
        event = self.message("/pause all")
        for message in (dict(event, account="foreign"), self.message("/pause all", C), self.message("/pause all", A)):
            await self.hub.route(message)
        self.assertTrue(self.hub.direct.empty())
        await self.hub.route(event)
        self.hub.last_dm = -1
        await self.hub.route(event)
        self.assertEqual(self.hub.direct.qsize(), 1)
        self.hub.manage(dict(op="disable"))
        await self.hub.dm(*self.hub.direct.get_nowait())
        self.assertFalse(self.hub.paused())

    async def test_archive_cannot_recycle_destination_or_data(self):
        self.hub.manage(dict(op="profile", gid="G2", label="Second", remove="G2"))
        with self.assertRaises(ValueError):
            self.hub.register(dict(destination=B, label="Again"))
        self.assertEqual(self.hub.register(dict(destination=C, label="Third")), "G3")
        self.assertFalse(self.hub.groups["G3"].store.rows("SELECT * FROM feeds"))
        self.assertTrue(self.two.disabled())

    async def test_active_storymute_uses_named_topic(self):
        from newsbot.storymute import muted_story

        self.cfg.update(story_mute=True)
        self.store.execute(
            "INSERT INTO story_mutes VALUES(1,?,?,?,?,?)",
            (A, self.one.scope[1], "Westport harbor dredging sparks council debate", "", time.time() + 60),
        )
        item = dict(id=2, title="Cost of Westport harbor dredging dominates meeting", published=time.time())
        self.assertTrue(muted_story(self.one, item, ""))
        self.assertFalse(muted_story(self.one, dict(item, title=item["title"].replace("Westport", "Eastport")), ""))
        self.two.config.update(story_mute=True)
        self.assertFalse(muted_story(self.two, item, ""))
        await self.one.command("/storymute remove 1")
        self.assertFalse(muted_story(self.one, item, ""))

    async def test_one_download_independent_queues_and_first_baseline(self):
        import feedparser

        parsed = feedparser.parse(
            '<rss version="2.0"><channel><item><title>Public news</title><link>https://example.org/item</link></item></channel></rss>'
        )
        self.store.execute("UPDATE feeds SET initialized=1")

        async def fetch(*args):
            await asyncio.sleep(0)
            return parsed, {}, "https://example.org/rss", b"sample"

        download = AsyncMock(side_effect=fetch)
        for e in (self.one, self.two):
            e.feeds.download = download
        await asyncio.gather(*(e.feeds.poll(e.store.one("SELECT * FROM feeds")) for e in (self.one, self.two)))
        download.assert_awaited_once()
        self.assertEqual(self.store.one("SELECT status FROM items")["status"], "queued")
        self.assertEqual(self.two.store.one("SELECT status FROM items")["status"], "baseline")

    async def test_global_pause_preserves_individual_pauses(self):
        await self.hub.admin("/pause all")
        self.assertFalse(self.scheduler.available("G1", self.model))
        await self.hub.admin("/resume all")
        self.assertFalse(self.cfg.data["paused"])
        self.assertTrue(self.two.config.data["paused"])

    async def test_unchanged_rss_body_parsed_once(self):
        from newsbot import feeds, native

        url = "https://example.org/rss"
        raw = b'<rss version="2.0"><channel><item><title>Report</title><link>https://example.org/post</link></item></channel></rss>'
        with (
            patch.object(feeds, "fetch_public", AsyncMock(return_value=(200, raw, {}, url))),
            patch.object(feeds, "native_feed", wraps=feeds.native_feed) as native_parse,
            patch.object(feeds.feedparser, "parse", wraps=feeds.feedparser.parse) as parse,
        ):
            for i in range(3):
                await self.one.feeds.poll(self.store.one("SELECT * FROM feeds"))
            target = native_parse if native.SERVICE.is_file() else parse
            other = parse if native.SERVICE.is_file() else native_parse
            self.assertEqual(target.call_count, 1)
            if native.SERVICE.is_file():
                self.assertEqual(other.call_count, 0)
            self.assertEqual(self.store.one("SELECT failures FROM feeds")["failures"], 0)
            await self.two.feeds.poll(self.two.store.one("SELECT * FROM feeds"))
            self.assertEqual(target.call_count, 2)
