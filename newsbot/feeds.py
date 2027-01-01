import asyncio
import base64
import calendar
import hashlib
import io
import ipaddress
import json
import re
import socket
import time
from collections import Counter
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import aiohttp
import feedparser
from aiohttp.abc import AbstractResolver
from bs4 import BeautifulSoup
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError

from . import native


def public_ip(address):
    return address.is_global and not address.is_multicast


def public_url(url):
    if not isinstance(url, str) or not url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        p = urlsplit(url)
        if p.scheme not in {"https", "http"} or not p.hostname or p.username is not None or p.password is not None:
            return False
        if p.port not in {None, 80, 443}:
            return False
        host = p.hostname.rstrip(".").lower()
        if not host:
            return False
        try:
            return public_ip(ipaddress.ip_address(host))
        except ValueError:
            labels = host.split(".")
            if 1 <= len(labels) <= 4 and all(
                part and (part.isascii() and part.isdigit()
                          or part.startswith(("0x", "0X")) and len(part) > 2
                          and all(c in "0123456789abcdefABCDEF" for c in part[2:]))
                for part in labels
            ):
                return False
            return ("." in host and host != "localhost"
                    and not host.endswith((".local", ".localhost", ".internal", ".home.arpa")))
    except ValueError:
        return False


class PublicResolver(AbstractResolver):
    """Validate the exact addresses used by the connector, including after redirects."""
    def __init__(self):
        self.resolver = aiohttp.resolver.ThreadedResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        addresses = await self.resolver.resolve(host, port, family)
        if not addresses or any(not public_ip(ipaddress.ip_address(a["host"])) for a in addresses):
            raise OSError("Non-public destination blocked")
        return addresses

    async def close(self):
        await self.resolver.close()


def text(html, limit=1800):
    if isinstance(html, str) and "<" not in html and "&" not in html:
        return " ".join(html[:100_000].split())[:limit]
    return " ".join(BeautifulSoup(str(html or "")[:100_000], "html.parser").get_text(" ", strip=True).split())[:limit]


def canonical_url(url):
    p = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, urlencode(query), ""))


def simple_rss(data):
    if (len(data) > 524288 or b"<rss " not in data[:128] or b"<guid" not in data
            or b"<!" in data or b"xmlns" in data or b"encoding" in data[:128] or not data.isascii()):
        return None
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError, LookupError):
        return None
    if (root.tag != "rss" or root.attrib != {"version":"2.0"} or len(root) != 1
            or root[0].tag != "channel" or root[0].attrib):
        return None
    entries = []
    for item in root[0]:
        if item.tag in {"title", "description", "link", "language", "lastBuildDate", "pubDate", "ttl", "generator"}:
            if len(item) or item.attrib:
                return None
            continue
        if item.tag != "item" or item.attrib or len(entries) >= 300:
            return None
        fields = {}
        for part in item:
            if (part.tag not in {"title", "guid", "link", "description", "pubDate"} or part.tag in fields
                    or len(part) or (part.attrib and (part.tag != "guid" or part.attrib != {"isPermaLink":"false"}))):
                return None
            value = (part.text or "").strip()
            if "<" in value or ">" in value or "&" in value or not value.isascii():
                return None
            fields[part.tag] = value
        if not all(fields.get(k) for k in ("title", "link", "guid")) or not fields["link"].startswith(("https://", "http://")):
            return None
        entry = dict(title=fields["title"], link=fields["link"], id=fields["guid"], summary=fields.get("description", ""))
        if "pubDate" in fields:
            date = fields["pubDate"]
            if not re.fullmatch(r"[A-Z][a-z]{2}, [0-9]{2} [A-Z][a-z]{2} [0-9]{4} [0-9:]{8} GMT", date):
                return None
            try:
                entry["published_parsed"] = parsedate_to_datetime(date).utctimetuple()
            except (ValueError, OverflowError, TypeError):
                return None
        entries.append(entry)
    return SimpleNamespace(version="rss20", entries=entries) if entries else None


