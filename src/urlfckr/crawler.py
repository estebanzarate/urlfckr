"""Asynchronous, scope-aware crawl engine."""

from __future__ import annotations

import argparse
import asyncio
import html
import re
import socket
import time
from collections import Counter
from dataclasses import asdict
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from urlfckr.analysis import DOCUMENT_EXTENSIONS, is_document
from urlfckr.console import Console
from urlfckr.detectors import scan
from urlfckr.extractor import Extractor
from urlfckr.models import Page, Results
from urlfckr.scope import Scope, normalize_url
from urlfckr.session import read_session, write_session

DEFAULT_EXCLUDE = r"(?i)(log[-_]?out|sign[-_]?out|log[-_]?off|delete|remove|destroy|unsubscribe|deactivate)"

AUTOSAVE_SECONDS = 30
NETWORK_FAILURE = re.compile(r"(?:Connect|Read|Write|Pool|Proxy|RemoteProtocol)\w*(?:Error|Timeout):")

SKIPPED_EXTENSIONS = frozenset({
    ".7z", ".avi", ".avif", ".bmp", ".bz2", ".dmg", ".doc", ".docx", ".eot", ".exe", ".flac",
    ".gif", ".gz", ".ico", ".iso", ".jpeg", ".jpg", ".mov", ".mp3", ".mp4", ".ogg", ".otf",
    ".pdf", ".png", ".ppt", ".pptx", ".rar", ".tar", ".tif", ".tiff", ".ttf", ".wav",
    ".webm", ".webp", ".woff", ".woff2", ".xls", ".xlsx", ".zip",
})

