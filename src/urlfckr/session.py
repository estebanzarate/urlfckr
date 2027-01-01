"""Persistence of resumable scans."""

from __future__ import annotations

import json
import os
from pathlib import Path

SESSION_VERSION = 2
REQUIRED_KEYS = frozenset({
    "options", "title", "header_host", "used_headers", "scope", "urls", "pending", "failed", "subdomains",
})


def load_session(path: str) -> dict | None:
    """Return the saved state, or None if the file does not exist."""
    file = Path(path)
    if not file.exists():
        return None
    try:
        state = json.loads(file.read_text(encoding="utf-8"))
        valid = state["version"] == SESSION_VERSION and REQUIRED_KEYS <= state.keys()
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError(f"{path} is not a valid session file")
    return state


def save_session(path: str, state: dict) -> None:
    """Atomically write a state file readable only by its owner."""
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f"{file.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"version": SESSION_VERSION, **state}, handle)
    os.replace(temporary, file)
