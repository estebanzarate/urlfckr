"""URL extraction from HTML attributes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from urlfckr.scope import normalize_url

SINGLE_URL_ATTRIBUTES: dict[str, tuple[str, ...]] = {
    "a": ("href", "xlink:href"),
    "area": ("href",),
    "audio": ("src",),
    "base": ("href",),
    "blockquote": ("cite",),
    "body": ("background",),
    "button": ("formaction",),
    "del": ("cite",),
    "embed": ("src",),
    "form": ("action",),
    "frame": ("src", "longdesc"),
    "html": ("manifest",),
    "iframe": ("src", "longdesc"),
    "image": ("href", "xlink:href"),
    "img": ("src", "longdesc"),
    "input": ("src", "formaction"),
    "ins": ("cite",),
    "link": ("href",),
    "object": ("data",),
    "q": ("cite",),
    "script": ("src",),
    "source": ("src",),
    "table": ("background",),
    "td": ("background",),
    "th": ("background",),
    "track": ("src",),
    "use": ("href", "xlink:href"),
    "video": ("src", "poster"),
}
SPACE_SEPARATED_ATTRIBUTES: dict[str, tuple[str, ...]] = {"a": ("ping",), "area": ("ping",)}
SRCSET_ATTRIBUTES: dict[str, tuple[str, ...]] = {"img": ("srcset",), "source": ("srcset",), "link": ("imagesrcset",)}
UNVERIFIED_ORIGINS = frozenset({"form[action, post]", "button[formaction, post]", "input[formaction, post]"})
SCRIPT_TYPES = frozenset({"", "module", "text/javascript", "application/javascript"})
JS_COMMENT_OR_STRING = re.compile(
    r"""(?s)("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/"""
)
JS_URL = re.compile(
    r"""(?:(?P<api>\bnew\s+(?:URL|Request|WebSocket|EventSource|Worker|SharedWorker|Audio)|\bfetch|\bimportScripts|\bimport"""
    r"""|\bopen|\bsendBeacon|\bserviceWorker\.register|\blocation\.(?:assign|replace))\s*\(\s*"""
    r"""|(?P<xhr>\.open)\s*\(\s*["'][A-Za-z]+["']\s*,\s*"""
    r"""|(?P<module>\bfrom|\bimport)\s+"""
    r"""|(?P<property>\blocation(?:\.href)?|\.src|\.href)\s*=(?!=)\s*)"""
    r"""(?P<quote>["'`])(?P<url>(?:https?|wss?):(?:\\?/){2}(?:(?!(?P=quote))(?:\\/|[^\\\s]))*)(?P=quote)(?!\s*\+)"""
)

ASCII_WHITESPACE = "\t\n\f\r "
TEMPLATE_MARKS = ("{{", "{%", "<%", "${")
DIRECTORY_LISTING = re.compile(
    r"(?i)<title>\s*(?:index of /|directory listing (?:for|of) )|\[to parent directory\]</a>"
)
LEADING_SEPARATORS = re.compile(r"[\t\n\f\r ,]*")
NON_WHITESPACE = re.compile(r"[^\t\n\f\r ]+")
META_REFRESH = re.compile(r"(?is)^[\t\n\f\r ]*[\d.]+[\t\n\f\r ]*[;,]?[\t\n\f\r ]*(?:url[\t\n\f\r ]*=[\t\n\f\r ]*)?(.*)$")


def is_directory_listing(body: str) -> bool:
    """Tell whether an HTML page is a server-generated directory index."""
    return bool(DIRECTORY_LISTING.search(body))


def script_urls(code: str) -> Iterator[tuple[str, str, str]]:
    """Yield (URL, API, literal) for absolute URLs passed to JavaScript APIs that take one."""
    code = JS_COMMENT_OR_STRING.sub(lambda match: match.group(1) or " ", code)
    for match in JS_URL.finditer(code):
        literal = match.group("url")
        value = literal.replace("\\/", "/")
        if any(mark in value for mark in TEMPLATE_MARKS):
            continue
        api = match.group("api") or match.group("module") or match.group("property") or "XMLHttpRequest.open"
        api = "XMLHttpRequest.open" if match.group("xhr") else " ".join(api.split()).lstrip(".")
        url = normalize_url(value)
        if url:
            yield url, api, literal