NATIVE_ENTRY_TAG = re.compile(rb"<(?:item|entry)(?=[\s>/])", re.I)
NATIVE_DATE_OPEN = re.compile(rb"<(?:pubDate|published|updated)(?=[\s>/])", re.I)
NATIVE_DATE_TAG = re.compile(rb"<(?:pubDate|published|updated)(?:\s[^>]*)?>([^<]*)</", re.I)
NATIVE_RFC2822 = re.compile(rb"^[A-Z][a-z]{2},\s+\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4}\s+\d{2}:\d{2}:\d{2}\s+(?:GMT|[+-]\d{4})$")
NATIVE_ISO8601 = re.compile(rb"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$")


def native_feed(base, data):
    head = data[:1024].lower()
    if not native.SERVICE.is_file() or b"<!doctype" in head or b"<!entity" in head:
        return None
    expected = len(NATIVE_ENTRY_TAG.findall(data))
    if expected == 0 or expected > 300:
        return None
    date_count = 0
    for match in NATIVE_DATE_TAG.finditer(data):
        date_count += 1
        stamp = match.group(1).strip()
        if stamp and not (NATIVE_RFC2822.match(stamp) or NATIVE_ISO8601.match(stamp)):
            return None
    if date_count != len(NATIVE_DATE_OPEN.findall(data)):
        return None
    items = native.ingest_feed(base, data, True, int(time.time()), 87600)
    if not items or len(items) != expected:
        return None
    return SimpleNamespace(version="crimson", native_items=items)


def parse_download(data):
    return simple_rss(data) or feedparser.parse(io.BytesIO(data))


def parse_opml(data):
    if len(data) > 3_000_000:
        raise ValueError("OPML file exceeds 3 MB")
    try:
        root = ElementTree.fromstring(data)
    except (ParseError, DefusedXmlException):
        raise ValueError("Malformed or unsafe OPML XML") from None
    if root.tag.lower() != "opml":
        raise ValueError("Expected an OPML subscription export.")
    result = {}
    for node in root.iter("outline"):
        url = node.get("xmlUrl", "").strip()
        if url:
            if not public_url(url):
                raise ValueError("Only public HTTP(S) feed URLs on ports 80/443 are allowed.")
            result[url] = (node.get("title") or node.get("text") or url)[:250]
    if not result or len(result) > 3000:
        raise ValueError("OPML must contain between 1 and 3000 feeds.")
    return list(result.items())


@asynccontextmanager
async def public_response(session, url, headers=None, allowed=None):
    for _ in range(6):
        if not public_url(url) or allowed is not None and not allowed(url):
            raise ValueError("Feed or media destination blocked")
        async with session.get(url, headers=headers, allow_redirects=False) as r:
            if r.status in {301, 302, 303, 307, 308}:
                location = r.headers.get("Location")
                if not location:
                    raise ValueError("Redirect has no destination")
                url = urljoin(url, location)
                headers = None
                continue
            yield r, url
            return
    raise ValueError("Too many redirects")


async def fetch_public(session, url, headers=None, max_bytes=3_000_000, final_url=False, *, allowed=None):
    async with public_response(session, url, headers, allowed) as (r, url):
        if r.status != 304:
            r.raise_for_status()
        data = bytearray()
        if r.status != 304:
            if (getattr(r, "content_length", None) or 0) > max_bytes:
                raise ValueError("Response exceeds size limit")
            async for chunk in r.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("Feed exceeds size limit")
        result = r.status, bytes(data), {k.lower(): v for k, v in r.headers.items()}
        return (*result, url) if final_url else result


FEED_HEADERS = {"User-Agent": "SignalNewsBot/1.0 (RSS reader)", "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"}
IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
VIDEO_TYPES = {"video/mp4", "application/mp4"}
MAX_IMAGES = 4
MAX_VIDEO_URLS = 3
GENERIC_IMAGE = re.compile(r"(?:^|[/_.-])(?:logo|avatar|icon|favicon|pixel|spacer|placeholder|tracking)(?:[/_.-]|$)", re.I)
STATUS_PATH = re.compile(r"/[A-Za-z0-9_]{1,60}/status/([0-9]{1,24})/?")


def signalled_feed_url(url):
    if len(url) > 1800 or not public_url(url):
        return False
    parts = urlsplit(url)
    secret_keys = {"key", "apikey", "accesskey", "awsaccesskeyid", "token", "accesstoken", "authtoken",
                   "idtoken", "oauthtoken", "password", "pass", "secret", "clientsecret", "privatekey",
                   "auth", "bearer", "jwt", "hmac", "sig", "sas", "sv", "se", "sp",
                   "signature", "oauthsignature", "credential", "session", "sessionid", "sessionkey"}
    return not parts.fragment and not any(
        "".join(c for c in key.casefold() if c.isalnum()) in secret_keys or key.casefold().startswith(("x-amz-", "x-goog-"))
        for key, _ in parse_qsl(parts.query.replace(";", "&"), keep_blank_values=True))


