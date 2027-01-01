import asyncio
import io
import json
import threading

import httpx
import pytest
from PIL import Image

from urlfckr.cli import build_parser, output_name, parse_arguments
from urlfckr.crawler import Crawler
from urlfckr.extractor import extract, refresh_target, script_urls, split_srcset
from urlfckr.report import build_html
from urlfckr.media import extract_metadata
from urlfckr.scope import Scope, normalize_url
from urlfckr.viewer import Viewer, create_server

PAGE = """<html><head><base href="/app/"><meta http-equiv="refresh" content="5; url='next'">
<link rel="preload" imagesrcset="a.png 1x, b.png 2x"></head><body>
<a href="  rel  " ping="/p1 /p2">a</a><a href="//cdn.example.com/x">b</a><a href="mailto:x@example.com">c</a>
<a href="#top">d</a><div data-url="/fake"></div><!-- <a href="/comment">x</a> -->
<script>var a="D/M/YYYY", b="es/", c="https://js.example.com/";</script>
<p>https://text.example.com/</p><form action="/submit"></form></body></html>"""


def test_extracts_only_url_attributes():
    urls = {url for url, _, _ in extract("https://example.com/", PAGE)}
    assert urls == {
        f"https://example.com{path}"
        for path in ("/app/", "/app/next", "/app/a.png", "/app/b.png", "/app/rel", "/p1", "/p2", "/submit")
    } | {"https://cdn.example.com/x"}


def test_value_parsers():
    assert list(split_srcset("/a,b.png 1x, c.png, d.png 100w")) == ["/a,b.png", "c.png", "d.png"]
    assert refresh_target("0;URL=/x") == "/x"
    assert refresh_target("30") == ""


def crawl(handler, *flags, headers=None):
    args = build_parser().parse_args(["-u", "https://example.com", "-r", "0", "-nd", *flags])
    crawler = Crawler(args, headers or {}, httpx.MockTransport(handler))
    asyncio.run(asyncio.wait_for(crawler.run(), 30))
    return crawler


def test_crawl_stays_in_scope_and_safe():
    requests = []

    def handler(request):
        requests.append((str(request.url), request.headers.get("cookie")))
        if request.url.host == "example.com" and request.url.path == "/":
            links = '<a href="https://a.b.example.com/">s</a><a href="https://other.org/">o</a>'
            links += '<a href="/logout">l</a><a href="/missing">m</a><a href="/old">r</a><form action="/send" method="post"></form>'
            return httpx.Response(200, headers={"content-type": "text/html"}, text=links)
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(404, headers={"content-type": "text/html"}, text='<a href="es/">x</a>')

    crawler = crawl(handler, headers={"Cookie": "s=1"})
    urls = {url for url, _ in requests}
    assert urls == {
        "https://example.com/",
        "https://a.b.example.com/",
        "https://example.com/missing",
        "https://example.com/old",
        "https://example.com/new",
        "https://example.com/send",
    }
    assert set(crawler.subdomains) == {"a.b.example.com"}
    assert all(cookie is None for url, cookie in requests if "a.b." in url)
    assert crawler.analyzed == 5 and crawler.excluded == 1


def test_stop_ends_the_crawl_immediately():
    async def handler(request):
        crawler_box[0].stop()
        await asyncio.sleep(60)

    args = build_parser().parse_args(["-u", "https://example.com", "-r", "0", "-nd"])
    crawler_box = [Crawler(args, {}, httpx.MockTransport(handler))]
    asyncio.run(asyncio.wait_for(crawler_box[0].run(), 5))
    assert crawler_box[0].analyzed == 0


def test_defaults_and_removed_flags():
    args = build_parser().parse_args(["-u", "https://example.com"])
    assert args.m == 0 and not args.nd
    for flag in ("--url", "-s", "-v", "-x", "--headers-file", "--max-variants", "-p"):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["-u", "https://example.com", flag, "1"])


def test_scope_list():
    scope, seeds = Scope.from_entries(["https://app.example.com/login", "*.example.net", "!blog.example.net"])
    assert seeds[0] == "https://app.example.com/login"
    assert scope.contains("dev.example.net") and not scope.contains("blog.example.net")
    with pytest.raises(ValueError):
        Scope.from_entries(["example.*"])


def test_output_names():
    assert output_name("", "html", ".html", None) == "html.html"
    assert output_name("", "html", ".html", "acme") == "acme_html.html"
    assert output_name("out/r", "html", ".html", "acme") == "out/acme_r.html"
    assert output_name("acme_r.htm", "html", ".html", "acme", ".htm") == "acme_r.htm"


def test_report_embeds_target_content_as_data():
    urls = {'https://example.com/a?q="><script>x</script>': "200"}
    page = build_html(urls, "</script><img src=x>", {})
    assert "<script>x" not in page and "<img src=x>" not in page
    assert "__DATA__" not in page and "__SCRIPT" not in page
    assert build_html({}, "t") == ""


def test_headers_go_to_every_host_of_a_scope_list(tmp_path):
    scope = tmp_path / "scope.txt"
    scope.write_text("a.example.com\nb.example.com\n")
    seen = {}

    def handler(request):
        seen[request.url.host] = request.headers.get("x-program")
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>hi</p>")

    args = build_parser().parse_args(["-l", str(scope), "-r", "0", "-nd", "--html", "r"])
    crawler = Crawler(args, {"X-Program": "me"}, httpx.MockTransport(handler))
    asyncio.run(crawler.run())
    assert seen == {"a.example.com": "me", "b.example.com": "me"}
    response = crawler.responses["https://a.example.com/"]
    assert response["head"].startswith("HTTP/1.1 200") and response["body"]


