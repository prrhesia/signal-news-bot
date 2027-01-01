import json
import subprocess
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from newsbot import ai, controls, native, signal
from newsbot.ai import ModelPool, PoolUnavailable
from newsbot.engine import Engine
from test_bot import Base, decision


class NativeUnit(Base, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup_data()
        self.addCleanup(self.cleanup_data)
        self.pool = ModelPool(self.store, self.config, None)
        self.engine = Engine(self.store, self.config, self.pool, SimpleNamespace(connected=False), None)

    def test_decisions_host_veto_blocks_malicious_worker(self):
        rows = [
            dict(importance=100, shift=0, post=False, on_focus=True, excluded=False, duplicate=False),
            dict(importance=100, shift=0, post=True, on_focus=False, excluded=False, duplicate=False),
            dict(importance=100, shift=0, post=True, on_focus=True, excluded=True, duplicate=False),
            dict(importance=100, shift=0, post=True, on_focus=True, excluded=False, duplicate=True),
            dict(importance=70, shift=4, post=True, on_focus=True, excluded=False, duplicate=False),
            dict(importance=71, shift=4, post=True, on_focus=True, excluded=False, duplicate=False),
        ]
        with patch.object(native.worker, "call", return_value=[True] * len(rows)):
            self.assertEqual(native.decisions(rows, 75), [False, False, False, False, False, True])
        with patch.object(native.worker, "call", return_value=["yes"]):
            self.assertEqual(native.decisions(rows, 75), [False, False, False, False, False, True])
        with patch.object(native.worker, "call", return_value=None):
            self.assertEqual(native.decisions(rows, 75), [False, False, False, False, False, True])

    def test_receipt_rejects_semantically_wrong_worker_replies(self):
        failed_delete = {"timestamp": 123, "errors": True, "results": [{"type": "FAILED"}]}
        partial_send = {"timestamp": 123, "results": [{"type": "SUCCESS"}, {"type": "FAILED"}]}
        empty_delete = {"timestamp": 123, "results": []}
        good_delete = {"timestamp": 123, "results": [{"type": "SUCCESS"}]}
        good_send = {"timestamp": 123, "results": [{"type": "SUCCESS"}]}
        with patch.object(native.worker, "call", return_value=1):
            self.assertIsNone(native.receipt(failed_delete, True))
            with self.assertRaises(signal.SignalError):
                signal.confirmed_result(failed_delete, True)
            self.assertIsNone(native.receipt(partial_send, False))
            with self.assertRaises(signal.SignalError) as err:
                signal.confirmed_result(partial_send, False)
            self.assertTrue(err.exception.delivered_some)
            self.assertIsNone(native.receipt(empty_delete, True))
            with self.assertRaises(signal.SignalError):
                signal.confirmed_result(empty_delete, True)
            self.assertEqual(native.receipt(good_delete, True), 1)
            self.assertEqual(native.receipt(good_send, False), 1)

    def test_select_ids_uses_exact_microseconds_and_validates_output(self):
        now = 1798000000.5
        rows = [
            dict(id=10, published=now - 10, discovered=now - 5, waiting_since=now - 5, watched=False),
            dict(id=20, published=now - 20, discovered=now - 125.000001, waiting_since=now - 125.000001, watched=False),
            dict(id=30, published=now - 30, discovered=now - 1, waiting_since=now - 1, watched=True),
        ]
        captured = {}

        def fake_call(op, values):
            captured["op"] = op
            captured["values"] = values
            return [20, 30]

        with patch.object(native.worker, "call", side_effect=fake_call):
            self.assertEqual(native.select_ids(rows, 2, now, 120), [20, 30])
        self.assertEqual(captured["op"], "Q")
        self.assertEqual(captured["values"]["now"], round(now * 1_000_000))
        self.assertEqual(captured["values"]["aging"], 120_000_000)
        self.assertEqual(captured["values"]["rows"][1]["waiting_since"], round((now - 125.000001) * 1_000_000))

        with patch.object(native.worker, "call", return_value=[20, 20]):
            self.assertIsNone(native.select_ids(rows, 2, now, 120))
        with patch.object(native.worker, "call", return_value=[999, 30]):
            self.assertIsNone(native.select_ids(rows, 2, now, 120))
        with patch.object(native.worker, "call", return_value=[True, 30]):
            self.assertIsNone(native.select_ids(rows, 2, now, 120))
        bad_id = [dict(rows[0], id=True)]
        self.assertIsNone(native.select_ids(bad_id, 1, now, 120))
        self.assertIsNone(native.select_ids(rows, 2, now, -1))
        self.assertIsNone(native.select_ids(rows * 43, 2, now, 120))

    def test_parse_watch_setting_threshold_and_routing_reject_bad_types(self):
        with patch.object(native.worker, "call", return_value={"valid": True, "id": True, "action": "on"}):
            self.assertEqual(native.parse_watch("1 on"), (1, "on"))
        with patch.object(native.worker, "call", return_value={"valid": True, "id": 1, "action": "off"}):
            self.assertEqual(native.parse_watch("1 on"), (1, "on"))
        with patch.object(native.worker, "call", return_value={"valid": True, "mode": "live", "has_value": True}):
            self.assertEqual(native.setting("M", "preview", {"preview", "live"}), "preview")
        with patch.object(native.worker, "call", return_value={"valid": True, "enabled": 1, "has_value": True}):
            self.assertEqual(native.setting("A", "on", {"on", "off"}), "on")
        with patch.object(native.worker, "call", return_value={"valid": True, "value": 100}):
            self.assertEqual(native.threshold("50"), 50)
        self.assertIsNone(native.threshold("101"))
        models = [
            dict(name="a", provider="cloudflare", model="@cf/openai/gpt-oss-120b", key="k1", account_id="1" * 32),
            dict(name="b", provider="cloudflare", model="@cf/openai/gpt-oss-120b", key="k2", account_id="2" * 32),
        ]
        seen = {}

        def capture_route(op, values):
            seen["op"] = op
            seen["values"] = values
            return ["b", "a"]

        with patch.object(native.worker, "call", side_effect=capture_route):
            out = native.routing(models, dict(preferred_model="b", fallback=True, mode="preview"))
        self.assertEqual([m["name"] for m in out], ["b", "a"])
        tokens = [r["model"]["account"] for r in seen["values"]["routes"]]
        self.assertEqual(len(set(tokens)), 2)
        self.assertNotIn("1" * 32, tokens)
        self.assertNotIn("2" * 32, tokens)
        with patch.object(native.worker, "call", return_value=["a", "a"]):
            out = native.routing(models, dict(preferred_model="b", fallback=True, mode="preview"))
        self.assertEqual([m["name"] for m in out], ["b", "a"])

    def test_duration_validates_worker_response(self):
        with patch.object(native.worker, "call", return_value={"valid": True, "value": 999}):
            self.assertEqual(controls.duration("5m", {"m": 60, "h": 3600}, 60, 3600), 300)
        with patch.object(native.worker, "call", return_value={"valid": True, "value": 300}):
            self.assertEqual(controls.duration("5m", {"m": 60, "h": 3600}, 60, 3600), 300)
        with self.assertRaises(ValueError):
            controls.duration("5é", {"m": 60, "h": 3600}, 60, 3600)

    def test_public_url_and_signalled_url_reject_obfuscated_and_secret_forms(self):
        from newsbot.feeds import public_url, signalled_feed_url
        for bad in ("https://127.1/rss", "https://0x7f000001/rss", "https://2130706433/rss",
                    "https://localhost./rss", "https://intranet/rss", "https://a.internal/rss",
                    "https://a.home.arpa/rss", "https://example.org/rss\x00"):
            self.assertFalse(public_url(bad), bad)
        for bad in ("https://example.org/rss?a=1;token=xyz", "https://example.org/rss?sig=abc",
                    "https://example.org/rss?x-amz-signature=abc"):
            self.assertFalse(signalled_feed_url(bad), bad)
        self.assertTrue(signalled_feed_url("https://example.org/feed.xml?page=2"))

    def test_preference_delta_precision_and_model_control_chars(self):
        from newsbot.config import validate_models
        from newsbot.interactions import preference_delta
        from newsbot.editorial import terms
        item = dict(title="Alpha beta gamma")
        prefs = [(terms("Alpha beta gamma"), 1, 0.05)]
        with patch.object(native.worker, "call", return_value=1) as mock_call:
            self.assertEqual(preference_delta(item, prefs, weight=10), 0)
            mock_call.assert_not_called()
        with self.assertRaises(ValueError):
            validate_models([dict(name="bad", provider="groq", model="openai/gpt\x00oss", key="k1")])
        with self.assertRaises(ValueError):
            validate_models([dict(name="bad", provider="groq", model="openai/gpt\x85oss", key="k1")])

    def test_ingest_feed_validates_payload_and_response(self):
        good = [dict(id="g1", url="https://example.org/p1", title="T", description="D",
                     published=1700000000, state="queued", images=[], videos=[], video_page="")]
        with patch.object(native, "SERVICE", native.Path(__file__)):
            self.assertIsNone(native.ingest_feed("https://example.org/f", b"x" * 650_001, True, 1700000000, 24))
            self.assertIsNone(native.ingest_feed("https://example.org/f", b"\xff\xfe", True, 1700000000, 24))
            with patch.object(native.worker, "call", return_value=good):
                self.assertEqual(native.ingest_feed("https://example.org/f", b"<rss/>", True, 1700000000, 24), good)
            with patch.object(native.worker, "call", return_value=[dict(good[0], state="sent")]):
                self.assertIsNone(native.ingest_feed("https://example.org/f", b"<rss/>", True, 1700000000, 24))
            with patch.object(native.worker, "call", return_value=[dict(good[0], images=[123])]):
                self.assertIsNone(native.ingest_feed("https://example.org/f", b"<rss/>", True, 1700000000, 24))

    def test_worker_rejects_embedded_newline_and_backs_off(self):
        worker = native.Worker()

        class FakeProc:
            def poll(self):
                return None

            def kill(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        chunks = [b"true\nfalse\n"]

        class FakeStream:
            def settimeout(self, t):
                pass

            def sendall(self, data):
                pass

            def recv(self, n):
                return chunks.pop(0) if chunks else b""

            def close(self):
                pass

        worker.process = FakeProc()
        worker.stream = FakeStream()
        with patch.object(native, "SERVICE", native.Path(__file__)):
            self.assertIsNone(worker.call("P", {}))
            self.assertGreater(worker.retry_at, time.monotonic())
            worker.retry_at = 0
            self.assertIsNone(worker.call("P", {"bad": float("nan")}))
            self.assertIsNone(worker.call("P", {"big": "x" * 1048577}))

    async def test_credential_echo_caught_with_quote_and_unicode_escape_in_nested_json(self):
        quote_key = 'synthetic-"secret-999'
        plain_key = "SyntheticSecret888"
        escaped_key = "\\u0053" + plain_key[1:]
        item = self.add_item(title="Routine release note")
        self.config.update(models=[dict(name="pilot", provider="tokenrouter",
                                        model="deepseek/deepseek-v4.1-flash-1214-free",
                                        key=quote_key, daily_requests=10)])
        nested_quote = json.dumps({"decisions": [decision(item["id"], text=f"Leaked {quote_key} here")]})
        reply_quote = AsyncMock(status=200, headers={})
        reply_quote.__aenter__.return_value = reply_quote
        data_quote = {"choices": [{"message": {"content": nested_quote}}], "model": "deepseek/deepseek-v4.1-flash-1214-free"}
        with patch("newsbot.ai.read_json", AsyncMock(return_value=data_quote)), patch.object(self.pool, "session") as session:
            session.post.return_value = reply_quote
            with self.assertRaises(PoolUnavailable):
                await self.pool.analyze([item], [])
        self.assertNotIn(quote_key, str(self.store.rows("SELECT * FROM events")))
        self.assertNotIn(quote_key, str(self.store.rows("SELECT * FROM model_state")))

        self.store.execute("DELETE FROM model_state")
        self.config.update(models=[dict(name="pilot", provider="tokenrouter",
                                        model="deepseek/deepseek-v4.1-flash-1214-free",
                                        key=plain_key, daily_requests=10)])
        nested_escaped = '{"decisions":[' + json.dumps(decision(item["id"], text="PLACEHOLDER")).replace("PLACEHOLDER", f"Leaked {escaped_key} here") + "]}"
        reply_esc = AsyncMock(status=200, headers={})
        reply_esc.__aenter__.return_value = reply_esc
        data_esc = {"choices": [{"message": {"content": nested_escaped}}], "model": "deepseek/deepseek-v4.1-flash-1214-free"}
        with patch("newsbot.ai.read_json", AsyncMock(return_value=data_esc)), patch.object(self.pool, "session") as session:
            session.post.return_value = reply_esc
            with self.assertRaises(PoolUnavailable):
                await self.pool.analyze([item], [])
        self.assertNotIn(plain_key, str(self.store.rows("SELECT * FROM events")))
        self.assertNotIn(plain_key, str(self.store.rows("SELECT * FROM model_state")))

        self.store.execute("DELETE FROM model_state")
        recap_escaped = '{"bullets":["\\u0053' + plain_key[1:] + ' leaked recap."]}'
        reply_recap = AsyncMock(status=200, headers={})
        reply_recap.__aenter__.return_value = reply_recap
        data_recap = {"choices": [{"message": {"content": recap_escaped}}], "model": "deepseek/deepseek-v4.1-flash-1214-free"}
        with patch("newsbot.ai.read_json", AsyncMock(return_value=data_recap)), patch.object(self.pool, "session") as session:
            session.post.return_value = reply_recap
            with self.assertRaises(PoolUnavailable):
                await self.pool.recap(["note"])
        self.assertNotIn(plain_key, str(self.store.rows("SELECT * FROM events")))

        self.assertTrue(ai.contains_credential({"nested": [quote_key]}, quote_key))
        self.assertTrue(ai.contains_credential({"model": plain_key}, plain_key))
        import base64
        from urllib.parse import quote
        self.assertTrue(ai.contains_credential({"text": quote(quote_key, safe="")}, quote_key))
        self.assertTrue(ai.contains_credential({"text": quote(quote_key, safe="").lower()}, quote_key))
        self.assertTrue(ai.contains_credential({"text": base64.b64encode(plain_key.encode()).decode()}, plain_key))
        self.assertTrue(ai.contains_credential({"text": base64.urlsafe_b64encode(quote_key.encode()).decode().rstrip("=")}, quote_key))

    async def test_expansion_credential_echo_caught_with_unicode_escape(self):
        plain_key = "SyntheticExpand777"
        escaped_key = "\\u0053" + plain_key[1:]
        self.config.update(models=[dict(name="pilot", provider="groq",
                                        model="openai/gpt-oss-120b",
                                        key=plain_key, daily_requests=10)])
        nested = '{"text":"Detail ' + escaped_key + ' noted.","sources":[1]}'
        reply = AsyncMock(status=200, headers={})
        reply.__aenter__.return_value = reply
        data = {"choices": [{"message": {"content": nested}}], "model": "openai/gpt-oss-120b"}

        def validate_expansion(content):
            parsed = ai.json_output(content)
            return parsed["text"], parsed["sources"]

        with patch("newsbot.ai.read_json", AsyncMock(return_value=data)), patch.object(self.pool, "session") as session:
            session.post.return_value = reply
            with self.assertRaises(PoolUnavailable):
                await self.pool.expand("Headline", [{"id": 1, "text": "snippet"}], validate_expansion)
        self.assertNotIn(plain_key, str(self.store.rows("SELECT * FROM events")))


@unittest.skipUnless(native.SERVICE.is_file(), "source checkout without built crimson-service")
class NativeServiceIntegration(unittest.TestCase):
    def tearDown(self):
        native.worker.close()

    def test_all_service_opcodes_and_invalid_utf8_recovery(self):
        native.worker.retry_at = 0
        self.assertIs(native.worker.call("P", {}), True)
        self.assertEqual(native.parse_watch("12 on"), (12, "on"))
        self.assertEqual(native.parse_watch("12"), (12, "status"))
        self.assertEqual(native.threshold("75"), 75)
        self.assertEqual(native.setting("M", "preview", {"preview", "live"}), "preview")
        self.assertEqual(native.setting("L", "short", {"short", "normal", "detailed", "auto"}), "short")
        self.assertEqual(native.setting("A", "off", {"on", "off"}), "off")
        self.assertEqual(controls.duration("5m", {"m": 60, "h": 3600}, 60, 3600), 300)
        self.assertEqual(native.receipt({"timestamp": 1, "results": [{"type": "SUCCESS"}]}, True), 1)
        self.assertEqual(native.receipt({"timestamp": 1, "errors": True, "results": [{"type": "SUCCESS"}, {"type": "FAILED"}]}, False), 2)
        self.assertEqual(native.receipt({"timestamp": 1, "results": []}, True), 0)
        self.assertEqual(native.decisions([
            dict(importance=71, shift=4, post=True, on_focus=True, excluded=False, duplicate=False),
            dict(importance=70, shift=4, post=True, on_focus=True, excluded=False, duplicate=False),
            dict(importance=100, shift=0, post=True, on_focus=False, excluded=False, duplicate=False),
        ], 75), [True, False, False])
        self.assertEqual(native.worker.call("E", "🤖🇺🇸"), ["🤖", "🇺🇸"])
        for bad in ("\u2308", "\u2768", "\u2b30", "🤖" * 65):
            self.assertIsNone(native.worker.call("E", bad))
        self.assertIs(native.worker.call("B", dict(
            gid="G1", provider_cap=10, alias_remaining=1, provider_cooled_down=False,
            globally_paused=False, group_paused=False, maintenance=False, borrowing=True,
            extra=False, utc_day_ordinal=739981, utc_hour=12,
            weights=[dict(gid="G1", weight=1)], allocations=[dict(gid="G1", calls=0, extras=0)],
        )), True)
        self.assertEqual(native.worker.call("F", dict(
            tokens=3, weight=3, preferences=[dict(shared=2, net=1, age_seconds=10.0)],
        )), 3)
        now = 1798000000.5
        rows = [
            dict(id=1, published=now - 10, discovered=now - 5, waiting_since=now - 5, watched=False),
            dict(id=2, published=now - 20, discovered=now - 121, waiting_since=now - 121, watched=False),
            dict(id=3, published=now - 30, discovered=now - 1, waiting_since=now - 1, watched=True),
        ]
        self.assertEqual(native.select_ids(rows, 3, now, 120), [2, 3, 1])
        models = [
            dict(name="alpha", provider="groq", model="openai/gpt-oss-120b", key="k1", daily_requests=10),
            dict(name="beta", provider="tokenrouter", model="deepseek/deepseek-v4.1-flash-1214-free", key="k2", daily_requests=10),
        ]
        self.assertEqual([m["name"] for m in native.routing(models, dict(preferred_model="beta", fallback=True, mode="preview"))], ["beta", "alpha"])
        xml = (b"<rss version='2.0'><channel><title>Feed</title><item><guid>g1</guid>"
               b"<link>https://example.org/p1</link><title>Update</title><description>Body</description>"
               b"<pubDate>Fri, 01 Jan 2021 01:02:03 GMT</pubDate></item></channel></rss>")
        parsed = native.worker.call("I", dict(url="https://example.org/feed.xml", xml=xml.decode(),
                                              initialized=True, now=1609462925, max_age_hours=24,
                                              k0=123456789, k1=987654321))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["url"], "https://example.org/p1")
        self.assertEqual(parsed[0]["state"], "queued")
        self.assertEqual(parsed[0]["video_page"], "")
        self.assertIsNone(native.worker.call("Z", {}))

        raw = subprocess.run([str(native.SERVICE)], input=b"\xff\xfe\nP{}\nU{\"value\":\"5\xc3\xa9\",\"kind\":\"refresh\",\"low\":60,\"high\":3600}\n",
                             capture_output=True, timeout=5, env={}, check=True)
        lines = raw.stdout.splitlines()
        self.assertEqual(lines[0], b"null")
        self.assertEqual(lines[1], b"true")
        self.assertEqual(json.loads(lines[2]), {"valid": False, "value": 0})

    def test_native_feed_falls_back_for_guid_only_and_ambiguous_dates(self):
        from newsbot import feeds
        guid_only = (b"<rss version='2.0'><channel><title>F</title>"
                     b"<item><title>A</title><link>https://example.org/a</link></item>"
                     b"<item><title>B</title><guid>https://example.org/b</guid></item></channel></rss>")
        guid_perm = guid_only.replace(b"<guid>", b"<guid isPermaLink='true'>")
        date_utc = (b"<rss version='2.0'><channel><title>F</title><item><title>Old</title>"
                    b"<link>https://example.org/old</link><pubDate>2024-01-01 00:00:00 UTC</pubDate></item></channel></rss>")
        date_compact = date_utc.replace(b"2024-01-01 00:00:00 UTC", b"20240101T000000Z")
        for sample in (guid_only, guid_perm, date_utc, date_compact):
            self.assertIsNone(feeds.native_feed("https://example.org/feed.xml", sample))
        atom_ok = (b"<feed xmlns='http://www.w3.org/2005/Atom'><title>F</title>"
                   b"<entry><id>urn:1</id><title>Ok</title><link href='https://example.org/ok'/>"
                   b"<updated>2025-01-02T03:04:05Z</updated></entry></feed>")
        parsed = feeds.native_feed("https://example.org/atom.xml", atom_ok)
        self.assertIsNotNone(parsed)
        self.assertEqual(len(parsed.native_items), 1)