def image_candidate(candidate, base_url):
    size = str(candidate.get("length") or candidate.get("filesize") or "")
    if size.isdecimal() and (len(size)>10 or int(size)>1_000_000):
        return ""
    try:
        url = urljoin(base_url, candidate.get("url") or candidate.get("href") or candidate.get("src") or "")
    except (ValueError, TypeError):
        return ""
    if url == base_url or len(url) > 1800 or not public_url(url) or GENERIC_IMAGE.search(urlsplit(url).path):
        return ""
    for dimension in ("height", "width"):
        value = str(candidate.get(dimension, ""))
        if value.isascii() and value.isdigit() and len(value) <= 5 and int(value) < 100:
            return ""
    return url


def feed_images(entry, base_url):
    urls = {}
    for key in ("media_content", "enclosures"):
        for candidate in entry.get(key, [])[:12]:
            mime = str(candidate.get("type", "")).lower()
            medium = candidate.get("medium")
            if mime and mime not in IMAGE_TYPES or medium and medium != "image" or candidate.get("expression") == "sample":
                continue
            if key == "enclosures" and mime not in IMAGE_TYPES:
                continue
            if url := image_candidate(candidate, base_url):
                urls.setdefault(canonical_url(url), url)
    # Thumbnails can represent a video or a feed-wide logo. Use an item
    # thumbnail only as a fallback, never alongside its full-sized image.
    if not urls and not (entry.get("media_content") or entry.get("enclosures")):
        for candidate in entry.get("media_thumbnail", [])[:4]:
            if url := image_candidate(candidate, base_url):
                urls[canonical_url(url)] = url
                break
    return list(urls.values())[:MAX_IMAGES]


def item_images(item):
    try:
        urls = json.loads(item["image_urls"]) if item["image_urls"] else [item["image_url"]]
    except (TypeError, ValueError):
        return []
    return [url for url in urls[:MAX_IMAGES] if isinstance(url, str) and url] if isinstance(urls, list) else []


def safe_video_url(value, base_url, declared=False):
    if not isinstance(value, str) or not value:
        return ""
    try:
        url = urljoin(base_url, value.strip())
        if signalled_feed_url(url) and url != base_url and (declared or urlsplit(url).path.lower().endswith(".mp4")):
            return url
    except (ValueError, TypeError):
        pass
    return ""


def video_source_url(value, base_url, content_type):
    mime = str(content_type or "").partition(";")[0].strip().lower()
    if mime and mime not in VIDEO_TYPES | {"application/octet-stream", "video/*"}:
        return ""
    return safe_video_url(value, base_url, mime in VIDEO_TYPES)


def video_candidates(entry, base_url):
    urls = {}
    for key in ("media_content", "enclosures"):
        for candidate in entry.get(key, [])[:12]:
            size = str(candidate.get("length") or candidate.get("filesize") or "")
            if size.isdecimal() and (len(size) > 10 or int(size) > 10_000_000):
                continue
            if candidate.get("medium") not in {None, "", "video"} or candidate.get("expression") == "sample":
                continue
            value = candidate.get("url") or candidate.get("href")
            mime = candidate.get("type")
            # Media RSS may specify only medium=video on an extensionless
            # CDN URL. The download still needs a valid MIME, MP4 and video track.
            if candidate.get("medium") == "video" and not mime and isinstance(value, str):
                if value.partition("?")[0].lower().endswith((".m3u8", ".mpd", ".webm")):
                    continue
                mime = "video/mp4"
            if url := video_source_url(value, base_url, mime):
                urls.setdefault(canonical_url(url), url)
    return list(urls.values())[:MAX_VIDEO_URLS]


def own_status_url(url, base):
    if not signalled_feed_url(url) or not signalled_feed_url(base):
        return False
    path, origin = urlsplit(url), urlsplit(base)
    own, candidate = STATUS_PATH.fullmatch(origin.path), STATUS_PATH.fullmatch(path.path)
    return bool(own and candidate and own[1] == candidate[1] and path.hostname == origin.hostname
                and (origin.scheme != "https" or path.scheme == "https"))


