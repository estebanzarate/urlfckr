"""URL extraction from HTTP responses."""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Comment

from urlfckr.decoding import PERCENT_ESCAPE, decode_escapes, decode_fully, unwrap_cdata
from urlfckr.scope import Scope, normalize_url

URL_ATTRIBUTES = frozenset({
    "action", "archive", "background", "cite", "classid", "codebase", "data", "data-href",
    "data-src", "data-url", "formaction", "href", "icon", "longdesc", "manifest", "poster",
    "profile", "src", "usemap", "xlink:href",
})

LIST_ATTRIBUTES = frozenset({"srcset", "imagesrcset", "data-srcset"})

SPACE_LIST_ATTRIBUTES = frozenset({"ping", "archive"})

MIME_PREFIXES = ("application/", "audio/", "font/", "image/", "multipart/", "text/", "video/")

ABSOLUTE_URL = re.compile(r"""(?i)\b(?:https?|wss?)://[^\s"'`<>\\{}|^]+""")

PROTOCOL_RELATIVE = re.compile(r"""(?<=["'`(=])//[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+[^\s"'`<>\\)]*""")

QUOTED_PATH = re.compile(
    r"""["'`]("""
    r"""(?:/|\.\./|\./)[A-Za-z0-9_\-.~%!&()*+,;=:@/?#\[\]]+"""
    r"""|[A-Za-z0-9_\-.]+/[A-Za-z0-9_\-./]*(?:\?[^"'`\s<>]*)?"""
    r"""|[A-Za-z0-9_\-]+\.(?:php|aspx?|jspx?|json|html?|action|do|cgi|xml|js)(?:\?[^"'`\s<>]*)?"""
    r""")["'`]"""
)

CSS_URL = re.compile(r"""(?:url\(\s*|@import\s+)["']?([^"')\s;]+)""", re.IGNORECASE)

META_REFRESH = re.compile(r"""url\s*=\s*["']?([^"';]+)""", re.IGNORECASE)

LINK_HEADER = re.compile(r"<([^>]+)>")

ROBOTS_RULE = re.compile(r"(?im)^\s*(?:allow|disallow|sitemap)\s*:\s*(\S+)")

SITEMAP_LOC = re.compile(r"(?is)<loc>\s*(.*?)\s*</loc>")

SOURCE_MAP = re.compile(r"[#@]\s*sourceMappingURL=(?!data:)(\S+)")

ENCODED_URL = re.compile(r"""(?i)\bhttps?%(?:25)*3a(?:%(?:25)*2f){2}[^\s"'<>&\\]+""")
TRUNCATION_MARKS = ("...", "\u2026")
MARKUP_FRAGMENTS = ("<", ">", "]]", "{{", "{%")


