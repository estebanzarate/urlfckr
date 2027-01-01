"""Self-contained HTML report with the URL tree and saved responses."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
from collections.abc import Iterable
from importlib import resources

from urlfckr.media import classify

def pack_body(text: str) -> str:
    """Compress a response body into the form embedded in the report."""
    data = text.encode("utf-8", errors="replace")
    return base64.b64encode(gzip.compress(data)).decode("ascii") if data else ""


def build_html(
    urls: dict[str, str],
    title: str,
    responses: dict[str, dict] | None = None,
    listings: Iterable[str] = (),
    kinds: dict[str, str] | None = None,
    header_host: str | None = None,
    token: str = "",
    sources: dict[str, list] | None = None,
) -> str:
    """Render the report, or return an empty string if there are no URLs.

    A token means the page is served by the local viewer, which enables file actions.
    """
    if not urls:
        return ""
    files = resources.files("urlfckr")
    template = files.joinpath("template.html").read_text(encoding="utf-8")
    script = files.joinpath("report.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    kinds = kinds or {}
    data = json.dumps({
        "title": title,
        "urls": sorted(urls.items()),
        "responses": responses or {},
        "listings": sorted(listings),
        "sources": {url: found for url, found in (sources or {}).items() if url in urls},
        "kinds": {url: kind for url in urls if (kind := kinds.get(url) or classify(url))},
        "header_host": header_host,
        "token": token,
    })
    sources = "img-src 'self' data:; connect-src 'self'" if token else "img-src http: https: data:"
    page = template.replace("__SCRIPT_HASH__", f"sha256-{digest}").replace("__SOURCES__", sources)
    head, tail = page.split("__DATA__")
    return head + data.replace("<", "\\u003c") + tail.replace("__SCRIPT__", script)
