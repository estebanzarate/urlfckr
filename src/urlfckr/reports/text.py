"""Plain text and JSON reports."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from urlfckr.analysis import categorize, find_documents, status_label
from urlfckr.console import Console
from urlfckr.models import Results


def save_results(results: Results, prefix: str | None, lists: bool, as_json: bool) -> list[tuple[str, str | None]]:
    """Write the plain lists and/or the JSON document, sharing an optional prefix.

    Returns (file name, reason) pairs, where a reason means the file was not created.
    """
    start = f"{prefix}_" if prefix else ""
    files: dict[str, list[str]] = {}
    if lists:
        files = {
            f"{start}subdomains.txt": sorted(n for n, d in results.subdomains.items() if d.get("in_scope", True)),
            f"{start}paths.txt": sorted(results.pages),
            f"{start}external.txt": sorted(results.external),
        }
        outside = sorted(n for n, d in results.subdomains.items() if not d.get("in_scope", True))
        if outside:
            files[f"{start}other_subdomains.txt"] = outside
    reasons = {"subdomains": "no in-scope subdomains found", "paths": "no URLs found", "external": "no external URLs found"}
    outcome: list[tuple[str, str | None]] = []
    for name, lines in files.items():
        if lines:
            Path(name).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        outcome.append((name, None if lines else reasons[name.removeprefix(start).removesuffix(".txt")]))
    if as_json:
        name = f"{start}results.json"
        document = {
            "subdomains": results.subdomains,
            "pages": [asdict(results.pages[url]) for url in sorted(results.pages)],
            "external": results.external,
            "secrets": list(results.secrets.values()),
        }
        Path(name).write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
        outcome.append((name, None))
    return outcome
def build_url_report(results: Results) -> str:
    """Organize URLs by interest, parameters, host and response status."""
    if not results.pages:
        return ""
    interesting: dict[str, list[str]] = {}
    parameters: dict[str, list[str]] = {}
    visited: dict[str, dict[str, list[str]]] = {}
    skipped: dict[str, list[str]] = {}

    for url, page in sorted(results.pages.items()):
        parts = urlsplit(url)
        entry = f"[{status_label(page)}] {url}"
        for category in categorize(url, page):
            interesting.setdefault(category, []).append(entry)
        for name in {item.split("=")[0] for item in parts.query.split("&") if item}:
            parameters.setdefault(name, []).append(url)
        if page.status is None:
            skipped.setdefault(status_label(page), []).append(url)
        else:
            title = f'  "{page.title}"' if page.title else ""
            host = f"{parts.scheme}://{parts.netloc}"
            visited.setdefault(host, {}).setdefault(str(page.status), []).append(
                f"{url}  {page.content_type}{title}\n      found in: {page.source} ({page.found_in})"
            )

    lines = ["=== INTERESTING ==="]
    for category, entries in sorted(interesting.items()):
        lines += ["", f"# {category} ({len(entries)})", *(f"  {entry}" for entry in entries)]
    lines += ["", "=== PARAMETERS ==="]
    for name, urls in sorted(parameters.items()):
        lines += ["", f"# {name} ({len(urls)})", *(f"  {url}" for url in urls[:5])]
    lines += ["", "=== VISITED ==="]
    for host, statuses in sorted(visited.items()):
        lines += ["", f"# {host}"]
        for status, entries in sorted(statuses.items()):
            lines += [f"  [{status}]", *(f"    {entry}" for entry in entries)]
    lines += ["", "=== NOT REQUESTED ==="]
    for reason, urls in sorted(skipped.items()):
        lines += ["", f"# {reason} ({len(urls)})", *(f"  {url}" for url in urls)]
    return "\n".join(Console.CONTROL_CHARACTERS.sub("?", line) for line in "\n".join(lines).split("\n")) + "\n"
def build_document_report(results: Results, extensions: tuple[str, ...]) -> str:
    lines = []
    for url in find_documents(results, extensions):
        page = results.pages.get(url)
        if page is None:
            lines.append(f"[external]\t{url}\t{results.external[url]}")
        else:
            label = str(page.status) if page.status is not None else "unverified"
            lines.append(f"[{label}]\t{url}\t{page.source}")
    return "".join(f"{Console.CONTROL_CHARACTERS.sub('?', line.replace(chr(9), '  '))}\n" for line in lines)


def build_secret_report(results: Results) -> str:
    order = {"high": 0, "medium": 1, "low": 2}
    lines = []
    for finding in sorted(results.secrets.values(), key=lambda item: (order[item["confidence"]], item["rule"])):
        lines.append(f"[{finding['confidence']}] {finding['rule']}: {finding['value']}")
        lines += [f"    {location}" for location in finding["locations"]]
    return "".join(f"{Console.CONTROL_CHARACTERS.sub('?', line)}\n" for line in lines)
