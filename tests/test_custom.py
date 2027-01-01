import base64
import json
import time
import unittest
from contextlib import nullcontext
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from newsbot.ai import ModelPool
from newsbot.ai_check import probe_custom
from newsbot.config import validate_models
from newsbot.custom import chat_url, inference_session, provider_bucket
from newsbot.engine import Engine
from newsbot.feeds import PublicResolver
from newsbot.signal import Signal
from newsbot.web import create_app
from test_bot import Base, decision


CUSTOM_KEY = "sk-custom-secret-123456"
OTHER_KEY = "sk-other-endpoint-654321"
CUSTOM_URL = "https://api.example.com/v1"


def custom_entry(name="custom-a", url=CUSTOM_URL, key=CUSTOM_KEY, **kwargs):
    entry = {
        "name": name,
        "provider": "custom",
        "model": "gpt-custom",
        "base_url": url,
        "key": key,
        "daily_requests": 10,
        "enabled": True,
        "allow_custom": True,
        "json_mode": True,
        "priority": 100,
    }
    entry.update(kwargs)
    return entry


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self.raw = json.dumps(payload).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    @property
    def content(self):
        return self

    async def iter_chunked(self, size):
        yield self.raw


class FakeSession:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responder(url, kwargs)


class CustomModuleTests(unittest.TestCase):
    def test_chat_url_normalization(self):
        self.assertEqual(chat_url("https://API.Example.com/v1"), "https://api.example.com/v1/chat/completions")
        self.assertEqual(chat_url("https://api.example.com/v1/"), "https://api.example.com/v1/chat/completions")
        self.assertEqual(chat_url("https://api.example.com:443/v1/chat/completions"), "https://api.example.com/v1/chat/completions")
        self.assertEqual(chat_url("https://api.example.com:8443/proxy"), "https://api.example.com:8443/proxy/chat/completions")
        self.assertEqual(chat_url("https://api.example.com"), "https://api.example.com/chat/completions")

    def test_chat_url_rejects_unsafe_inputs(self):
        bad_urls = (
            "http://api.example.com/v1",
            "https://user:pass@api.example.com/v1",
            "https://api.example.com/v1?x=1",
            "https://api.example.com/v1#frag",
            "https://127.0.0.1/v1",
            "https://[::1]/v1",
            "https://localhost/v1",
            "https://intranet/v1",
            "https://169.254.169.254/v1",
            "https://api.example.com:0/v1",
            "https://api.example.com/v1/../admin",
            "https://api.example.com/./v1",
            "https://api.example.com/" + "a" * 512,
            123,
            "",
        )
        for value in bad_urls:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    chat_url(value)

    def test_provider_bucket_isolation(self):
        self.assertEqual(provider_bucket({"provider": "groq"}), "groq")
        first = provider_bucket(custom_entry(url="https://API.Example.com:443/v1"))
        same_host = provider_bucket(custom_entry(url="https://api.example.com:8443/other"))
        other_host = provider_bucket(custom_entry(url="https://api.example.org/v1"))
        self.assertTrue(first.startswith("custom-"))
        self.assertEqual(len(first), 23)
        self.assertEqual(first, same_host)
        self.assertNotEqual(first, other_host)

    def test_validate_models_custom_rules(self):
        validate_models([custom_entry()])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(key="short")])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(key="gpt-custom")])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(allow_custom=False)])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(priority=0)])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(priority=1000)])
        with self.assertRaises(ValueError):
            validate_models([custom_entry(priority=True)])
        validate_models([custom_entry(enabled=False, allow_custom=False)])