def inline_media(html, url, base_url):
    photos, clips, posters = {}, {}, set()
    page = ""
    same_feed = urlsplit(url).hostname == urlsplit(base_url).hostname
    looks_nitter = same_feed and bool(STATUS_PATH.fullmatch(urlsplit(url).path))
    if looks_nitter:
        for anchor in html.select("a[href]", limit=24):
            if anchor.find_parent(["blockquote", "aside"]) or anchor.find_parent(class_="quote"):
                continue
            link = anchor["href"]
            if own_status_url(urljoin(url, link), url) and anchor.get_text(strip=True).casefold() in {"video", "watch video", "▶"}:
                page = url
            if clip := safe_video_url(link, url):
                clips.setdefault(canonical_url(clip), clip)
    for tag in html.find_all("video", limit=4):
        if tag.find_parent(["blockquote", "aside"]) or tag.find_parent(class_="quote"):
            continue
        if poster := image_candidate({"src": tag.get("poster")}, url):
            posters.add(canonical_url(poster))
        for source in [tag, *tag.find_all("source", src=True, limit=4)]:
            if clip := video_source_url(source.get("src"), url, source.get("type")):
                clips.setdefault(canonical_url(clip), clip)

    for tag in html.find_all("img", src=True, limit=12):
        if tag.find_parent(["blockquote", "aside", "video"]) or tag.find_parent(class_="quote") or not (candidate := image_candidate(tag, url)):
            continue
        key = canonical_url(candidate)
        if key in posters:
            continue
        anchor = tag.find_parent("a", href=True)
        nitter_photo = (looks_nitter and urlsplit(candidate).hostname == urlsplit(url).hostname
                        and urlsplit(candidate).path.startswith("/pic/"))
        if nitter_photo and not anchor and re.search(r"(?:ext_tw|amplify|tweet)_video_thumb", key, re.I):
            page = url
            posters.add(key)
            continue
        if anchor:
            try:
                link = canonical_url(urljoin(url, anchor["href"]))
            except (ValueError, TypeError):
                continue
            # Upstream Nitter puts only a same-status thumbnail in ordinary video RSS entries.
            if (nitter_photo and own_status_url(link, url) and (
                    anchor.get_text(" ", strip=True).casefold() == "video" or
                    re.search(r"(?:ext_tw_video_thumb|amplify_video_thumb|tweet_video_thumb)", key, re.I))):
                page = url
                posters.add(key)
                continue
            if (nitter_photo and urlsplit(link).hostname == urlsplit(url).hostname
                    and urlsplit(link).path.startswith("/pic/") and public_url(link)):
                candidate = key = link
            elif link not in {url, key}:
                continue
        gallery = tag.find_parent(class_="gallery")
        if gallery is None:
            # Sibling figures inside the same explicit article are a gallery
            # even without a publisher-specific gallery class.
            figure = tag.find_parent("figure")
            if figure is not None and figure.parent and figure.parent.name == "article":
                gallery = figure.parent
        photos.setdefault(key, (candidate, nitter_photo, gallery))
    identified = [v for v in photos.values() if v[1]]
    if len(identified) < 2:
        identified = [v for v in photos.values() if v[2] is not None]
        if not identified or any(v[2] is not identified[0][2] for v in identified):
            identified = []
    result = identified if len(identified) >= 2 else list(photos.values()) if len(photos) == 1 else []
    return [v[0] for v in result], list(clips.values()), page, posters


def item_videos(item):
    try:
        clips = json.loads(item.get("video_urls") or "[]")
    except (TypeError, ValueError):
        clips = []
    return ([url for url in clips[:MAX_VIDEO_URLS] if isinstance(url, str) and signalled_feed_url(url)]
            if isinstance(clips, list) else []), item.get("video_page") or ""


