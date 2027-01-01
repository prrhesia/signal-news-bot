"""One explicit inference test, with synthetic input and no Signal message."""

import time
from types import SimpleNamespace

import aiohttp

from .ai import ModelPool, PoolUnavailable
from .config import DEFAULTS
from .custom import provider_bucket
from .scheduler import Scheduler
from .store import Store


class ProbeScheduler(Scheduler):
    def available(self, gid, model, extra=False):
        host = provider_bucket(model)
        cap = max(m.get("daily_requests", 200) for m in self.hub.config.data["models"]
                  if provider_bucket(m) == host and (m.get("enabled", True) or m["name"] == model["name"]))
        used = self.store.one("SELECT coalesce(sum(calls),0) AS n FROM allocations WHERE day=date('now') AND provider=?", (host,))
        return used["n"] < cap and self.store.model_state("@" + host)["until"] <= time.time()

    async def enter(self, gid):
        await self.lock.acquire()


async def probe_custom(config, store, entry):
    alias = entry["name"]
    settings = SimpleNamespace(data=dict(DEFAULTS, models=[dict(entry, enabled=True)], preferred_model=alias,
                                         fallback=False, focus="Public service interruptions", exclude="", mode="preview"))
    pool = ModelPool(store, settings, None)
    pool.gid = "G1"
    pool.scheduler = ProbeScheduler(SimpleNamespace(store=store, config=config))
    sample = dict(id=1, title="SYNTHETIC TEST: rail service interrupted",
                  description="A fictional railway suspended service for two days after a power failure.",
                  published=time.time(), feed_title="LOCAL TEST FIXTURE")
    try:
        await pool.analyze([sample], [])
    except PoolUnavailable:
        error = pool.route_state(entry)["error"] or "Daily cap or cooldown reached."
        return False, f"{alias} · {error}"
    return True, f"✅ {alias} returned a valid decision for one synthetic article. No Signal message sent."


async def check_ai(config, directory, alias):
    entry = next((m for m in config.data["models"] if m["name"] == alias), None)
    if not entry:
        print("Unknown model alias. See the configured aliases in the dashboard.")
        return False
    store = Store(directory / "news.db")
    try:
        if entry["provider"] == "custom":
            passed, result = await probe_custom(config, store, entry)
            print(result)
            return passed
        config = SimpleNamespace(data=dict(config.data, preferred_model=alias, fallback=False, mode="preview"))
        async with aiohttp.ClientSession(trust_env=False) as session:
            pool = ModelPool(store, config, session)
            if not pool.candidates():
                print(alias + ": not enabled/configured (key and, for Cloudflare, account ID are needed).")
                return False
            state = pool.route_state(pool.candidates()[0])
            if state["retired"] or state["blocked"]:
                print(f"{alias}: {state['error']}. Check the model ID in the dashboard.")
                return False
            wait = max(0, int(state["until"] - time.time()))
            if wait:
                print(f"{alias}: cooldown {wait}s. Wait before testing; the check does not bypass rate limits.")
                return False
            item = {"id": 1, "title": "SYNTHETIC TEST: statewide online licensing outage",
                    "description": "Synthetic test data, not actual news: state officials report a widespread outage affecting online driver licensing and vehicle registration. The cause is not yet established.",
                    "published": time.time(), "feed_title": "LOCAL TEST FIXTURE"}
            print(f"Testing {alias} with one synthetic article. This consumes one inference attempt; no Signal message will be sent.")
            try:
                model, decisions = await pool.analyze([item], [])
            except PoolUnavailable:
                print(alias + ": " + (store.model_state(alias)["error"] or "Local daily cap reached; no request was sent."))
                return False
            print(f"PASS: {model} returned a valid structured decision. Selected: {decisions[0]['post']}.")
            print(pool.footer(model))
            print("A valid one-article reply does not yet prove the full news batch/focus will work. Keep preview enabled.")
            return True
    finally:
        store.close()
