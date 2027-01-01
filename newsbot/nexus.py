import asyncio
import base64
import copy
import secrets
import time
import uuid

from .ai import ModelPool
from .config import Config, DEFAULTS
from .engine import Engine
from .expansion import TavilySearch
from .feeds import FeedWorker
from .scheduler import Scheduler, SharedFeeds
from .signal import Signal
from .store import Store

COPY = {
    "editorial": "focus exclude threshold",
    "format": "summary_length include_sources footer_model footer_age footer_usage footer_score footer_hourly",
    "media": "include_images include_videos image_min_score video_min_score",
    "limits": "max_posts_per_hour max_age_hours queue_minutes poll_seconds",
    "ai": "preferred_model fallback",
}
GLOBAL = {
    "models",
    "dashboard_password",
    "csrf",
    "signal_url",
    "signal_account",
    "backup_keep",
    "backup_retention_days",
    "backup_prune_enabled",
}


class Profile(Config):
    def __init__(self, master, gid):
        self.master, self.gid, self.path = master, gid, master.path
        self.data = copy.deepcopy(DEFAULTS)
        self.data.update(master.data["profiles"][gid])
        self.sync()

    def sync(self):
        self.data.update({k: self.master.data[k] for k in GLOBAL})

    def save(self):
        values = {k: v for k, v in self.data.items() if k not in GLOBAL}
        self.master.update(profiles={**self.master.data["profiles"], self.gid: values})
        self.sync()