async def fetch_image(session, url):
    try:
        async with asyncio.timeout(12):
            status, data, headers = await fetch_public(session, url, {"Accept": ", ".join(sorted(IMAGE_TYPES))}, 1_000_000)
        mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        magic = {"image/jpeg": data.startswith(b"\xff\xd8\xff"),
                 "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
                 "image/gif": data.startswith((b"GIF87a", b"GIF89a")),
                 "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
        if status == 200 and magic.get(mime):
            return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    except (aiohttp.ClientError, TimeoutError, ValueError):
        pass
    return None


class FeedWorker:
    def __init__(self, store, config, session):
        self.store, self.config, self.session = store, config, session
        self.fingerprints = {}
        self.review_ready = asyncio.Event()
        self.delivery_ready = asyncio.Event()

    def current(self, feed):
        return self.store.one("SELECT id FROM feeds WHERE id=? AND enabled=1 AND removed=0 AND revision=?",
                              (feed["id"], feed.get("revision", 0)))

    async def subscribe(self, url, still_allowed):
        if not signalled_feed_url(url):
            return "⚠️ Use a public RSS or Atom URL without credentials."
        row = self.store.one("SELECT * FROM feeds WHERE url=?", (url,))
        if row and not row["removed"]:
            return f"ℹ️ Already subscribed as #{row['id']}."
        try:
            async with asyncio.timeout(25):
                status, data, headers, base_url = await fetch_public(self.session, url, FEED_HEADERS, final_url=True)
                parsed = await asyncio.to_thread(feedparser.parse, io.BytesIO(data))
            if status != 200 or not parsed.version or (parsed.bozo and not parsed.entries):
                return "⚠️ The server did not return readable RSS or Atom."
            if not still_allowed():
                return "⚠️ Group or maintenance settings changed; feed was not added."
            title = text(parsed.feed.get("title", ""), 150) or "RSS feed"
            now = time.time()
            with self.store.db:
                inserted = self.store.db.execute("""INSERT INTO feeds(url,title,interval) VALUES(?,?,?)
                    ON CONFLICT(url) DO UPDATE SET title=excluded.title,removed=0,enabled=1,
                    initialized=0,revision=revision+1 WHERE removed=1""", (url, title, self.config.data["poll_seconds"]))
                feed = self.store.one("SELECT * FROM feeds WHERE url=?", (url,))
                if not inserted.rowcount:
                    return f"ℹ️ Already subscribed as #{feed['id']}."
                self.ingest(feed, parsed, headers, now, base_url)
                self.store.db.execute("UPDATE feeds SET checked=?,next_poll=?+CASE WHEN priority=1 THEN 60 ELSE interval END,failures=0,error='' WHERE id=?",
                                      (now, now, feed["id"]))
            return f"✅ Added feed #{feed['id']}. Existing entries won’t be posted."
        except aiohttp.ClientResponseError as exc:
            return f"⚠️ Feed server returned HTTP {exc.status}; nothing was added."
        except TimeoutError:
            return "⚠️ Feed check timed out; nothing was added."
        except (ValueError, aiohttp.ClientError):
            return "⚠️ Feed was unreachable, unsafe, or too large; nothing was added."

    async def download(self, url, headers, previous=None):
        async with asyncio.timeout(25):
            status, data, response, base = await fetch_public(self.session, url, headers, final_url=True)
            if status == 304:
                return None, response, base, previous
            digest = (base,hashlib.sha256(data).digest())
            parsed = None if digest == previous else (
                simple_rss(data) or native_feed(base, data)
                or await asyncio.to_thread(feedparser.parse, io.BytesIO(data)))
            return parsed, response, base, digest

    async def poll(self, feed):
        headers = dict(FEED_HEADERS)
        if feed["etag"]:
            headers["If-None-Match"] = feed["etag"]
        if feed["modified"]:
            headers["If-Modified-Since"] = feed["modified"]
        try:
            shared = getattr(self, "shared", None)
            identity = (feed["id"], feed.get("revision",0))
            previous = self.fingerprints.get(identity) if feed["initialized"] else None
            if shared is None:
                result = await self.download(feed["url"], headers, previous)
            else:
                key = (feed["url"], feed["etag"], feed["modified"], previous)
                result = await shared.fetch(key, self.download, feed["url"], headers, previous)
            parsed, response_headers, base_url, digest = result
            if parsed is not None:
                if not parsed.version:
                    raise ValueError("Response is not a recognized RSS/Atom feed")
                if not self.current(feed):
                    return
                with self.store.db:
                    self.ingest(feed, parsed, response_headers, time.time(), base_url)
                    now = time.time()
                    self.store.db.execute("UPDATE feeds SET checked=?,next_poll=?+CASE WHEN priority=1 THEN 60 ELSE interval END,failures=0,error='' WHERE id=?",
                                          (now, now, feed["id"]))
                if len(self.fingerprints) >= 4096:
                    self.fingerprints.clear()
                self.fingerprints[identity] = digest
                return
            if not self.current(feed):
                return
            now = time.time()
            self.store.execute("UPDATE feeds SET checked=?,next_poll=?+CASE WHEN priority=1 THEN 60 ELSE interval END,failures=0,error='' WHERE id=?",
                               (now, now, feed["id"]))
        except Exception as exc:
            if not self.current(feed):
                return
            # Do not persist arbitrary exception strings containing URLs/credentials.
            error = f"HTTP {exc.status}" if isinstance(exc, aiohttp.ClientResponseError) else type(exc).__name__
            failures = feed["failures"] + 1
            now = time.time()
            self.store.execute("UPDATE feeds SET checked=?,next_poll=?+MAX(interval,MIN(3600,interval*?)),failures=?,error=? WHERE id=?",
                                (now, now, 2 ** min(failures, 4), failures, error, feed["id"]))

    def ingest_native(self, feed, items, response_headers, now):
        inserts = []
        images, videos = {}, {}
        pending_urls = set()
        cutoff = now - self.config.data["max_age_hours"] * 3600
        for entry in items[:300]:
            url = entry["url"]
            title = entry["title"]
            if not title or not public_url(url) or url in pending_urls:
                continue
            pending_urls.add(url)
            guid = entry["id"][:2000]
            if self.store.one("SELECT id FROM items WHERE url=? OR (feed_id=? AND guid=?) LIMIT 1", (url, feed["id"], guid)) or self.store.seen_article(feed["id"], guid, url):
                continue
            published = entry["published"]
            state = "queued" if feed["initialized"] else "baseline"
            if published < cutoff or published > now + 900:
                state = "expired"
            inserts.append((feed["id"], guid, url, title, entry["description"], published, now, state))
            images[url] = [image for image in entry["images"][:MAX_IMAGES] if public_url(image)]
            clips = [clip for clip in entry["videos"][:MAX_VIDEO_URLS] if signalled_feed_url(clip)]
            page = entry["video_page"] if signalled_feed_url(entry["video_page"]) else ""
            videos[url] = (clips, page)
        c = self.config.data
        setting = self.store.one("SELECT instant FROM feeds WHERE id=?", (feed["id"],))
        route = ("emergency" if c["emergency"] else "instant" if setting and setting["instant"] else "") if c["group_id"] else ""
        self.store.insert_items(inserts, images, transaction=False, route=route, videos=videos,
                                rules=self.config.rules_key() if route else "", preview=c["mode"] == "preview")
        self.store.db.execute("UPDATE feeds SET etag=?,modified=?,initialized=1 WHERE id=?",
                              (response_headers.get("etag", ""), response_headers.get("last-modified", ""), feed["id"]))
        if any(row[-1] == "queued" for row in inserts):
            (self.delivery_ready if route else self.review_ready).set()

    def ingest(self, feed, parsed, response_headers, now, base_url):
        if getattr(parsed, "version", "") == "crimson":
            self.ingest_native(feed, parsed.native_items, response_headers, now)
            return
        inserts = []
        pending_urls = set()
        images, videos = {}, {}
        claims, video_claims = Counter(), Counter()
        for entry in parsed.entries[:300]:
            title = text(entry.get("title", ""), 500)
            try:
                url = canonical_url(urljoin(base_url, entry.get("link", ""))) if entry.get("link") else ""
            except (ValueError, TypeError):
                continue
            if not title or not public_url(url) or url in pending_urls:
                continue
            pending_urls.add(url)
            entry_images = feed_images(entry, base_url)
            claims.update(canonical_url(image) for image in entry_images)
            entry_videos = video_candidates(entry, base_url)
            video_claims.update(canonical_url(clip) for clip in entry_videos)
            guid = str(entry.get("id") or url or title)[:2000]
            if self.store.one("SELECT id FROM items WHERE url=? OR (feed_id=? AND guid=?) LIMIT 1", (url, feed["id"], guid)) or self.store.seen_article(feed["id"], guid, url):
                continue
            summary = entry.get("summary", "") or next((c.get("value", "") for c in entry.get("content", [])), "")
            date = entry.get("published_parsed") or entry.get("updated_parsed")
            try:
                published = calendar.timegm(date) if date else now
            except (ValueError, OverflowError, TypeError):
                published = now
            state = "queued" if feed["initialized"] else "baseline"
            if published < now - self.config.data["max_age_hours"] * 3600 or published > now + 900:
                state = "expired"
            snippet = str(summary)[:100_000]
            if "<" in snippet:
                html = BeautifulSoup(snippet, "html.parser")
                description = " ".join(html.get_text(" ", strip=True).split())[:1800]
                inline_photos, inline_clips, nitter_page, posters = inline_media(html, url, base_url)
            else:
                description = text(snippet)
                inline_photos, inline_clips, nitter_page, posters = [], [], "", set()
            inserts.append((feed["id"], guid, url, title, description, published, now, state))
            # Many Atom/RSS publishers keep rich attachments in content:encoded
            # and provide only a plain teaser in summary.
            for block in (entry.get("content") or [])[:2]:
                value = block.get("value") or ""
                if value == summary or not re.search(r"<(?:img|video)\b", value[:100_000], re.I):
                    continue
                richer = BeautifulSoup(value[:100_000], "html.parser")
                p, v, page, excluded = inline_media(richer, url, base_url)
                inline_photos = list(dict.fromkeys(inline_photos + p))
                inline_clips = list(dict.fromkeys(inline_clips + v))
                nitter_page = nitter_page or page
                posters.update(excluded)
            if inline_photos:
                existing_images = {canonical_url(image) for image in entry_images}
                extra_photos = {canonical_url(image): image for image in inline_photos
                                if canonical_url(image) not in existing_images}
                claims.update(extra_photos.keys())
                entry_images += list(extra_photos.values())
            existing_clips = {canonical_url(clip) for clip in entry_videos}
            extra_clips = {canonical_url(clip): clip for clip in inline_clips if canonical_url(clip) not in existing_clips}
            video_claims.update(extra_clips.keys())
            images[url] = [image for image in entry_images if canonical_url(image) not in posters][:MAX_IMAGES]
            videos[url] = (entry_videos + list(extra_clips.values()), nitter_page)
        # Ambiguous media claimed by multiple entries in the same fetch is not
        # proof it belongs to either story. Omit it instead of guessing.
        images = {url: [image for image in urls if claims[canonical_url(image)] == 1]
                  for url, urls in images.items()}
        videos = {url: ([clip for clip in clips if video_claims[canonical_url(clip)] == 1][:MAX_VIDEO_URLS], page)
                  for url, (clips, page) in videos.items()}
        c = self.config.data
        setting = self.store.one("SELECT instant FROM feeds WHERE id=?", (feed["id"],))
        route = ("emergency" if c["emergency"] else "instant" if setting and setting["instant"] else "") if c["group_id"] else ""
        self.store.insert_items(inserts, images, transaction=False, route=route, videos=videos,
                                rules=self.config.rules_key() if route else "", preview=c["mode"] == "preview")
        self.store.db.execute("UPDATE feeds SET etag=?,modified=?,initialized=1 WHERE id=?",
                              (response_headers.get("etag", ""), response_headers.get("last-modified", ""), feed["id"]))
        if any(row[-1] == "queued" for row in inserts):
            (self.delivery_ready if route else self.review_ready).set()

    async def run(self):
        active = {}
        try:
            while True:
                was_busy = bool(active)
                for task in list(active):
                    if task.done():
                        task.result()
                        del active[task]
                if getattr(self, "disabled", lambda: False)():
                    await asyncio.sleep(3)
                    continue
                busy = set(active.values())
                due = self.store.rows("SELECT * FROM feeds WHERE enabled=1 AND next_poll<=? ORDER BY next_poll - 15 * priority,id LIMIT 6", (time.time(),))
                for feed in due:
                    if len(active) >= 5:
                        break
                    if feed["id"] not in busy:
                        active[asyncio.create_task(self.poll(feed))] = feed["id"]
                if active:
                    await asyncio.wait(active, timeout=3, return_when=asyncio.FIRST_COMPLETED)
                else:
                    await asyncio.sleep(0.05 if was_busy else 3)
        finally:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