class CustomAsyncTests(Base, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.setup_data()
        self.session = aiohttp.ClientSession()
        self.pool = ModelPool(self.store, self.config, self.session)
        self.signal = Signal(self.config, self.store, self.session)
        self.engine = Engine(self.store, self.config, self.pool, self.signal)

    async def asyncTearDown(self):
        await self.session.close()
        self.cleanup_data()

    async def test_inference_session_uses_public_resolver_for_custom(self):
        async with inference_session({"provider": "groq"}, self.session) as client:
            self.assertIs(client, self.session)
        async with inference_session(custom_entry(), self.session) as client:
            self.assertIsNot(client, self.session)
            self.assertIsInstance(client.connector._resolver, PublicResolver)
            self.assertIsInstance(client.cookie_jar, aiohttp.DummyCookieJar)
            self.assertFalse(client.trust_env)

    async def test_probe_custom_synthetic_success_and_caps(self):
        entry = custom_entry(enabled=False, daily_requests=2)
        self.config.update(models=[entry])
        fake = FakeSession(lambda url, kwargs: FakeResponse({
            "choices": [{"message": {"content": json.dumps({"decisions": [decision(1)]})}}],
            "usage": {"total_tokens": 42},
            "model": "gpt-custom",
        }))
        with patch("newsbot.ai.inference_session", return_value=nullcontext(fake)):
            passed, message = await probe_custom(self.config, self.store, entry)
        self.assertTrue(passed)
        self.assertIn("custom-a", message)
        self.assertIn("No Signal message sent", message)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][0], "https://api.example.com/v1/chat/completions")
        self.assertEqual(fake.calls[0][1]["headers"]["Authorization"], "Bearer " + CUSTOM_KEY)
        self.assertFalse(fake.calls[0][1]["allow_redirects"])
        self.assertNotIn(self.config.data["focus"], str(fake.calls[0][1]["json"]))
        self.assertEqual(fake.calls[0][1]["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(self.store.usage("custom-a")["requests"], 1)
        bucket = provider_bucket(entry)
        self.assertEqual(self.store.one("SELECT calls FROM allocations WHERE provider=?", (bucket,))["calls"], 1)

        self.store.set_model_state("@" + bucket, time.time() + 60, "Cooldown")
        with patch("newsbot.ai.inference_session", return_value=nullcontext(fake)):
            passed, message = await probe_custom(self.config, self.store, entry)
        self.assertFalse(passed)
        self.assertEqual(len(fake.calls), 1)

        self.store.set_model_state("@" + bucket, 0, "")
        self.store.execute("UPDATE allocations SET calls=2 WHERE provider=?", (bucket,))
        with patch("newsbot.ai.inference_session", return_value=nullcontext(fake)):
            passed, message = await probe_custom(self.config, self.store, entry)
        self.assertFalse(passed)
        self.assertIn("custom-a", message)
        self.assertEqual(len(fake.calls), 1)

        self.store.execute("UPDATE allocations SET calls=0 WHERE provider=?", (bucket,))
        self.store.count_usage("custom-a")
        with patch("newsbot.ai.inference_session", return_value=nullcontext(fake)):
            passed, message = await probe_custom(self.config, self.store, entry)
        self.assertFalse(passed)
        self.assertEqual(len(fake.calls), 1)

    async def test_priority_order_and_key_isolation(self):
        models = [
            {"name": "groq-a", "provider": "groq", "model": "openai/gpt-oss-20b", "key": "groq-key-1234", "enabled": True, "daily_requests": 10, "priority": 50},
            custom_entry("custom-low", "https://one.example.com/v1", CUSTOM_KEY, priority=30),
            custom_entry("custom-mid", "https://two.example.com/v1", OTHER_KEY, priority=10),
            custom_entry("custom-empty", "https://three.example.com/v1", "", priority=1),
        ]
        self.config.update(models=[m for m in models if m["name"] != "custom-empty"], preferred_model="auto")
        self.assertEqual([m["name"] for m in self.pool.candidates()], ["custom-mid", "custom-low", "groq-a"])
        self.config.update(preferred_model="groq-a")
        self.assertEqual([m["name"] for m in self.pool.candidates()], ["groq-a", "custom-mid", "custom-low"])
        self.assertEqual(self.pool.credentials(models[3])["key"], "")
        self.assertEqual(self.pool.credentials(dict(models[1], key=""))["key"], "")

    async def test_dashboard_model_save_edit_test_and_key_isolation(self):
        self.config.update(models=[{"name": "groq-a", "provider": "groq", "model": "openai/gpt-oss-20b", "key": "groq-secret-9999", "enabled": True, "daily_requests": 10}])
        app = create_app(self.config, self.store, self.pool, self.signal, self.engine)
        client = TestClient(TestServer(app))
        await client.start_server()
        auth = {"Authorization": "Basic " + base64.b64encode(("admin:" + self.config.data["dashboard_password"]).encode()).decode()}
        csrf = self.config.data["csrf"]
        try:
            response = await client.post("/model", headers=auth, allow_redirects=False, data={
                "csrf": csrf,
                "action": "add",
                "name": "custom-1",
                "provider": "custom",
                "base_url": CUSTOM_URL,
                "model": "gpt-custom",
                "key": CUSTOM_KEY,
                "daily_requests": "5",
                "priority": "20",
                "enabled": "on",
                "json_mode": "on",
                "allow_custom": "on",
            })
            self.assertEqual(response.status, 303)
            saved = next(m for m in self.config.data["models"] if m["name"] == "custom-1")
            self.assertEqual(saved["key"], CUSTOM_KEY)
            self.assertEqual(saved["base_url"], "https://api.example.com/v1/chat/completions")
            self.assertEqual(saved["priority"], 20)

            page = await client.get("/?page=models", headers=auth)
            self.assertEqual(page.status, 200)
            html = await page.text()
            self.assertNotIn(CUSTOM_KEY, html)
            self.assertIn("custom-1", html)

            response = await client.post("/model", headers=auth, allow_redirects=False, data={
                "csrf": csrf,
                "name": "custom-1",
                "provider": "custom",
                "base_url": CUSTOM_URL,
                "model": "gpt-custom-v2",
                "key": "",
                "daily_requests": "8",
                "priority": "15",
                "enabled": "on",
                "json_mode": "on",
                "allow_custom": "on",
            })
            self.assertEqual(response.status, 303)
            edited = next(m for m in self.config.data["models"] if m["name"] == "custom-1")
            self.assertEqual(edited["key"], CUSTOM_KEY)
            self.assertEqual(edited["model"], "gpt-custom-v2")
            self.assertEqual(edited["daily_requests"], 8)
            self.assertEqual(edited["priority"], 15)

            response = await client.post("/model", headers=auth, allow_redirects=False, data={
                "csrf": csrf,
                "name": "custom-1",
                "provider": "custom",
                "base_url": "https://other.example.com/v1",
                "model": "gpt-custom-v2",
                "key": "",
                "daily_requests": "8",
                "priority": "15",
                "enabled": "on",
                "json_mode": "on",
                "allow_custom": "on",
            })
            self.assertEqual(response.status, 400)
            self.assertEqual(next(m for m in self.config.data["models"] if m["name"] == "custom-1")["base_url"],
                             "https://api.example.com/v1/chat/completions")

            response = await client.post("/model", headers=auth, allow_redirects=False, data={
                "csrf": csrf,
                "name": "custom-1",
                "provider": "custom",
                "base_url": "https://other.example.com/v1",
                "model": "gpt-custom-v2",
                "key": OTHER_KEY,
                "daily_requests": "8",
                "priority": "15",
                "enabled": "on",
                "json_mode": "on",
                "allow_custom": "on",
            })
            self.assertEqual(response.status, 303)
            moved = next(m for m in self.config.data["models"] if m["name"] == "custom-1")
            self.assertEqual(moved["key"], OTHER_KEY)
            self.assertEqual(moved["base_url"], "https://other.example.com/v1/chat/completions")

            with patch("newsbot.web.probe_custom", AsyncMock(return_value=(True, "ok custom-1"))) as mocked:
                response = await client.post("/model", headers=auth, data={
                    "csrf": csrf,
                    "action": "test",
                    "name": "custom-1",
                })
            self.assertEqual(response.status, 200)
            mocked.assert_awaited_once()
            self.assertIn("ok custom-1", await response.text())

            response = await client.post("/model", headers=auth, data={
                "csrf": csrf,
                "action": "test",
                "name": "groq-a",
            })
            self.assertEqual(response.status, 400)
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()
