"""Asynchronous, scope-aware crawl engine."""

from __future__ import annotations

import argparse
import asyncio
import codecs
import re
import socket
import time
from collections import Counter
from collections.abc import Awaitable
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from urlfckr.console import Console
from urlfckr.extractor import UNVERIFIED_ORIGINS, extract, is_directory_listing, resolve
from urlfckr.media import classify
from urlfckr.report import pack_body
from urlfckr.scope import Scope, normalize_url
from urlfckr.session import load_session, save_session

DESTRUCTIVE_URL = re.compile(r"(?i)(log[-_]?out|sign[-_]?out|log[-_]?off|delete|remove|destroy|unsubscribe|deactivate)")
MAX_BODY_BYTES = 20 * 1024 * 1024
MAX_SOURCES = 5
META_CHARSET = re.compile(rb"""(?i)<meta[^>]+charset\s*=\s*["']?([\w.:-]+)""")
RETRIES = 2
MAX_STORED_TOTAL = 100 * 1024 * 1024
TEXT_TYPES = ("text/", "html", "json", "javascript", "xml")
AUTOSAVE_SECONDS = 30
LISTING_SORT_QUERY = re.compile(r"C=[NMSD];O=[AD]")
SAVED_OPTIONS = ("d", "m", "w", "r", "t", "a", "k", "nd", "html", "pdf")
SKIPPED_EXTENSIONS = frozenset({
    ".7z", ".avi", ".avif", ".bmp", ".bz2", ".css", ".csv", ".dmg", ".doc", ".docx", ".eot", ".exe",
    ".flac", ".gif", ".gz", ".ico", ".iso", ".jpeg", ".jpg", ".js", ".json", ".map", ".mjs", ".mov",
    ".mp3", ".mp4", ".ogg", ".otf", ".pdf", ".png", ".ppt", ".pptx", ".rar", ".svg", ".tar", ".tif",
    ".tiff", ".ttf", ".txt", ".wav", ".webm", ".webp", ".woff", ".woff2", ".xls", ".xlsx", ".xml", ".zip",
})


def decode_body(body: bytes, declared: str | None) -> str:
    """Decode with the declared or meta charset, else UTF-8 with a Windows-1252 fallback."""
    if not declared and (match := META_CHARSET.search(body[:4096])):
        declared = match.group(1).decode("ascii")
    if declared:
        try:
            return body.decode(codecs.lookup(declared).name, errors="replace")
        except LookupError:
            pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", errors="replace")