def _form_method(tag: Tag) -> str:
    """Return the method a form or submit control would use."""
    method = tag.get("formmethod") if tag.name != "form" else None
    if method is None:
        form = tag if tag.name == "form" else tag.find_parent("form")
        method = form.get("method") if form else None
    method = str(method or "get").strip().lower()
    return method if method in ("post", "dialog") else "get"


def split_srcset(value: str) -> Iterator[str]:
    """Yield the URLs of an image candidate list, which may contain commas."""
    position = 0
    while True:
        position = LEADING_SEPARATORS.match(value, position).end()
        match = NON_WHITESPACE.match(value, position)
        if not match:
            return
        url, position = match.group(), match.end()
        if url.endswith(","):
            yield url.rstrip(",")
            continue
        yield url
        depth = 0
        while position < len(value):
            character = value[position]
            position += 1
            depth += {"(": 1, ")": -1}.get(character, 0)
            if character == "," and depth <= 0:
                break


def refresh_target(content: str) -> str:
    """Return the URL of a meta refresh value, or an empty string."""
    match = META_REFRESH.match(content)
    if not match:
        return ""
    target = match.group(1).strip(ASCII_WHITESPACE)
    if target[:1] in ("'", '"'):
        target = target[1:].split(target[0])[0]
    return target


def resolve(base: str, value: str) -> str | None:
    """Resolve an attribute value into an absolute HTTP(S) URL."""
    value = value.strip(ASCII_WHITESPACE)
    if not value or value.startswith("#") or any(mark in value for mark in TEMPLATE_MARKS):
        return None
    try:
        return normalize_url(urljoin(base, value))
    except ValueError:
        return None


def extract(url: str, body: str) -> list[tuple[str, str, str]]:
    """Return (absolute URL, origin, literal value) triples found in a document."""
    soup = BeautifulSoup(body, "html.parser")
    base_tag = soup.find("base", href=True)
    base = (base_tag and resolve(url, str(base_tag["href"]))) or url
    found: dict[str, tuple[str, str]] = {}

    def keep(absolute: str, origin: str, literal: str) -> None:
        if absolute not in found or found[absolute][0] in UNVERIFIED_ORIGINS:
            found[absolute] = (origin, literal)

    for tag in soup.find_all(True):
        values: list[tuple[str, str]] = []
        for name in SINGLE_URL_ATTRIBUTES.get(tag.name, ()):
            if tag.has_attr(name):
                values.append((name, str(tag[name])))
        for name in SPACE_SEPARATED_ATTRIBUTES.get(tag.name, ()):
            values.extend((name, item) for item in NON_WHITESPACE.findall(str(tag.get(name, ""))))
        for name in SRCSET_ATTRIBUTES.get(tag.name, ()):
            values.extend((name, item) for item in split_srcset(str(tag.get(name, ""))))
        if tag.name == "meta" and str(tag.get("http-equiv", "")).lower() == "refresh":
            values.append(("content", refresh_target(str(tag.get("content", "")))))

        for name, value in values:
            absolute = resolve(url if tag.name == "base" else base, value)
            if not absolute:
                continue
            method = _form_method(tag) if name in ("action", "formaction") else "get"
            if method != "dialog":
                suffix = ", post" if method == "post" else ""
                keep(absolute, f"{tag.name}[{name}{suffix}]", value.strip(ASCII_WHITESPACE))

        if tag.name == "script" and str(tag.get("type", "")).strip().lower() in SCRIPT_TYPES:
            for absolute, api, literal in script_urls(tag.get_text()):
                keep(absolute, f"script[{api}]", literal)
    return [(absolute, origin, literal) for absolute, (origin, literal) in found.items()]
