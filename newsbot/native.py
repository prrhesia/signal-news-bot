import atexit
import json
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

SERVICE = Path(__file__).resolve().parent / "crimson-service"


class Worker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.stream = None
        self.retry_at = 0
        self.sip_key = (secrets.randbits(63), secrets.randbits(63))

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        if self.process is not None:
            with self.process as process:
                if process.poll() is None:
                    process.kill()
            self.process = None

    def connect(self):
        parent, child = socket.socketpair()
        self.stream = parent
        with child:
            self.process = subprocess.Popen([str(SERVICE)], stdin=child, stdout=child, stderr=subprocess.DEVNULL,
                                            cwd="/", env={}, close_fds=True)

    def call(self, operation, values):
        if time.monotonic() < self.retry_at or not SERVICE.is_file():
            return None
        try:
            payload = operation.encode("ascii") + json.dumps(values, separators=(",", ":"), ensure_ascii=False,
                                                             allow_nan=False).encode("utf-8") + b"\n"
        except (TypeError, ValueError, RecursionError):
            return None
        if len(payload) > 1048576 or not self.lock.acquire(blocking=False):
            return None
        try:
            if self.process is None or self.process.poll() is not None:
                self.close()
                self.connect()
            deadline = time.monotonic() + 0.15
            self.stream.settimeout(0.15)
            self.stream.sendall(payload)
            result = bytearray()
            while len(result) < 1048576:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                self.stream.settimeout(left)
                data = self.stream.recv(min(65536, 1048576 - len(result)))
                if not data:
                    raise ConnectionError
                result.extend(data)
                if b"\n" in data:
                    if result.count(b"\n") != 1 or not result.endswith(b"\n"):
                        raise ValueError
                    return json.loads(result)
            raise ValueError
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            self.close()
            self.retry_at = time.monotonic() + 10
            return None
        finally:
            self.lock.release()


worker = Worker()
atexit.register(worker.close)


def decisions(rows, threshold):
    result = worker.call("D", dict(rows=rows, threshold=threshold))
    if type(result) is list and len(result) == len(rows) and all(type(v) is bool for v in result):
        return [pick and row["post"] and row["on_focus"] and not row["excluded"] and not row["duplicate"]
                and max(0, min(100, row["importance"] + row["shift"])) >= threshold
                for pick, row in zip(result, rows)]
    return [r["post"] and r["on_focus"] and not r["excluded"] and not r["duplicate"]
            and max(0, min(100, r["importance"] + r["shift"])) >= threshold for r in rows]


def parse_watch(arg):
    parts = arg.lower().split()
    if len(parts) not in (1, 2) or not parts[0].isascii() or not parts[0].isdigit() or len(parts[0]) > 12:
        return None
    if len(parts) == 2 and parts[1] not in ("on", "off"):
        return None
    result = worker.call("W", " ".join(parts))
    feed_id, action = int(parts[0]), parts[1] if len(parts) > 1 else "status"
    if (isinstance(result, dict) and type(result.get("id")) is int and result.get("valid") is True
            and result == dict(valid=True, id=feed_id, action=action)):
        return result["id"], result["action"]
    return feed_id, action


def select_ids(rows, limit, now, aging):
    if not rows:
        return []
    if len(rows) > 128 or not 1 <= limit <= 64 or aging < 0:
        return None
    try:
        if any(type(r["id"]) is not int or not 0 < r["id"] < 2**63 for r in rows):
            return None
        encoded = [dict(id=r["id"], published=round(r["published"] * 1_000_000),
                        discovered=round(r["discovered"] * 1_000_000),
                        waiting_since=round(r["waiting_since"] * 1_000_000), watched=bool(r["watched"])) for r in rows]
        now_us = round(now * 1_000_000)
        aging_us = round(aging * 1_000_000)
    except (ValueError, OverflowError, TypeError):
        return None
    result = worker.call("Q", dict(rows=encoded, now=now_us, aging=aging_us, limit=limit))
    ids = {r["id"] for r in rows}
    if (type(result) is list and len(result) == min(limit, len(rows))
            and all(type(v) is int and v in ids for v in result) and len(set(result)) == len(result)):
        return result
    return None


