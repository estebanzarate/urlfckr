"""Data collected during a crawl."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Page:
    """Information collected about a discovered in-scope URL."""

    url: str
    source: str
    found_in: str
    depth: int
    status: int | None = None
    content_type: str = ""
    size: int = 0
    title: str = ""
    note: str = ""
@dataclass
class Results:
    pages: dict[str, Page] = field(default_factory=dict)
    subdomains: dict[str, dict] = field(default_factory=dict)
    external: dict[str, str] = field(default_factory=dict)
    secrets: dict[str, dict] = field(default_factory=dict)
