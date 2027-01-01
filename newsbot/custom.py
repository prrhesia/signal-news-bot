import hashlib
import re
from contextlib import nullcontext
from urllib.parse import urlsplit

import aiohttp

from .feeds import PublicResolver, public_url


def chat_url(value):
    error = "Use a public HTTPS API base URL or chat/completions URL without credentials, query or fragment."
    if not isinstance(value, str) or len(value) > 512 or not re.fullmatch(
        r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?(?:/[a-zA-Z0-9._~-]+)*/?", value
    ):
        raise ValueError(error)
    parts = urlsplit(value)
    host = parts.hostname
    labels = host.split(".")
    if (len(host) > 253 or not labels[-1].isalpha() or len(labels[-1]) < 2
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
            or not public_url("https://" + host) or parts.port == 0
            or any(segment in {".", ".."} for segment in parts.path.split("/"))):
        raise ValueError(error)
    origin = "https://" + host + (f":{parts.port}" if parts.port not in (443, None) else "")
    path = parts.path.rstrip("/")
    return origin + path + ("" if path.endswith("/chat/completions") else "/chat/completions")


def provider_bucket(model):
    if model["provider"] != "custom":
        return model["provider"]
    host = urlsplit(chat_url(model["base_url"])).hostname
    return "custom-" + hashlib.sha256(host.encode()).hexdigest()[:16]


def inference_session(model, default):
    if model["provider"] != "custom":
        return nullcontext(default)
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver()),
                                 cookie_jar=aiohttp.DummyCookieJar(), trust_env=False)
