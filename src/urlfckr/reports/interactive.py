"""Self-contained HTML report."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from urllib.parse import unquote, urlsplit

from urlfckr.analysis import categorize, is_document, status_label
from urlfckr.models import Page, Results


def build_html(results: Results, target: str, extensions: tuple[str, ...]) -> str:
    """Render a self-contained, filterable HTML report."""

    def entry(url: str, page: Page | None, source: str) -> dict:
        parts = urlsplit(url)
        document = is_document(url, extensions)
        return {
            "url": url,
            "host": f"{parts.scheme}://{parts.netloc}",
            "path": parts.path,
            "query": parts.query,
            "status": status_label(page) if page else "external",
            "extension": Path(unquote(parts.path)).suffix.lower().lstrip(".") or Path(parts.path).name.lstrip(".")
            if document or Path(parts.path).suffix else "",
            "type": page.content_type if page else "",
            "size": page.size if page else 0,
            "title": page.title if page else "",
            "source": source,
            "origin": page.found_in if page else "",
            "categories": categorize(url, page) if page else [],
            "document": document,
            "external": page is None,
        }

    entries = [
        entry(url, page, page.source)
        for url, page in sorted(results.pages.items())
        if not (page.found_in == "seed" and page.status == 404)
    ]
    entries += [
        entry(url, None, source) for url, source in sorted(results.external.items()) if is_document(url, extensions)
    ]
    if not (entries or results.subdomains or results.secrets):
        return ""
    data = json.dumps({"target": target, "entries": entries, "subdomains": results.subdomains, "secrets": list(results.secrets.values())})
    data = data.replace("<", "\\u003c")
    template = resources.files("urlfckr.reports").joinpath("template.html").read_text(encoding="utf-8")
    return template.replace("__DATA__", data)
