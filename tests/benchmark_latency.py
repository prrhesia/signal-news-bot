"""Measure idle worker pickup, excluding feed polling and network latency.

Run this same driver against each checkout via PYTHONPATH. Inject a feed at
several offsets after the workers start so an individual poll boundary isn't
mistaken for the typical delay. The provider and Signal never use the network.
"""
import asyncio
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import feedparser

from newsbot.config import Config
from newsbot.engine import Engine
from newsbot.feeds import FeedWorker
from newsbot.store import Store
from newsbot.version import VERSION
from test_bot import decision


async def measure(offset):
    with tempfile.TemporaryDirectory() as folder:
        config = Config(Path(folder) / "config.json")
        config.update(focus="Infrastructure", group_id="fixture", mode="live")
        store = Store(Path(folder) / "news.db")
        store.add_feed("https://example.org/rss", "Fixture")
        store.execute("UPDATE feeds SET initialized=1")
        feed = store.one("SELECT * FROM feeds")
        parsed = feedparser.parse("""<rss version="2.0"><channel><item>
            <title>Westport closes the coastal highway</title>
            <link>https://example.org/road</link></item></channel></rss>""")
        worker = FeedWorker(store, config, None)
        sent = asyncio.Event()
        async def send(message):
            sent.set()
            return {"timestamp": int(time.time() * 1000)}
        signal = SimpleNamespace(connected=True, send=AsyncMock(side_effect=send))
        pool = SimpleNamespace(analyze=AsyncMock(return_value=("groq-20b", [decision(1, text="Highway closed.")])),
                               last_success={}, footer=lambda *a, **kw: "", local_remaining=lambda m: 10)
        engine = Engine(store, config, pool, signal, worker)
        tasks = [asyncio.create_task(loop()) for loop in (engine._analysis_loop, engine._delivery_loop)]
        try:
            await asyncio.sleep(offset)
            start = time.monotonic()
            with store.db:
                worker.ingest(feed, parsed, {}, time.time(), feed["url"])
            await asyncio.wait_for(sent.wait(), 17)
            elapsed = time.monotonic() - start
            assert store.one("SELECT status FROM items")["status"] == "sent"
            pool.analyze.assert_awaited_once()
            signal.send.assert_awaited_once()
            print(f"{VERSION} offset={offset}s ingest_to_mock_send={elapsed:.3f}s", flush=True)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            store.close()


if __name__ == "__main__":
    asyncio.run(measure(float(sys.argv[1]) if len(sys.argv) > 1 else 5))
