"""Persistence of resumable crawl sessions."""

from __future__ import annotations

import json
import os
from pathlib import Path

SESSION_VERSION = 1


def read_session(path: Path | None) -> dict | None:
    """Load a saved state, or return None if there is nothing to resume."""
    if not path or not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["version"] != SESSION_VERSION:
            raise ValueError("Unsupported session version")
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"{path} is not a valid session file") from error
    return state


def write_session(path: Path, state: dict) -> None:
    """Atomically write a state file readable only by its owner."""
    temporary = path.with_name(f"{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"version": SESSION_VERSION, **state}, handle)
    os.replace(temporary, path)
