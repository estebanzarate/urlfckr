"""Classification of discovered URLs."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from urlfckr.models import Page, Results

DOCUMENT_EXTENSIONS = (
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "csv",
    "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "sql", "db", "sqlite", "mdb", "bak", "old",
    "log", "conf", "cfg", "ini", "env", "yml", "yaml", "pem", "key", "crt", "pfx", "p12", "kdbx", "apk",
)

INTERESTING_PATHS = {
    "administration": r"(?<![a-z])(admin|administrator|wp-admin|panel|dashboard|console|manage|management)(?![a-z])",
    "authentication": r"(?<![a-z])(login|signin|signup|register|auth|oauth|sso|token|password|reset)(?![a-z])",
    "api": r"(?<![a-z])(api|graphql|graphiql|swagger|openapi|api-docs|rest|soap|wsdl|actuator)(?![a-z])",
    "files": r"(?<![a-z])(upload|uploads|download|export|import|files|attachments)(?![a-z])",
    "environment": r"(?<![a-z])(debug|test|dev|staging|internal|private|secret|phpinfo|server-status)(?![a-z])",
    "backup or config": r"(?<![a-z])(backup|backups|old|config|setup|install)(?![a-z])"
    r"|\.(env|git|svn|bak|old|orig|swp|sql|db|log|conf|cfg|ini|ya?ml|zip|tar|gz|7z|rar)(?![a-z])",
    "source map": r"\.map$",
}

INTERESTING_STATUS = {401: "requires authentication", 403: "forbidden", 500: "server error"}


def status_label(page: Page) -> str:
    if page.status is not None:
        return str(page.status)
    return page.note or "pending"
def categorize(url: str, page: Page) -> list[str]:
    """Return the reasons that make a URL worth reviewing."""
    if page.found_in == "seed" and page.status == 404:
        return []
    path = urlsplit(url).path
    categories = [name for name, pattern in INTERESTING_PATHS.items() if re.search(pattern, path, re.IGNORECASE)]
    if page.status in INTERESTING_STATUS:
        categories.append(INTERESTING_STATUS[page.status])
    return categories
def is_document(url: str, extensions: tuple[str, ...]) -> bool:
    path = unquote(urlsplit(url).path).lower()
    return path.endswith(tuple(f".{extension}" for extension in extensions))
def find_documents(results: Results, extensions: tuple[str, ...]) -> list[str]:
    urls = [*results.pages, *results.external]
    return sorted(url for url in urls if is_document(url, extensions))
