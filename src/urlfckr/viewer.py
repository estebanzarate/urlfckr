"""Local web server that adds file actions to a saved report."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from urlfckr.media import classify, extract_metadata
from urlfckr.report import build_html

MAX_FILE_BYTES = 50 * 1024 * 1024
IMAGE_TYPES = {".jpg": "image/jpeg", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".tif": "image/tiff"}
DATA_BLOCK = re.compile(r'<script type="application/json" id="data">(.*?)</script>', re.DOTALL)


def load_report(path: str) -> dict:
    """Return the data embedded in a report file."""
    match = DATA_BLOCK.search(Path(path).read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"{path} is not a urlfckr report")
    return json.loads(match.group(1))


class Viewer:
    """Fetch, store and describe the images and PDFs listed in a report."""

    def __init__(self, report: str, headers: dict[str, str], client: httpx.Client, delay: float = 0.0) -> None:
        self.data = load_report(report)
        self.headers = headers
        self.client = client
        self.delay = delay
        self.folder = Path(report).with_name(f"{Path(report).stem}_files")
        self.results = Path(report).with_name(f"{Path(report).stem}_analysis.json")
        self.token = secrets.token_urlsafe(24)
        self.files = {url for url, _ in self.data["urls"] if url in self.data["kinds"]}

    def page(self) -> str:
        data = self.data
        return build_html(
            dict(data["urls"]), data["title"], data["responses"], data["listings"],
            data["kinds"], data["header_host"], self.token, data.get("sources"),
        )

    def analysis(self) -> dict[str, dict]:
        """Return the metadata gathered so far."""
        if not self.results.is_file():
            return {}
        return json.loads(self.results.read_text(encoding="utf-8"))

    def metadata(self, url: str) -> dict[str, str]:
        """Read the metadata of a file and remember it for later sessions."""
        found = extract_metadata(self.fetch(url)[0])
        results = self.analysis() | {url: found}
        temporary = self.results.with_name(f"{self.results.name}.tmp")
        temporary.write_text(json.dumps(results), encoding="utf-8")
        temporary.replace(self.results)
        return found

    def path_for(self, url: str) -> Path:
        """Return the local file of a URL, with a name that cannot leave the folder."""
        name = PurePosixPath(unquote(urlsplit(url).path)).name
        name = re.sub(r"[^\w.\-]", "_", name)[-80:] or "file"
        return self.folder / f"{hashlib.sha256(url.encode()).hexdigest()[:10]}_{name}"

    def fetch(self, url: str) -> tuple[bytes, str]:
        """Return the content and type of a file, from disk if it was downloaded."""
        if url not in self.files:
            raise ValueError("URL is not a file listed in the report")
        local = self.path_for(url)
        suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
        guessed = IMAGE_TYPES.get(suffix, f"image/{suffix.lstrip('.')}")
        if local.is_file():
            return local.read_bytes(), guessed
        header_host = self.data["header_host"]
        allowed = header_host is None or urlsplit(url).hostname == header_host
        time.sleep(self.delay)
        self.client.cookies.clear()
        with self.client.stream("GET", url, headers=self.headers if allowed else {}) as response:
            if not response.is_success:
                raise ValueError(f"The server answered HTTP {response.status_code}")
            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > MAX_FILE_BYTES:
                    raise ValueError("File is larger than 50 MB")
            return bytes(content), response.headers.get("content-type", "").split(";")[0].lower()

    def download(self, url: str) -> None:
        content, _ = self.fetch(url)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path_for(url).write_bytes(content)

    def delete(self, url: str) -> None:
        if url not in self.files:
            raise ValueError("URL is not a file listed in the report")
        self.path_for(url).unlink(missing_ok=True)
        if self.folder.is_dir() and not any(self.folder.iterdir()):
            self.folder.rmdir()

    def downloads(self) -> dict[str, dict]:
        paths = ((url, self.path_for(url)) for url in self.files)
        return {url: {"path": str(path), "size": path.stat().st_size} for url, path in paths if path.is_file()}

    def preview(self, url: str) -> tuple[bytes, str]:
        content, content_type = self.fetch(url)
        if classify(url, content_type) != "image" or not content_type.startswith("image/"):
            raise ValueError("The server did not return an image")
        return content, content_type


def create_server(viewer: Viewer) -> ThreadingHTTPServer:
    """Build a server bound to the loopback interface and guarded by a token."""
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send(self, status: int, content: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            headers = {
                "Content-Type": content_type,
                "Content-Length": str(len(content)),
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            } | (extra or {})
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(content)

        def _json(self, value: object, status: int = 200) -> None:
            self._send(status, json.dumps(value).encode(), "application/json")

        def _handle(self, method: str) -> None:
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            port = self.server.server_address[1]
            local = self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")
            token = query.get("token", [""])[0]
            if not local or not secrets.compare_digest(token.encode(), viewer.token.encode()):
                self._json({"error": "Forbidden"}, 403)
                return
            url = query.get("url", [""])[0]
            route = (method, parts.path)
            try:
                with lock:
                    if route == ("GET", "/"):
                        self._send(200, viewer.page().encode("utf-8", errors="replace"), "text/html; charset=utf-8")
                    elif route == ("GET", "/api/files"):
                        self._json(viewer.downloads())
                    elif route == ("GET", "/api/analysis"):
                        self._json(viewer.analysis())
                    elif route == ("GET", "/api/metadata"):
                        self._json(viewer.metadata(url))
                    elif route == ("GET", "/api/preview"):
                        content, content_type = viewer.preview(url)
                        sandbox = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
                        self._send(200, content, content_type, {"Content-Security-Policy": sandbox})
                    elif route == ("POST", "/api/download"):
                        viewer.download(url)
                        self._json(viewer.downloads())
                    elif route == ("POST", "/api/delete"):
                        viewer.delete(url)
                        self._json(viewer.downloads())
                    else:
                        self._json({"error": "Not found"}, 404)
            except (OSError, ValueError, httpx.HTTPError) as error:
                self._json({"error": str(error) or type(error).__name__}, 502)

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)