class Extractor:
    """Extract URL candidates from HTTP responses."""

    def __init__(self, scope: Scope) -> None:
        self.scope = scope

    def extract(self, url: str, context: str, content_type: str, body: str) -> set[tuple[str, str]]:
        """Return (absolute URL, origin of the finding) pairs."""
        found: set[tuple[str, str]] = set()
        path = urlsplit(url).path.lower()
        body = unwrap_cdata(body)
        if "html" in content_type or body.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
            self._from_html(url, body, found)
        elif "javascript" in content_type or "ecmascript" in content_type or path.endswith((".js", ".mjs")):
            self._from_text(context, body, "script", found)
            for match in SOURCE_MAP.findall(body):
                self._add(url, match, "sourcemap", found)
        elif "css" in content_type:
            for match in CSS_URL.findall(body):
                self._add(url, match, "css", found)
            self._from_text(url, body, "css", found, relative=False)
        else:
            if path.endswith("/robots.txt"):
                for match in ROBOTS_RULE.findall(body):
                    self._add(url, match.split("*")[0].rstrip("$"), "robots", found)
            for match in SITEMAP_LOC.findall(body):
                self._add(url, html.unescape(match), "sitemap", found)
            self._from_text(url, body, "text", found)
        return found

    @staticmethod
    def document_base(url: str, body: str) -> str:
        """Return the base URL that the document applies to relative references."""
        match = re.search(r"""(?i)<base\s[^>]*href\s*=\s*["']([^"']+)""", body)
        return urljoin(url, match.group(1).strip()) if match else url

    def from_headers(self, url: str, headers: httpx.Headers) -> set[tuple[str, str]]:
        found: set[tuple[str, str]] = set()
        for name in ("location", "content-location"):
            if name in headers:
                self._add(url, headers[name], f"header:{name}", found)
        for match in LINK_HEADER.findall(headers.get("link", "")):
            self._add(url, match, "header:link", found)
        for match in META_REFRESH.findall(headers.get("refresh", "")):
            self._add(url, match, "header:refresh", found)
        blob = decode_escapes(" ".join(headers.values()))
        for match in ABSOLUTE_URL.findall(blob):
            self._add(url, match.rstrip(";,"), "header", found)
        for match in self.scope.pattern.findall(PERCENT_ESCAPE.sub(" ", decode_fully(blob))):
            self._add(url, f"https://{match}/", "header:hostname", found)
        return found

    def _from_html(self, url: str, body: str, found: set[tuple[str, str]]) -> None:
        soup = BeautifulSoup(body, "html.parser")
        base_tag = soup.find("base", href=True)
        base = urljoin(url, base_tag["href"].strip()) if base_tag else url

        for tag in soup.find_all(True):
            for name, raw in tag.attrs.items():
                value = " ".join(raw) if isinstance(raw, list) else str(raw)
                origin = f"{tag.name}[{name}]"
                if name in LIST_ATTRIBUTES:
                    for item in value.split(","):
                        if item.split():
                            self._add(base, item.split()[0], origin, found)
                elif name in SPACE_LIST_ATTRIBUTES:
                    for item in value.split():
                        self._add(base, item, origin, found)
                elif name in URL_ATTRIBUTES:
                    self._add(base, value, origin, found)
                elif name == "style":
                    for match in CSS_URL.findall(value):
                        self._add(base, match, origin, found)
                elif name == "content" and str(tag.get("http-equiv", "")).lower() == "refresh":
                    for match in META_REFRESH.findall(value):
                        self._add(base, match, "meta:refresh", found)
                else:
                    if value.startswith(("/", "./", "../")) and not re.search(r"\s", value):
                        self._add(base, value, origin, found)
                    self._from_text(base, f'"{value}"', origin, found)

        for script in soup.find_all("script"):
            self._from_text(base, script.get_text() if script.string is None else script.string, "inline-script", found)
        for style in soup.find_all("style"):
            for match in CSS_URL.findall(style.string or ""):
                self._add(base, match, "inline-style", found)
        for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
            self._from_text(base, str(comment), "comment", found)
            fragment = BeautifulSoup(str(comment), "html.parser")
            for tag in fragment.find_all(True):
                for name in URL_ATTRIBUTES & tag.attrs.keys():
                    self._add(base, str(tag[name]), "comment", found)

        self._from_text(base, soup.get_text(" "), "page-text", found, relative=False)

    def _from_text(
        self, base: str, text: str, origin: str, found: set[tuple[str, str]], relative: bool = True
    ) -> None:
        text = decode_escapes(text)
        for match in ABSOLUTE_URL.findall(text):
            if not match.endswith(TRUNCATION_MARKS):
                self._add(base, match.rstrip(".,;:!?)]"), origin, found)
        for match in PROTOCOL_RELATIVE.findall(text):
            if not match.endswith(TRUNCATION_MARKS):
                self._add(base, match, origin, found)
        for token in ENCODED_URL.findall(text):
            for match in ABSOLUTE_URL.findall(decode_fully(token)):
                self._add(base, match.rstrip(".,;:!?)]"), origin, found)
        for match in self.scope.pattern.findall(PERCENT_ESCAPE.sub(" ", decode_fully(text))):
            self._add(base, f"https://{match.lower()}/", f"{origin}:hostname", found)
        if relative:
            for match in QUOTED_PATH.findall(text):
                if not match.startswith(MIME_PREFIXES) and match.strip("./"):
                    self._add(base, match, f"{origin}:path", found)

    @staticmethod
    def _add(base: str, candidate: str, origin: str, found: set[tuple[str, str]]) -> None:
        candidate = unwrap_cdata(candidate).strip()
        if not candidate or candidate.startswith("#") or "${" in candidate:
            return
        if any(fragment in candidate for fragment in MARKUP_FRAGMENTS):
            return
        try:
            absolute = urljoin(base, candidate)
        except ValueError:
            return
        normalized = normalize_url(absolute)
        if normalized:
            found.add((normalized, origin))