class Hub:
    def __init__(self, config, store, feeds, api):
        self.config, self.store, self.feeds, self.api = config, store, feeds, api
        self.shared = SharedFeeds()
        self.groups = {}
        self.scheduler = Scheduler(self)
        self.pair = self.pending = None
        self.last_dm = -1
        self.generation = 0
        self.running = False
        self.tasks = set()
        self.add("G1", config, store)
        for gid in config.data.get("profiles", {}):
            self.add(gid, Profile(config, gid), Store(config.path.parent / (gid + ".db"), recover=True))

    def paused(self):
        return self.config.data.get("global_pause", False)

    def add(self, gid, config, store):
        pool = ModelPool(self.store, config, self.api)
        pool.gid, pool.scheduler = gid, self.scheduler
        signal = Signal(config, store, self.api)
        worker = FeedWorker(store, config, self.feeds)
        engine = Engine(store, config, pool, signal, worker, TavilySearch(self.api))
        engine.gid = gid
        engine.inbox = asyncio.Queue(64)
        engine.disabled = worker.disabled = lambda: (
            not config.data.get("enabled", True) or config.data.get("removed", False)
        )
        engine.global_pause = self.paused
        worker.shared = self.shared
        if gid == "G1":
            self.signal = signal
            signal.router = self
        else:
            signal.parent = self.signal
            signal.account_ids = self.signal.account_ids
            pool._failures = self.groups["G1"].pool._failures
        signal.disabled = engine.disabled
        self.groups[gid] = engine
        if self.running:
            self.start(engine)
        return engine

    def register(self, data):
        if not self.groups["G1"].scope[0]:
            raise ValueError("Set the first group in Settings.")
        destination = data["destination"].strip()
        raw = base64.b64decode(destination, validate=True)
        if (
            len(raw) != 32
            or base64.b64encode(raw).decode() != destination
            or any(e.scope[0] == destination for e in self.groups.values())
        ):
            raise ValueError("Use a unique canonical Signal group ID.")
        gid = "G" + str(len(self.groups) + 1)
        source = self.groups[data.get("copy", "G1")]
        values = dict(
            group_id=destination, label=data["label"].strip()[:64] or gid, paused=True, mode="preview", members=False
        )
        for option, keys in COPY.items():
            if option in data:
                values.update({key: source.config.data[key] for key in keys.split()})
        profiles = {**self.config.data.get("profiles", {}), gid: values}
        self.config.update(profiles=profiles)
        engine = self.add(gid, Profile(self.config, gid), Store(self.config.path.parent / (gid + ".db")))
        if "feeds" in data:
            with engine.store.db:
                for row in source.store.rows("SELECT url,title,interval,enabled,instant FROM feeds WHERE removed=0"):
                    engine.store.db.execute(
                        "INSERT INTO feeds(url,title,interval,enabled,instant) VALUES(?,?,?,?,?)", tuple(row.values())
                    )
        return gid

    def manage(self, data):
        op = data["op"]
        if op == "register":
            self.register(data)
        elif op == "priority":
            self.scheduler.priority(data["policy"])
        elif op == "global":
            self.config.update(global_pause=not self.paused())
        elif op == "pair":
            self.pair = [secrets.token_urlsafe(16), time.monotonic() + 300, None, 0]
        elif op == "approve":
            if not self.pair or time.monotonic() > self.pair[1] or not self.pair[2] or data["attempt"] != self.pair[0]:
                raise ValueError("Pairing expired or changed.")
            self.config.update(admin=self.pair[2], dm=True)
            self.pair = self.pending = None
        elif op in ("disable", "enable", "revoke"):
            self.config.update(dm=op == "enable", admin="" if op == "revoke" else self.config.data.get("admin", ""))
            self.pending = self.pair = None
        elif op == "profile":
            e = self.groups[data["gid"]]
            removed = data.get("remove", "") == e.gid
            if e.config.data.get("removed"):
                raise ValueError("Archived group.")
            e.config.update(
                label=data["label"].strip()[:64] or e.gid,
                enabled="enabled" in data and not removed,
                members="members" in data,
                removed=removed,
                paused=removed or "paused" in data,
                mode="live" if "live" in data and not removed else "preview",
            )
            self.pending = None
        else:
            raise ValueError("Unknown operation.")
        if op in ("approve", "revoke", "disable", "enable", "profile"):
            self.generation += 1
            for e in self.groups.values():
                e.feed_previews.pop("admin:" + e.gid, None)
        self.store.event("admin", "Dashboard · " + op)

    def start(self, e):
        if e.config.data.get("removed"):
            return
        for coro in (e.feeds.run(), e.run(), self.consume(e)):
            task = asyncio.create_task(coro)
            self.tasks.add(task)
            task.add_done_callback(self.finished)

    def finished(self, task):
        self.tasks.discard(task)
        if not task.cancelled():
            task.exception()
            self.failure.set()

    async def run(self):
        self.running = True
        self.failure = asyncio.Event()
        self.direct = asyncio.Queue(16)
        for e in self.groups.values():
            self.start(e)
        admin = asyncio.create_task(self.consume(None))
        try:
            await self.failure.wait()
            raise RuntimeError("Profile worker stopped")
        finally:
            self.running = False
            tasks = [admin, *self.tasks]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            downloads = list(self.shared.pending.values())
            for task in downloads:
                task.cancel()
            await asyncio.gather(*downloads, return_exceptions=True)
            for e in self.groups.values():
                if e.store is not self.store:
                    e.store.close()

    async def consume(self, e):
        queue = e.inbox if e else self.direct
        while True:
            event = await queue.get()
            try:
                if e:
                    event, reaction = event
                    if not e.disabled() and (e.config.data.get("members", True) or reaction):
                        await e.signal.handle(event, e.command)
                else:
                    await self.dm(*event)
            except Exception:
                (e.store if e else self.store).event("signal", "Command processing failed")

    async def route(self, data):
        params = data.get("params", data)
        params = params.get("result", params)
        envelope = params.get("envelope", {})
        message = envelope.get("dataMessage", {})
        if not isinstance(message, dict) or not message:
            return
        account = await self.signal.resolve_account()
        if str(params.get("account", "")).lower() not in self.signal.account_ids.get(
            account.lower(), {account.lower()}
        ):
            return
        if "groupInfo" in message:
            if not isinstance(message["groupInfo"], dict):
                return
            dest = message["groupInfo"].get("groupId")
            for e in self.groups.values():
                if dest and e.scope[0] == dest and not e.disabled() and not e.inbox.full():
                    if e.config.data.get("members", True) or message.get("reaction"):
                        if not e.config.data.get("members", True) and message.get("message"):
                            return
                        e.inbox.put_nowait((data, bool(message.get("reaction") and not message.get("message"))))
                    return
            return
        body = message.get("message")
        if not isinstance(body, str) or not body.startswith("/") or len(body) > 2500:
            return
        try:
            source = str(uuid.UUID(envelope.get("sourceUuid", "")))
        except (ValueError, AttributeError):
            return
        stamp = envelope.get("timestamp")
        if type(stamp) is not int:
            return
        if abs(time.time() - stamp / 1000) > 120 or source in self.signal.account_ids.get(
            account.lower(), {account.lower()}
        ):
            return
        if (self.config.path.parent / "maintenance").exists():
            return
        if body.startswith("/pair "):
            if self.pair and not self.pair[2] and time.monotonic() < self.pair[1] and self.pair[3] < 8:
                self.pair[3] += 1
                if secrets.compare_digest(body[6:].encode(), self.pair[0].encode()):
                    self.pair[2] = source
            return
        if not self.authorized(source) or self.direct.full() or time.monotonic() - self.last_dm < 1:
            return
        if self.store.execute(
            "INSERT OR IGNORE INTO commands VALUES(?,?)", (f"dm:{source}:{stamp}", time.time())
        ).rowcount:
            self.last_dm = time.monotonic()
            self.direct.put_nowait((source, body, account, self.generation))

    def authorized(self, source):
        return self.config.data.get("dm") and self.config.data.get("admin") == source

    async def dm(self, source, body, account, generation):
        if generation != self.generation:
            return
        if (
            (self.config.path.parent / "maintenance").exists()
            or not self.authorized(source)
            or self.signal.current_account != account
        ):
            return
        try:
            reply = await self.admin(body)
        except (KeyError, ValueError, IndexError):
            reply = "Invalid command or group. Use /admin."
        verb = body.partition(" ")[0].lower()
        if verb in {
            "/group",
            "/groups",
            "/priority",
            "/status",
            "/usage",
            "/providers",
            "/pause",
            "/resume",
            "/confirm",
            "/cancel",
            "/queue",
        }:
            self.store.event("admin", "Private command · " + verb)
        if (
            reply
            and generation == self.generation
            and self.authorized(source)
            and self.signal.current_account == account
        ):
            await self.signal.rpc("send", {"recipient": [source], "message": str(reply)[:3500]})

    async def admin(self, body, confirmed=False):
        cmd, _, arg = body.strip().partition(" ")
        cmd = cmd.lower()
        if cmd == "/cancel":
            self.pending = None
            for e in self.groups.values():
                e.feed_previews.pop("admin:" + e.gid, None)
            return "Cancelled"
        if cmd == "/confirm":
            pending, self.pending = self.pending, None
            if pending and pending[0] == arg and time.monotonic() < pending[1]:
                return await self.admin(pending[2], True)
            return "Confirmation invalid or expired"
        if cmd == "/priority":
            return self.scheduler.priority(arg)
        if cmd in ("/groups", "/status"):
            return (
                ("Global pause on" if self.paused() else "Global pause off")
                + "\n"
                + "\n".join(
                    f"{g} · {e.config.data.get('label', g)} · {'disabled' if e.disabled() else 'paused' if e.config.data['paused'] else e.config.data['mode']} · {e.hour_count()}/{e.config.data['max_posts_per_hour']}"
                    for g, e in self.groups.items()
                    if not e.config.data.get("removed")
                )
                + "\n"
                + self.scheduler.priority("")
            )
        if cmd in ("/usage", "/providers"):
            if arg.upper() in self.groups:
                return self.scheduler.usage(arg.upper())
            from .controls import usage_message

            return str(usage_message(self.groups["G1"].pool)) + "\n" + self.scheduler.usage()
        if cmd == "/queue" and arg == "all":
            return "\n".join(
                [g + " " + str(await e.command("/queue")) for g, e in self.groups.items() if not e.disabled()]
            )
        if cmd in ("/pause", "/resume") and arg == "all":
            self.config.update(global_pause=cmd == "/pause")
            return await self.admin("/groups")
        if cmd == "/group":
            gid, _, action = arg.partition(" ")
            e = self.groups[gid.upper()]
            name = action.split()[0].lower()
            if (
                name
                in "status queue queueage pause resume mode focus exclude feeds feed images videos limit length footer threshold summary storymute feedback model fallback refresh watch errors".split()
                and not e.disabled()
            ):
                if not confirmed and " ".join(action.lower().split()) in ("mode live", "feed confirm"):
                    code = secrets.token_hex(4)
                    self.pending = (code, time.monotonic() + 120, body)
                    return f"{e.gid} · {action} · /confirm {code} or /cancel"
                return await e.command("/" + action, source="admin:" + e.gid)
        return "/groups · /usage all · /queue all · /pause all · /resume all\n/priority equal | rank G1 G2 | weights G1=3 G2=1 | borrowing on/off\n/group G1 status | pause | resume | limit 10 | mode live | focus TEXT | feeds | summary 24 | videos on | storymute list"