def setting(operation, value, choices):
    if not value or not value.isascii() or len(value) > 16:
        return None
    parsed = worker.call(operation, value)
    field = {"M": "mode", "L": "length", "A": "enabled"}.get(operation)
    if isinstance(parsed, dict) and parsed.get("valid") is True and parsed.get("has_value") is True:
        result = parsed.get(field)
        if operation == "A" and type(result) is bool:
            result = "on" if result else "off"
        if result == value and result in choices:
            return result
    return value if value in choices else None


def threshold(value):
    if not value or len(value) > 3 or not value.isascii() or not value.isdigit():
        return None
    parsed = worker.call("T", value)
    if isinstance(parsed, dict) and parsed.get("valid") is True and type(parsed.get("value")) is int:
        if 0 <= parsed["value"] <= 100 and parsed["value"] == int(value):
            return parsed["value"]
    return int(value) if int(value) <= 100 else None


def receipt(result, deletion):
    recipients = result.get("results", [])
    if not isinstance(recipients, list) or len(recipients) > 2048 or any(type(r) is not dict for r in recipients):
        return None
    statuses = []
    for row in recipients:
        kind = row.get("type")
        statuses.append({} if kind is None else {"type": "SUCCESS" if kind == "SUCCESS" else "FAILED"})
    has_errors = bool(result.get("errors"))
    any_success = any(r.get("type") == "SUCCESS" for r in recipients)
    all_ok = all(r.get("type") in (("SUCCESS",) if deletion else (None, "SUCCESS")) for r in recipients)
    if deletion and not recipients:
        expected = 0
    elif has_errors or not all_ok:
        expected = 2 if any_success else 0
    else:
        expected = 1
    value = worker.call("X" if deletion else "S", dict(timestamp=1, errors=has_errors, results=statuses))
    if type(value) is int and value == expected:
        return value
    return None


def routing(models, config):
    if not models:
        return []
    accounts = {}
    routes = []
    for m in models:
        raw_account = m.get("account_id")
        token = ""
        if raw_account:
            if raw_account not in accounts:
                accounts[raw_account] = f"{len(accounts) + 1:032x}"
            token = accounts[raw_account]
        model = dict(name=m["name"], model=m["model"], provider=m["provider"], enabled=True,
                     has_key=bool(m.get("key")), daily_requests=m.get("daily_requests", 200),
                     account=token)
        routes.append(dict(model=model, used=0, until=0.0, provider_until=0.0, blocked_route="", available=True))
    selected = config["preferred_model"]
    aliases = worker.call("R", dict(routes=routes, preferred=selected, fallback=config["fallback"],
                                    live=config["mode"] == "live", expansion=False, now=0.0))
    by_name = {m["name"]: m for m in models}
    if (type(aliases) is list and all(type(a) is str and a in by_name for a in aliases)
            and len(set(aliases)) == len(aliases) and set(aliases) == set(by_name)
            and (selected not in by_name or aliases[0] == selected)):
        return [by_name[name] for name in aliases]
    return sorted(models, key=lambda m: m["name"] != selected)


def ingest_feed(url, data, initialized, now, max_age_hours):
    if not SERVICE.is_file() or not isinstance(data, (bytes, bytearray)) or len(data) > 650_000:
        return None
    try:
        xml = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    k0, k1 = worker.sip_key
    result = worker.call("I", dict(url=url, xml=xml, initialized=bool(initialized),
                                   now=int(now), max_age_hours=int(max_age_hours), k0=k0, k1=k1))
    if type(result) is not list:
        return None
    keys = {"id", "url", "title", "description", "published", "state", "images", "videos", "video_page"}
    for row in result:
        if (type(row) is not dict or set(row) != keys
                or any(type(row[k]) is not str for k in ("id", "url", "title", "description", "state", "video_page"))
                or type(row["published"]) is not int or row["state"] not in {"queued", "baseline", "expired"}
                or type(row["images"]) is not list or any(type(v) is not str for v in row["images"])
                or type(row["videos"]) is not list or any(type(v) is not str for v in row["videos"])):
            return None
    return result