TEXT_EXTENSIONS = ("env", "conf", "cfg", "ini", "yml", "yaml", "sql", "log", "bak", "old", "pem", "key", "map")
TEXT_TYPES = ("text/", "json", "javascript", "ecmascript", "xml")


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
        self.console = Console(not args.no_color)
        self.args = args
        if not hasattr(args, "extensions"):
            args.extensions = DOCUMENT_EXTENSIONS
        self.session = Path(args.session) if args.session else None
        state = read_session(self.session)
        self.headers = headers
        self.transport = transport
        self.target, self.header_host, self.scope, self.seeds = self._resolve_target(state)
        self.extractor = Extractor(self.scope)
        self.exclude = [re.compile(pattern) for pattern in [*args.exclude, *([] if args.no_default_exclude else [DEFAULT_EXCLUDE])]]
        self.limiter = RateLimiter(args.rate_limit)
        self.results = Results()
        self.queue: asyncio.Queue[tuple[Page, str]] = asyncio.Queue()
        self.variants: Counter[str] = Counter()
        self.seeded: set[str] = set()
        self.requested = 0
        self.stopping = False
        self.pending: dict[str, str] = {}
        self.resumed = bool(state)
        if state:
            self._restore(state)

    def _resolve_target(self, state: dict | None) -> tuple[str, str | None, Scope, list[str]]:
        """Combine the command line and any saved session into the crawl starting point."""
        args = self.args
        target = normalize_url(args.url) if args.url else None
        if args.url and target is None:
            raise ValueError("The target must be a valid http:// or https:// URL")

        scope, seeds = None, []
        if args.list:
            lines = Path(args.list).read_text(encoding="utf-8-sig").splitlines()
            scope, seeds = Scope.from_entries(lines)

        if state:
            saved = state["scope"]
            if isinstance(saved, str):
                stored = Scope.for_target(urlsplit(state["target"]).hostname, saved)
                header_host = urlsplit(state["target"]).hostname
            else:
                stored = Scope(**saved)
                header_host = state["header_host"]
            if target and target != state["target"]:
                raise ValueError("The session belongs to a different target")
            if scope and scope.to_dict() != stored.to_dict():
                raise ValueError("The session belongs to a different scope list")
            if args.scope and Scope.for_target("", args.scope).to_dict() != stored.to_dict():
                raise ValueError("The session belongs to a different scope")
            return state["target"], header_host, stored, []

        if not target and not scope:
            raise ValueError("--url or --list is required unless resuming an existing --session")
        header_host = urlsplit(target).hostname if target else None
        if not scope:
            scope = Scope.for_target(header_host, args.scope)
        if target:
            if not scope.contains(header_host):
                raise ValueError("The target host is outside the requested scope")
            seeds = list(dict.fromkeys([target, *seeds]))
        return target or seeds[0], header_host, scope, seeds

    @property
    def label(self) -> str:
        return self.target if self.header_host else self.scope.describe()

    def _restore(self, state: dict) -> None:
        self.results = Results(
            pages={item["url"]: Page(**item) for item in state["pages"]},
            subdomains=state["subdomains"],
            external=state["external"],
            secrets=state.get("secrets", {}),
        )
        self.variants = Counter(state["variants"])
        self.seeded = set(state["seeded"])
        self.requested = state["requested"]
        self.pending = state["pending"]
        for url, page in self.results.pages.items():
            static = Path(urlsplit(url).path).suffix.lower() in SKIPPED_EXTENSIONS
            if page.status is None and not static and NETWORK_FAILURE.match(page.note):
                self.pending.setdefault(url, url)
        for url, context in self.pending.items():
            page = self.results.pages[url]
            page.note = ""
            self.queue.put_nowait((page, context))

    def save_session(self) -> None:
        """Atomically write the crawl state. Custom headers are never stored."""
        if not self.session:
            return
        state = {
            "target": self.target,
            "scope": self.scope.to_dict(),
            "header_host": self.header_host,
            "requested": self.requested,
            "pending": self.pending,
            "seeded": sorted(self.seeded),
            "variants": self.variants,
            "pages": [asdict(page) for page in self.results.pages.values()],
            "subdomains": self.results.subdomains,
            "external": self.results.external,
            "secrets": self.results.secrets,
        }
        write_session(self.session, state)

    async def _autosave(self) -> None:
        while True:
            await asyncio.sleep(AUTOSAVE_SECONDS)
            self.save_session()

    def add(self, url: str, source: str, origin: str, depth: int, context: str) -> None:
        """Register a finding and schedule it if it is in scope and allowed."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not self.scope.contains(host):
            self.results.external.setdefault(url, source)
            self._register_names(host, source)
            return
        if url in self.results.pages:
            return
        page = self.results.pages[url] = Page(url, source, origin, depth)
        if parts.query:
            self._scan(unquote(parts.query), url, with_lines=False)
        self._register_host(host, url, source)

        shape = f"{parts.netloc}{re.sub(r'[0-9]+', 'N', parts.path)}?{'&'.join(sorted(p.split('=')[0] for p in parts.query.split('&')))}"
        self.variants[shape] += 1

        if any(pattern.search(url) for pattern in self.exclude):
            page.note = "excluded"
        elif Path(parts.path).suffix.lower() in SKIPPED_EXTENSIONS:
            page.note = "static file, not requested"
        elif self.args.max_depth and depth > self.args.max_depth:
            page.note = "max depth reached"
        elif self.args.max_variants and self.variants[shape] > self.args.max_variants:
            page.note = "variant limit reached"
        elif origin == "form[action]" or origin == "button[formaction]":
            page.note = "form endpoint, not requested"
        else:
            self.pending[url] = context
            self.queue.put_nowait((page, context))

    def _scan(self, text: str, url: str, with_lines: bool = True) -> None:
        for finding in scan(text, url, self.results.secrets, self.args.show_secrets, with_lines):
            message = f"{finding['rule']} ({finding['confidence']}) in {url}"
            self.console.log("SECRET", message, "error" if finding["confidence"] == "high" else "warning")

    def _register_names(self, host: str, source: str) -> None:
        for name in self.scope.parents(host):
            if name not in self.results.subdomains:
                in_scope = self.scope.contains(name)
                self.results.subdomains[name] = {
                    "source": source, "observed": name == host, "in_scope": in_scope, "addresses": [],
                }
                suffix = "" if in_scope else " (out of scope)"
                self.console.log("SUBDOMAIN", f"{name}{suffix}  <- {source}", "success" if in_scope else "warning")
            elif name == host:
                self.results.subdomains[name]["observed"] = True

    def _register_host(self, host: str, url: str, source: str) -> None:
        self._register_names(host, source)
        if host not in self.seeded:
            self.seeded.add(host)
            scheme = urlsplit(url).scheme
            netloc = urlsplit(url).netloc
            for path in ("/", "/robots.txt", "/sitemap.xml", "/.well-known/security.txt"):
                self.add(f"{scheme}://{netloc}{path}", source, "seed", 1, f"{scheme}://{netloc}/")

    def _headers_for(self, url: str) -> dict[str, str]:
        same_host = urlsplit(url).hostname == self.header_host
        return self.headers if same_host or self.args.headers_all_hosts else {}

    async def _fetch(self, client: httpx.AsyncClient, page: Page, context: str) -> None:
        for attempt in range(self.args.retries + 1):
            await self.limiter.wait()
            client.cookies.clear()
            async with client.stream("GET", page.url, headers=self._headers_for(page.url)) as response:
                page.status = response.status_code
                page.content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if response.status_code in (429, 503) and attempt < self.args.retries:
                    delay = self._retry_delay(response.headers, attempt)
                    self.limiter.pause(delay)
                    self.console.log(str(response.status_code), f"Backing off {delay:.0f}s: {page.url}", "warning")
                    continue

                for url, origin in self.extractor.from_headers(page.url, response.headers):
                    self.add(url, page.url, origin, page.depth + 1, url)

                readable = any(kind in page.content_type for kind in TEXT_TYPES) or is_document(page.url, TEXT_EXTENSIONS)
                if page.content_type and not readable:
                    page.note = "non-text content"
                    return

                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) >= self.args.max_size * 1024 * 1024:
                        page.note = "body truncated"
                        break
                encoding = response.charset_encoding or "utf-8"

            page.size = len(body)
            try:
                text = body.decode(encoding, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")

            title = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
            if title:
                page.title = " ".join(html.unescape(title.group(1)).split())[:150]

            self._scan(text, page.url)

            base = self.extractor.document_base(page.url, text) if "html" in page.content_type else page.url
            for url, origin in self.extractor.extract(page.url, context, page.content_type, text):
                is_script = urlsplit(url).path.lower().endswith((".js", ".mjs"))
                child_context = base if is_script else url
                self.add(url, page.url, origin, page.depth + 1, child_context)
            return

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
            page, context = await self.queue.get()
            try:
                if self.stopping or (self.args.max_pages and self.requested >= self.args.max_pages):
                    page.note = "interrupted" if self.stopping else "page limit reached"
                    continue
                self.requested += 1
                self._show_progress(page)
                await self._fetch(client, page, context)
                self.pending.pop(page.url, None)
                if self.args.verbose:
                    style = {2: "success", 3: "info", 4: "warning"}.get(page.status // 100, "error")
                    self.console.log(str(page.status), f"{page.url} (depth {page.depth})", style)
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                self.pending.pop(page.url, None)
                page.note = f"{type(error).__name__}: {error}"[:200]
                if self.args.verbose:
                    self.console.log("ERROR", f"{page.url} - {page.note}", "error")
            except Exception as error:
                self.pending.pop(page.url, None)
                page.note = f"{type(error).__name__}: {error}"[:200]
                self.console.log("ERROR", f"{page.url} - {page.note}", "error")
            finally:
                self.queue.task_done()

    def _show_progress(self, page: Page) -> None:
        counters = (
            f"[{self.requested} requested | {self.queue.qsize()} queued | "
            f"{len(self.results.subdomains)} subdomains]"
        )
        self.console.status(counters, page.url)

    async def _verify_documents(self, client: httpx.AsyncClient) -> None:
        """Send HEAD requests to in-scope documents that were not requested."""
        pending = iter(
            page for url, page in self.results.pages.items()
            if page.status is None
            and is_document(url, self.args.extensions)
            and not any(pattern.search(url) for pattern in self.exclude)
        )

        async def worker() -> None:
            for page in pending:
                if self.stopping:
                    return
                await self.limiter.wait()
                client.cookies.clear()
                self.console.status("[HEAD]", page.url)
                try:
                    response = await client.head(page.url, headers=self._headers_for(page.url))
                except (httpx.HTTPError, httpx.InvalidURL) as error:
                    page.note = f"{type(error).__name__}: {error}"[:200]
                    continue
                page.status = response.status_code
                page.content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                length = response.headers.get("content-length", "")
                page.size = int(length) if length.isdigit() else 0
                page.note = "verified with HEAD"

        await asyncio.gather(*(worker() for _ in range(self.args.workers)))

    async def _resolve(self) -> None:
        loop = asyncio.get_running_loop()
        limit = asyncio.Semaphore(20)

        async def resolve(name: str) -> None:
            async with limit:
                try:
                    records = await loop.getaddrinfo(name, None, type=socket.SOCK_STREAM)
                    self.results.subdomains[name]["addresses"] = sorted({r[4][0] for r in records})
                except (OSError, UnicodeError):
                    pass

        await asyncio.gather(*(resolve(name) for name in self.results.subdomains))

    async def run(self) -> Results:
        options = {
            "headers": {"User-Agent": self.args.user_agent, "Accept": "*/*"},
            "timeout": self.args.timeout,
            "follow_redirects": False,
            "verify": not self.args.insecure,
            "limits": httpx.Limits(max_connections=self.args.workers),
        }
        if self.transport:
            options["transport"] = self.transport
        elif self.args.proxy:
            options["proxy"] = self.args.proxy

        async with httpx.AsyncClient(**options) as client:
            if not self.resumed:
                for seed in self.seeds:
                    self.add(seed, "target", "seed", 0, seed)
            self.save_session()
            tasks = [asyncio.create_task(self._worker(client)) for _ in range(self.args.workers)]
            tasks.append(asyncio.create_task(self._autosave()))
            try:
                await self.queue.join()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                self.save_session()
            if self.args.verify and not self.stopping:
                await self._verify_documents(client)
                self.save_session()

        if not self.args.no_resolve and not self.stopping:
            self.console.status("[DNS]", "Resolving subdomains...")
            await self._resolve()
            self.save_session()
        self.console.clear()
        return self.results
