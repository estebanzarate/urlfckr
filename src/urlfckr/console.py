"""Terminal output."""

from __future__ import annotations

import os
import re
import shutil
import sys


class Console:
    """Terminal output with semantic colors and a single transient status line."""

    STYLES = {
        "info": "\033[94m",
        "success": "\033[92m",
        "warning": "\033[93m",
        "error": "\033[91m",
        "title": "\033[95m",
        "dim": "\033[2m",
        "bold": "\033[1m",
    }
    RESET = "\033[0m"
    CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")

    def __init__(self, color: bool = True) -> None:
        allowed = color and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
        self.color = allowed and sys.stdout.isatty()
        self.live = sys.stderr.isatty() and os.environ.get("TERM") != "dumb"
        self.status_color = allowed and self.live

    def paint(self, text: str, style: str, enabled: bool | None = None) -> str:
        if not (self.color if enabled is None else enabled):
            return text
        return f"{self.STYLES[style]}{text}{self.RESET}"

    def clean(self, text: str) -> str:
        return self.CONTROL_CHARACTERS.sub("?", text)

    def log(self, tag: str, message: str, style: str = "info") -> None:
        self.clear()
        print(f"{self.paint(f'[{tag}]', style)} {self.clean(message)}", flush=True)

    def status(self, counters: str, detail: str) -> None:
        if not self.live:
            return
        width = shutil.get_terminal_size().columns - 1
        counters = counters[:width]
        room = width - len(counters) - 1
        detail = self.clean(detail)
        if len(detail) > room:
            detail = f"{detail[:room - 3]}..." if room > 3 else ""
        print(
            f"\r\033[2K{self.paint(counters, 'info', self.status_color)} {detail}",
            end="", file=sys.stderr, flush=True,
        )

    def clear(self) -> None:
        if self.live:
            print("\r\033[2K", end="", file=sys.stderr, flush=True)
