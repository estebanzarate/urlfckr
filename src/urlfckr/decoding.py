"""Normalization of encoded and wrapped text before URL extraction."""

from __future__ import annotations

import html
import re
from urllib.parse import unquote

MAX_DECODING_PASSES = 5

CDATA = re.compile(r"(?s)<!\[CDATA\[(.*?)\]\]>")
CODE_ESCAPE = re.compile(r"\\+(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))")
CONTROL_ESCAPE = re.compile(r"\\+[nrt]")
ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z]+);")
PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")


def _printable(match: re.Match[str]) -> str:
    code = int(match.group(1) or match.group(2), 16)
    return chr(code) if 0x20 <= code <= 0x7E else " "


def unwrap_cdata(text: str) -> str:
    return CDATA.sub(r" \1 ", text)


def decode_escapes(text: str) -> str:
    """Decode CDATA sections, string escapes and HTML entities, keeping percent-encoding."""
    text = CODE_ESCAPE.sub(_printable, unwrap_cdata(text)).replace("\\/", "/")
    text = CONTROL_ESCAPE.sub(" ", text)
    return ENTITY.sub(lambda match: html.unescape(match.group(0)), text)


def decode_fully(text: str) -> str:
    """Apply every decoding layer until the text stops changing."""
    for _ in range(MAX_DECODING_PASSES):
        decoded = unquote(decode_escapes(text))
        if decoded == text:
            break
        text = decoded
    return text
