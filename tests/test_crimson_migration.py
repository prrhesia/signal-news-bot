import base64
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from newsbot.config import Config
from newsbot.interactions import post_target, preference_delta, record_vote, topic_preferences
from newsbot.store import Store
from newsbot.storymute import active_mute, mute_post
from newsbot.version import VERSION


def group(number):
    return base64.b64encode(bytes([number]) * 32).decode()


def tables(store):
    result = {}
    for table in store.rows("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        name = table["name"]
        fields = store.rows(f'PRAGMA table_info("{name}")')
        keys = [f["name"] for f in sorted(fields, key=lambda f: f["pk"]) if f["pk"]]
        if not keys:
            raise ValueError(name)
        result[name] = store.rows(f'SELECT * FROM "{name}" ORDER BY {",".join(keys)}')
    return result


def score(engine, now):
    config = engine.config.data
    item = engine.store.one("SELECT title FROM items WHERE id=1")
    return preference_delta(item, topic_preferences(engine.store, config, now), config["feedback_weight"])


def seed_group(engine, gid, now):
    store, config = engine.store, engine.config
    config.update(focus=f"Rail {gid}", paused=False, mode="live", topic_feedback=True, story_mute=True,
                  feedback_weight=4, max_posts_per_hour=11)
    store.add_feed(f"https://example.org/{gid}", gid, 360)
    store.execute("UPDATE feeds SET initialized=1,instant=1,etag='fixture'")
    store.add_feed(f"https://example.org/{gid}/social", "Social", 900)
    store.execute("UPDATE feeds SET initialized=1,checked=?,next_poll=? WHERE id=2", (now - 20, now + 880))
    if VERSION not in {"1.1.6", "1.1.7"} and gid == "G1":
        store.execute("UPDATE feeds SET priority=1,next_poll=? WHERE id=2", (now + 40,))
    store.insert_items([(1, str(n), f"https://example.org/{gid}/{n}", f"North railway bridge reopening {gid}",
                         "Transit authority", now - 60, now - 60, state)
                        for n, state in enumerate(("outbox", "queued", "outbox"))])
    store.insert_items([(2, "social", f"https://example.org/{gid}/social/1", "Rail service update",
                         "Station manager", now - 90, now - 90, "queued")])
    for item_id in (1, 3):
        store.update_item(item_id, rules=config.rules_key(), model="groq-20b", summary="Railway bridge repaired")
        item = store.one("SELECT * FROM items WHERE id=?", (item_id,))
        slot, _ = store.reserve_post_slot(item, config.data, engine.scope[1], "", now - 30)
        if item_id == 1:
            store.finish_post_slot(slot, 1, now - 30, status="sent", sent_account=engine.scope[1],
                                   sent_at=now - 30, signal_timestamp="1700000000000")
    row = store.one("SELECT * FROM items WHERE id=1")
    for index, emoji in enumerate(("👍", "👎", "👍")):
        record_vote(engine, row, str(index), engine.scope, {"isRemove": False}, int(now * 1000), now, emoji)
    mute_post(engine, row, engine.scope, now)
    store.execute("INSERT INTO edit_targets VALUES('1700000000001',1)")
    store.count_usage("groq-20b", 73, kind="analysis")
    store.set_model_state("groq-20b", now + 600, "fixture")
    return {"tables": tables(store), "score": score(engine, now)}


def expected_priorities(version, gid):
    return [0, 1] if version not in {"1.1.6", "1.1.7"} and gid == "G1" else [0, 0]


def seed(root, version):
    test = unittest.TestCase()
    test.assertEqual(VERSION, version)
    now = time.time()
    config = Config(root / "config.json")
    config.data["models"][0]["key"] = "fixture"
    config.update(group_id=group(1), signal_account="+12025550123")
    (root / "signal").mkdir()
    (root / "signal/state").write_bytes(b"synthetic account")
    store = Store(root / "news.db")
    if version == "1.1.6":
        groups = {"G1": SimpleNamespace(store=store, config=config, scope=(group(1), "+12025550123"))}
    else:
        from newsbot.nexus import Hub

        hub = Hub(config, store, None, None)
        hub.register({"label": "Second", "destination": group(2)})
        hub.scheduler.priority("weights G1=3 G2=1")
        config.update(admin="00000000-0000-4000-8000-000000000001", dm=True)
        store.execute("INSERT INTO allocations VALUES(date('now'),'groq','G2',2,4,0)")
        groups = hub.groups
    try:
        results = {gid: seed_group(engine, gid, now) for gid, engine in groups.items()}
        for gid, entry in results.items():
            test.assertEqual([feed.get("priority", 0) for feed in entry["tables"]["feeds"]],
                             expected_priorities(version, gid))
            test.assertEqual(entry["score"], 4)
        return dict(version=version, now=now, config=json.loads(config.path.read_text()), groups=results)
    finally:
        for engine in groups.values():
            engine.store.close()


def verify_config(root, expected, paused):
    test = unittest.TestCase()
    config = Config(root / "config.json")
    wanted = expected["config"]
    if paused:
        wanted = dict(wanted, paused=True, mode="preview",
                      profiles={g: dict(p, paused=True, mode="preview") for g, p in wanted.get("profiles", {}).items()})
    for key, value in wanted.items():
        test.assertEqual(config.data[key], value, key)
    test.assertEqual((root / "signal/state").read_bytes(), b"synthetic account")
    return config


def verify_restore(root, expected, version):
    test = unittest.TestCase()
    test.assertEqual(VERSION, version)
    verify_config(root, expected, True)
    for gid, group_data in expected["groups"].items():
        path = root / ("news.db" if gid == "G1" else gid + ".db")
        test.assertTrue(path.is_file())
        store = Store(path)
        try:
            actual = tables(store)
            test.assertEqual(actual, group_data["tables"])
            priorities = expected_priorities(version, gid)
            test.assertEqual([feed.get("priority", 0) for feed in actual["feeds"]], priorities)
            if version not in {"1.1.6", "1.1.7"}:
                batch = store.review_batch(2, expected["now"])
                test.assertEqual([item["feed_id"] for item in batch], [2, 1] if priorities[1] else [1, 2])
                test.assertEqual([item["watched"] for item in batch], sorted(priorities, reverse=True))
            test.assertEqual(store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            store.close()


def verify(root, expected, paused=False):
    from newsbot.nexus import Hub

    test = unittest.TestCase()
    test.assertEqual(VERSION, "1.2.1")
    config = verify_config(root, expected, paused)
    hub = Hub(config, Store(root / "news.db", recover=True), None, None)
    try:
        test.assertEqual(set(hub.groups), set(expected["groups"]))
        for gid, engine in hub.groups.items():
            store, before = engine.store, expected["groups"][gid]
            after = tables(store)
            for table, rows in before["tables"].items():
                test.assertEqual(len(after[table]), len(rows), table)
                for old, new in zip(rows, after[table]):
                    if table == "items" and old["status"] == "sending":
                        old = dict(old, status="uncertain", reason="Restart interrupted send; check group before retrying")
                    if table == "post_slots":
                        old = dict(old, pending=0)
                    test.assertEqual({k: new[k] for k in old}, old, table)
            priorities = [feed.get("priority", 0) for feed in before["tables"]["feeds"]]
            if "version" in expected:
                test.assertEqual(priorities, expected_priorities(expected["version"], gid))
            test.assertEqual([feed["priority"] for feed in after["feeds"]], priorities)
            batch = store.review_batch(2, expected["now"])
            test.assertEqual([item["feed_id"] for item in batch], [2, 1] if priorities[1] else [1, 2])
            test.assertEqual([item["watched"] for item in batch], sorted(priorities, reverse=True))
            test.assertEqual(score(engine, expected["now"]), before["score"])
            test.assertEqual(post_target(engine, 1700000000001)["id"], 1)
            test.assertTrue(active_mute(engine, 1, expected["now"]))
            test.assertEqual(store.post_slots_last_hour(engine.config.data, now=expected["now"]), 2)
            test.assertEqual(store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
    finally:
        for engine in hub.groups.values():
            engine.store.close()


class CrimsonMigration(unittest.TestCase):
    def test_restore_preserves_every_table_before_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = seed(root, VERSION)
            config = Config(root / "config.json")
            config.update(paused=True, mode="preview",
                          profiles={k: dict(v, paused=True, mode="preview") for k, v in config.data["profiles"].items()})
            verify_restore(root, expected, VERSION)

    def test_recovery_is_idempotent_for_both_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = seed(root / "old", VERSION)
            copy = shutil.copytree(root / "old", root / "new")
            verify(copy, expected)
            verify(copy, expected)