class RateLimiter:
    """Enforce a minimum interval between requests across all workers."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = time.monotonic() + self.interval

    def pause(self, seconds: float) -> None:
        self._next = max(self._next, time.monotonic() + seconds)


class Crawler:
    def __init__(
        self,
        args: argparse.Namespace,
        headers: dict[str, str],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.args = args
        self.headers = headers
        self.transport = transport
        self.console = Console()
        state = load_session(args.session) if args.session else None
        self.resumed = bool(state)
        self.limiter = RateLimiter(args.r)
        self.queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        self.urls: dict[str, str] = {}
        self.pending: dict[str, int] = {}
        self.failed: dict[str, list] = {}
        self.subdomains: dict[str, dict] = {}
        self.responses: dict[str, dict] = {}
        self.listings: list[str] = []
        self.kinds: dict[str, str] = {}
        self.sources: dict[str, list] = {}
        self.unverified: set[str] = set()
        self.rejected: set[str] = set()
        self.capture = args.html is not None
        self.stored_bytes = 0
        self.first_error = ""
        self.requested = 0
        self.stopped = asyncio.Event()
        if state:
            self._restore(state)
        else:
            self.title = args.u or args.l
            self.used_headers = bool(headers)
            self.header_host, self.scope, self.seeds = self._resolve_target()

    @property
    def statuses(self) -> Counter[int]:
        return Counter(int(value) for value in self.urls.values() if value.isdigit())

    @property
    def errors(self) -> Counter[str]:
        return Counter(name for _, name in self.failed.values())

    @property
    def analyzed(self) -> int:
        return sum(self.statuses.values()) + len(self.failed)

    @property
    def excluded(self) -> int:
        return sum(value == "skipped unsafe" for value in self.urls.values())

    @property
    def confirmed(self) -> dict[str, str]:
        """URLs to report, leaving out form targets that were never confirmed to exist."""
        return {url: status for url, status in self.urls.items() if url not in self.unverified}

    @property
    def pdfs(self) -> list[str]:
        return sorted(url for url in self.confirmed if (self.kinds.get(url) or classify(url)) == "pdf")

    def _restore(self, state: dict) -> None:
        """Reload a saved scan and queue what was left, including failed requests."""
        self.title = state["title"]
        self.used_headers = state["used_headers"]
        self.header_host = state["header_host"]
        self.scope = Scope(**state["scope"])
        self.seeds = []
        self.urls = state["urls"]
        self.subdomains = state["subdomains"]
        self.responses = state.get("responses", {})
        self.listings = state.get("listings", [])
        self.kinds = state.get("kinds", {})
        self.sources = state.get("sources", {})
        self.unverified = set(state.get("unverified", []))
        self.rejected = set(state.get("rejected", []))
        self.stored_bytes = sum(len(item["body"]) for item in self.responses.values())
        self.pending = state["pending"] | {url: depth for url, (depth, _) in state["failed"].items()}
        for url in self.pending:
            self.urls[url] = "pending"
        self.requested = sum(self.statuses.values())
        for url, depth in self.pending.items():
            self.queue.put_nowait((url, depth))

    def save(self) -> None:
        """Write the current progress. Custom headers are never stored."""
        if not self.args.session:
            return
        options = {name: getattr(self.args, name) for name in SAVED_OPTIONS if hasattr(self.args, name)}
        save_session(self.args.session, {
            "options": options,
            "title": self.title,
            "header_host": self.header_host,
            "used_headers": self.used_headers,
            "scope": self.scope.to_dict(),
            "urls": self.urls,
            "pending": self.pending,
            "failed": self.failed,
            "subdomains": self.subdomains,
            "responses": self.responses,
            "listings": self.listings,
            "kinds": self.kinds,
            "sources": self.sources,
            "unverified": sorted(self.unverified),
            "rejected": sorted(self.rejected),
        })

    async def _autosave(self) -> None:
        while True:
            await asyncio.sleep(AUTOSAVE_SECONDS)
            self.save()

    def _resolve_target(self) -> tuple[str | None, Scope, list[str]]:
        """Return the header recipient, the scope and the starting URLs.

        A recipient of None means every host in the scope list gets the custom headers.
        """
        args = self.args
        target = normalize_url(args.u) if args.u else None
        if args.u and target is None:
            raise ValueError("The target must be a valid http:// or https:// URL")
        if not target and not args.l:
            raise ValueError("-u or -l is required")

        host = urlsplit(target).hostname if target else None
        if not args.l:
            return host, Scope.for_target(host), [target]
        lines = Path(args.l).read_text(encoding="utf-8-sig").splitlines()
        scope, seeds = Scope.from_entries(lines)
        if target:
            if not scope.contains(host):
                raise ValueError("The target host is outside the scope list")
            seeds = list(dict.fromkeys([target, *seeds]))
        return None, scope, seeds

    def stop(self) -> None:
        if not self.stopped.is_set():
            self.stopped.set()
            self.console.log("INTERRUPTED", "Stopping...", "warning")

    def add(self, url: str, origin: str, depth: int, source: str = "", literal: str = "") -> None:
        """Register the host of a URL and schedule the URL if it may be requested."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        self._register_subdomain(host)
        if not self.scope.contains(host):
            return
        if self.capture and source:
            entries = self.sources.setdefault(url, [])
            if origin != "parent":
                entries[:] = [entry for entry in entries if entry[1] != "parent"]
            if (origin != "parent" or not entries) and len(entries) < MAX_SOURCES and [source, origin, literal] not in entries:
                entries.append([source, origin, literal])
        if url in self.urls:
            if url in self.unverified and origin not in UNVERIFIED_ORIGINS:
                self.unverified.discard(url)
                self._add_parent(url, self.pending.get(url, depth))
            return
        if origin in UNVERIFIED_ORIGINS:
            if url in self.rejected:
                return
            self.unverified.add(url)
        if Path(parts.path).suffix.lower() in SKIPPED_EXTENSIONS:
            self.urls[url] = "not requested"
        elif self.args.d and depth > self.args.d:
            self.urls[url] = "max depth"
        elif DESTRUCTIVE_URL.search(url):
            self.urls[url] = "skipped unsafe"
        else:
            self.urls[url] = "pending"
            self.pending[url] = depth
            self.queue.put_nowait((url, depth))
        if url not in self.unverified:
            self._add_parent(url, depth)

    def _verify(self, url: str, depth: int) -> None:
        """Keep a form target only if the server shows that it exists."""
        if url not in self.unverified:
            return
        self.unverified.discard(url)
        if self.urls[url] not in ("404", "410", "error"):
            self._add_parent(url, depth)
            return
        self.rejected.add(url)
        for records in (self.urls, self.responses, self.sources, self.kinds, self.failed):
            records.pop(url, None)

    def _add_parent(self, url: str, depth: int) -> None:
        """Schedule the directory that contains a URL, which in turn schedules its own."""
        parts = urlsplit(url)
        if parts.query and parts.path.endswith("/"):
            path = parts.path
        elif parts.path != "/":
            path = f"{parts.path.rstrip('/').rsplit('/', 1)[0]}/"
        else:
            return
        self.add(urlunsplit((parts.scheme, parts.netloc, path, "", "")), "parent", depth, url)

    def _register_subdomain(self, host: str) -> None:
        if host in self.subdomains or not self.scope.is_subdomain(host):
            return
        in_scope = self.scope.contains(host)
        self.subdomains[host] = {"in_scope": in_scope, "addresses": []}
        suffix = "" if in_scope else " (out of scope)"
        self.console.log("SUBDOMAIN", f"{host}{suffix}", "success" if in_scope else "warning")

    async def _fetch(self, client: httpx.AsyncClient, url: str, depth: int) -> None:
        whole_scope = self.header_host is None
        headers = self.headers if whole_scope or urlsplit(url).hostname == self.header_host else {}
        for attempt in range(RETRIES + 1):
            await self.limiter.wait()
            client.cookies.clear()
            async with client.stream("GET", url, headers=headers) as response:
                status = response.status_code
                if status in (429, 503) and attempt < RETRIES:
                    delay = self._retry_delay(response.headers, attempt)
                    self.limiter.pause(delay)
                    self.console.log(str(status), f"Backing off {delay:.0f}s: {url}", "warning")
                    continue
                self.urls[url] = str(status)
                content_type = response.headers.get("content-type", "").lower()
                parse = 200 <= status < 300 and "html" in content_type
                if kind := classify(url, content_type) if 200 <= status < 300 else "":
                    self.kinds[url] = kind
                textual = not content_type or any(kind in content_type for kind in TEXT_TYPES)
                body = bytearray()
                if parse or (self.capture and textual):
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) >= MAX_BODY_BYTES:
                            break
            text = decode_body(bytes(body), response.charset_encoding)
            if self.capture:
                self._record(url, response, text, textual)
            if 300 <= status < 400:
                location = resolve(url, response.headers.get("location", ""))
                if location:
                    self.add(location, "redirect", depth, url, response.headers["location"])
            elif parse:
                listing = is_directory_listing(text)
                if listing:
                    self.listings.append(url)
                    self.console.log("LISTING", url, "warning")
                for link, origin, literal in extract(url, text):
                    if not (listing and LISTING_SORT_QUERY.fullmatch(urlsplit(link).query)):
                        self.add(link, origin, depth + 1, url, literal)
            return

    def _record(self, url: str, response: httpx.Response, text: str, textual: bool) -> None:
        """Keep a response for the report, within the total size budget."""
        status_line = f"{response.http_version} {response.status_code} {response.reason_phrase}"
        head = "\n".join([status_line, *(f"{name}: {value}" for name, value in response.headers.multi_items())])
        body = pack_body(text) if textual else ""
        note = ""
        if not textual:
            note = "Binary content is not stored."
        elif self.stored_bytes + len(body) > MAX_STORED_TOTAL:
            body, note = "", "Body omitted: the report reached its maximum size."
        elif response.num_bytes_downloaded >= MAX_BODY_BYTES:
            note = "Body truncated at 20 MB."
        self.stored_bytes += len(body)
        self.responses[url] = {"head": head, "body": body, "note": note}

    @staticmethod
    def _retry_delay(headers: httpx.Headers, attempt: int) -> float:
        value = headers.get("retry-after", "")
        if value.isdigit():
            return min(float(value), 120.0)
        try:
            return min(max(parsedate_to_datetime(value).timestamp() - time.time(), 0.0), 120.0)
        except (TypeError, ValueError):
            return float(2 ** (attempt + 1))

    async def _worker(self, client: httpx.AsyncClient) -> None:
        while True:
            url, depth = await self.queue.get()
            try:
                if self.args.m and self.requested >= self.args.m:
                    continue
                self.requested += 1
                self.console.status(
                    f"[{self.analyzed} analyzed | {self.queue.qsize()} queued | {len(self.subdomains)} subdomains]",
                    url,
                )
                await self._fetch(client, url, depth)
                self.pending.pop(url, None)
                self._verify(url, depth)
            except Exception as error:
                self.pending.pop(url, None)
                self.failed[url] = [depth, type(error).__name__]
                self.urls[url] = "error"
                if self.capture:
                    self.responses[url] = {"head": "", "body": "", "note": f"{type(error).__name__}: {error}"[:300]}
                self.first_error = self.first_error or f"{url} - {error}"[:200]
                self._verify(url, depth)
            finally:
                self.queue.task_done()

    async def _until_stopped(self, work: Awaitable) -> None:
        """Run a piece of work, abandoning it as soon as the user asks to stop."""
        tasks = [asyncio.ensure_future(work), asyncio.create_task(self.stopped.wait())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _resolve_subdomains(self) -> None:
        loop = asyncio.get_running_loop()
        limit = asyncio.Semaphore(20)

        async def lookup(name: str) -> None:
            async with limit:
                try:
                    records = await loop.getaddrinfo(name, None, type=socket.SOCK_STREAM)
                    self.subdomains[name]["addresses"] = sorted({record[4][0] for record in records})
                except (OSError, UnicodeError):
                    pass

        await asyncio.gather(*(lookup(name) for name in self.subdomains))

    async def run(self) -> None:
        options = {
            "headers": {"User-Agent": self.args.a, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
            "timeout": self.args.t,
            "follow_redirects": False,
            "verify": not self.args.k,
            "limits": httpx.Limits(max_connections=self.args.w),
        }
        if self.transport:
            options["transport"] = self.transport

        async with httpx.AsyncClient(**options) as client:
            for seed in self.seeds:
                self.add(seed, "target", 0)
            self.save()
            workers = [asyncio.create_task(self._worker(client)) for _ in range(self.args.w)]
            workers.append(asyncio.create_task(self._autosave()))
            try:
                await self._until_stopped(self.queue.join())
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                self.save()

        if not self.args.nd and not self.stopped.is_set():
            self.console.status("[DNS]", "Resolving subdomains...")
            await self._until_stopped(self._resolve_subdomains())
            self.save()
        self.console.clear()
