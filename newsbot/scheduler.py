import asyncio
import time
from datetime import datetime, timezone
from . import native
from .custom import provider_bucket


class SharedFeeds:
    def __init__(self):
        self.pending = {}
        self.slots = asyncio.Semaphore(6)

    async def fetch(self, key, download, *args):
        async def run():
            async with self.slots:
                return await download(*args)

        if key not in self.pending:
            task = self.pending[key] = asyncio.create_task(run())

            def finish(done):
                self.pending.pop(key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finish)
        return await asyncio.shield(self.pending[key])


class Scheduler:
    def __init__(self, hub):
        self.hub = hub
        self.store = hub.store
        self.waiting = {}
        self.lock = asyncio.Lock()
        self.store.execute("""CREATE TABLE IF NOT EXISTS allocations(
            day TEXT, provider TEXT, gid TEXT, calls INTEGER, articles INTEGER, extras INTEGER,
            PRIMARY KEY(day,provider,gid))""")
        self.store.execute("DELETE FROM allocations WHERE day < date('now','-30 days')")
        providers = {}
        for model in hub.config.data["models"]:
            providers.setdefault(provider_bucket(model), []).append(model["name"])
        for provider, names in providers.items():
            placeholders = ",".join("?" for _ in names)
            self.store.execute(
                f"""INSERT INTO allocations SELECT day,?,'G1',sum(requests),0,sum(recap+expand) FROM usage
                WHERE day=date('now') AND model IN ({placeholders}) AND NOT EXISTS
                (SELECT 1 FROM allocations WHERE day=date('now') AND provider=?) GROUP BY day""",
                (provider, *names, provider),
            )

    def weights(self):
        ids = [g for g, e in self.hub.groups.items() if not e.disabled() and e.scope[0]]
        custom = self.hub.config.data.get("weights", {})
        return {g: custom.get(g, 1) for g in ids}

    def priority(self, arg):
        fields = arg.upper().split()
        config = self.hub.config
        active = self.weights()
        if fields == ["EQUAL"]:
            config.update(weights={}, distribution="equal")
        elif fields and fields[0] in ("RANK", "WEIGHTS"):
            if fields[0] == "RANK":
                values = {g: len(fields) - i for i, g in enumerate(fields[1:], 1)}
            else:
                values = {x.partition("=")[0]: int(x.partition("=")[2]) for x in fields[1:]}
            if (
                set(values) != set(active)
                or len(values) != len(fields) - 1
                or not all(1 <= v <= 10000 for v in values.values())
            ):
                raise ValueError("Supply each enabled group once with a positive weight.")
            config.update(weights=values, distribution=fields[0].lower())
        elif fields in (["BORROWING", "ON"], ["BORROWING", "OFF"]):
            config.update(borrowing=fields[-1] == "ON")
        elif fields:
            raise ValueError("Use equal, rank G1 G2, weights G1=3 G2=1 or borrowing on/off.")
        weights = self.weights()
        return (
            config.data.get("distribution", "equal")
            + " · borrowing "
            + ("on" if config.data.get("borrowing", True) else "off")
            + "\n"
            + "\n".join(f"{g} {100 * w / sum(weights.values()):.2f}%" for g, w in weights.items())
        )

    def cool(self, provider, until):
        self.store.set_model_state("@" + provider, until, "Provider cooldown")

    def usage(self, gid=None):
        rows = self.store.rows(
            """SELECT gid, provider, calls, articles FROM allocations
            WHERE day=date('now') AND (? IS NULL OR gid=?) ORDER BY gid,provider""",
            (gid, gid),
        )
        return (
            "\n".join(
                f"{r['gid']} {r['provider']} · {r['calls']} calls · {r['articles']} article attempts" for r in rows
            )
            or "No calls today"
        )

    def available(self, gid, model, extra=False):
        weights = self.weights()
        if gid not in weights or self.hub.groups[gid].maintenance or self.hub.paused() or self.hub.groups[gid].config.data["paused"]:
            return False
        provider = provider_bucket(model)
        if self.store.model_state("@" + provider)["until"] > time.time():
            return False
        cap = max(
            (
                m.get("daily_requests", 200)
                for m in self.hub.config.data["models"]
                if provider_bucket(m) == provider and m.get("enabled", True)
            ),
            default=0,
        )
        rows = self.store.rows("SELECT * FROM allocations WHERE day=date('now') AND provider=?", (provider,))
        counts = {r["gid"]: r["calls"] for r in rows}
        used = counts.get(gid, 0)
        if sum(counts.values()) >= cap:
            return False
        today = datetime.now(timezone.utc)
        if sum(weights.values()) <= 100000000 and 0 < cap <= 100000:
            request = dict(gid=gid, provider_cap=cap, alias_remaining=1, provider_cooled_down=False,
                           globally_paused=False, group_paused=False, maintenance=False,
                           borrowing=self.hub.config.data.get("borrowing", True), extra=extra,
                           utc_day_ordinal=today.toordinal(), utc_hour=today.hour,
                           weights=[dict(gid=g, weight=w) for g, w in weights.items()],
                           allocations=[dict(gid=r["gid"], calls=r["calls"], extras=r["extras"]) for r in rows])
            allowed = native.worker.call("B", request)
            if type(allowed) is bool:
                return allowed
        total = sum(weights.values())
        shares = {g: cap * w // total for g, w in weights.items()}
        order = list(weights)
        offset = today.toordinal() % len(order)
        order = order[offset:] + order[:offset]
        order.sort(key=lambda g: -(cap * weights[g] % total))
        for g in order[: cap - sum(shares.values())]:
            shares[g] += 1
        if extra and sum(r["extras"] for r in rows if r["gid"] == gid) >= max(1, shares[gid] // 5):
            return False
        if used < shares[gid]:
            return True
        if not self.hub.config.data.get("borrowing", True):
            return False
        reserve = sum(max(0, shares[g] - counts.get(g, 0) - shares[g] * today.hour // 48) for g in weights if g != gid)
        return cap - sum(counts.values()) > reserve

    def reserve(self, gid, model, kind, size):
        extra = kind in ("expand", "recap")
        with self.store.db:
            self.store.db.execute("BEGIN IMMEDIATE")
            if not self.available(gid, model, extra) or self.store.usage(model["name"])["requests"] >= model.get("daily_requests", 200):
                return False
            self.store.db.execute(
                """INSERT INTO allocations VALUES(date('now'),?,?,1,?,?)
                ON CONFLICT(day,provider,gid) DO UPDATE SET calls=calls+1,
                articles=articles+excluded.articles, extras=extras+excluded.extras""",
                (provider_bucket(model), gid, size, int(extra)),
            )
            self.store.count_usage(model["name"], kind=kind)
            return True

    async def enter(self, gid):
        self.waiting[gid] = None
        try:
            await asyncio.sleep(0)
            while True:
                await self.lock.acquire()
                weights = self.weights()
                if len(self.waiting) == 1:
                    return

                def score(g):
                    pool = self.hub.groups[g].pool
                    candidate = next(pool.ready_candidates(), None)
                    if not candidate:
                        return (float("inf"), 0)
                    row = self.store.one(
                        "SELECT calls FROM allocations WHERE day=date('now') AND gid=? AND provider=?",
                        (g, provider_bucket(candidate[0])),
                    )
                    w = weights.get(g, 1)
                    return ((row["calls"] if row else 0) / w, -w)

                try:
                    winner = min(self.waiting, key=score)
                except Exception:
                    self.lock.release()
                    raise
                if gid == winner:
                    return
                self.lock.release()
                await asyncio.sleep(0.01)
        finally:
            self.waiting.pop(gid, None)