def test_headers_file_flag():
    args = build_parser().parse_args(["-u", "https://example.com", "-hf", "h.txt"])
    assert args.headers_file == "h.txt"


def test_session_resumes_with_saved_options(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requests = []

    def handler(request):
        requests.append(request.url.path)
        number = int(request.url.path.strip("/") or 0)
        link = f'<a href="/{number + 1}">n</a>' if number < 5 else ""
        return httpx.Response(200, headers={"content-type": "text/html"}, text=link)

    def run(*argv):
        crawler = Crawler(parse_arguments(list(argv)), {}, httpx.MockTransport(handler))
        asyncio.run(asyncio.wait_for(crawler.run(), 30))
        return crawler

    run("-u", "https://example.com", "-r", "0", "-nd", "-m", "2", "--session", "scan", "--html", "-o", "acme")
    args = parse_arguments(["--session", "acme_scan.txt"])
    assert (args.html, args.r, args.nd, args.m) == ("acme_report.html", 0, True, 2)
    crawler = run("--session", "acme_scan.txt", "-m", "0")
    assert requests == ["/", "/1", "/2", "/3", "/4", "/5"]
    assert crawler.analyzed == 6 and not crawler.pending
    with pytest.raises(SystemExit):
        parse_arguments(["-u", "https://example.com", "--session", "acme_scan.txt"])


def test_resume_retries_failed_requests(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def fail(request):
        raise httpx.ConnectError("certificate verify failed", request=request)

    def ok(request):
        return httpx.Response(200, headers={"content-type": "text/html"}, text="")

    def run(handler, *argv):
        crawler = Crawler(parse_arguments(list(argv)), {}, httpx.MockTransport(handler))
        asyncio.run(crawler.run())
        return crawler

    assert run(fail, "-u", "https://example.com", "-r", "0", "-nd", "--session").errors["ConnectError"] == 1
    crawler = run(ok, "--session")
    assert not crawler.errors and crawler.statuses[200] == 1


def test_parent_directories_listings_and_pdfs():
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)
        html = {"content-type": "text/html"}
        if path == "/":
            return httpx.Response(200, headers=html, text='<img src="/up/files/a.jpg"><a href="/docs/m.pdf">m</a>')
        if path == "/up/":
            text = '<title>Index of /up</title><a href="?C=N;O=D">Name</a><a href="note">n</a>'
            return httpx.Response(200, headers=html, text=text)
        return httpx.Response(403, headers=html)

    crawler = crawl(handler)
    assert sorted(requests) == ["/", "/docs/", "/up/", "/up/files/", "/up/note"]
    assert crawler.listings == ["https://example.com/up/"]
    assert crawler.pdfs == ["https://example.com/docs/m.pdf"]


def test_viewer_reads_downloads_and_deletes_files(tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (4, 3)).save(buffer, "PNG")
    url = "https://example.com/a.png"
    report = tmp_path / "report.html"
    report.write_text(build_html({url: "not requested"}, "t", header_host="example.com"))
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "image/png"}, content=buffer.getvalue())
    ))
    viewer = Viewer(str(report), {}, client)
    server = create_server(viewer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/"
    query = {"token": viewer.token, "url": url}
    try:
        with httpx.Client(trust_env=False) as browser:
            assert browser.get(base + "files").status_code == 403
            rebound = browser.get(base + "files", params=query, headers={"Host": "evil.example"})
            assert rebound.status_code == 403
            assert browser.get(base + "metadata", params=query).json()["Dimensions"] == "4 x 3"
            assert not viewer.folder.exists()
            other = query | {"url": "https://example.com/other"}
            assert browser.post(base + "download", params=other).status_code == 502
            saved = json.loads(browser.post(base + "download", params=query).text)
            assert saved[url]["size"] == len(buffer.getvalue())
            assert browser.post(base + "delete", params=query).json() == {}
            assert not viewer.folder.exists()
    finally:
        server.shutdown()
        server.server_close()


def test_script_urls_come_only_from_url_apis():
    code = """
    // fetch("https://a.test/comment")
    const u = new URL('https://a.test/url'); new Request("https:\\/\\/a.test/request");
    xhr.open("GET", "https://a.test/xhr"); location.href = "https://a.test/go";
    var plain = "https://a.test/plain"; fetch("https://a.test/id/" + id); fetch(`https://a.test/${x}`); fetch("/relative");
    """
    assert [url.rsplit("/", 1)[1] for url, _, _ in script_urls(code)] == ["url", "request", "xhr", "go"]


def test_accented_paths_have_one_canonical_form():
    assert normalize_url("https://a.test/información") == normalize_url("https://a.test/informaci%c3%b3n")


def test_form_targets_need_to_exist_when_posted():
    def handler(request):
        if request.url.path == "/":
            text = '<form action="/gone" method="post"></form><form action="/login" method="POST"></form>'
            text += '<form action="/search"></form>'
            return httpx.Response(200, headers={"content-type": "text/html"}, text=text)
        return httpx.Response(405 if request.url.path == "/login" else 404)

    crawler = crawl(handler, "--html", "r")
    assert set(crawler.confirmed) == {f"https://example.com{path}" for path in ("/", "/login", "/search")}
    assert crawler.sources["https://example.com/login"][0][1:] == ["form[action, post]", "/login"]


def test_image_coordinates():
    image = Image.new("RGB", (2, 2))
    exif = image.getexif()
    exif[0x8825] = {1: "S", 2: (34.0, 36.0, 0.0), 3: "W", 4: (58.0, 30.0, 0.0)}
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    assert extract_metadata(buffer.getvalue())["Location"] == "-34.600000,-58.500000"
