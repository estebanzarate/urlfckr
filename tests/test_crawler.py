import asyncio

import httpx
import pytest

from urlfckr.analysis import is_document
from urlfckr.cli import build_parser, normalize_file_names
from urlfckr.crawler import Crawler
from urlfckr.detectors import scan
from urlfckr.extractor import Extractor
from urlfckr.models import Results
from urlfckr.reports import build_html, build_url_report, save_results
from urlfckr.scope import Scope, normalize_url

HTML = {"content-type": "text/html"}
SITE = {
    "https://example.com/": """<html><head><base href="/app/"></head><body>
        <a href="rel">r</a><img srcset="a.png 1x, //cdn.example.com/b.png 2x">
        <div data-api="/api/v1/users" data-x="https://deep.lvl.example.com/z"></div>
        <form action="/submit" method="post"></form><a href="/logout">x</a>
        <!-- <a href="/old-admin">x</a> -->
        <script src="/js/main.js"></script><a href="https://evil-example.com/">e</a></body></html>""",
}
SCRIPT = 'const a = "/hidden/panel", b = "rel2.json";'


def crawl(*extra):
    requests = []

    def handler(request):
        url = str(request.url)
        requests.append((url, request.headers.get("cookie")))
        if url == "https://example.com/js/main.js":
            return httpx.Response(200, headers={"content-type": "application/javascript"}, text=SCRIPT)
        return httpx.Response(200 if url in SITE else 404, headers=HTML, text=SITE.get(url, ""))

    args = build_parser().parse_args(["-u", "https://example.com", "-r", "0", "--no-resolve", *extra])
    crawler = Crawler(args, {"Cookie": "s=1"}, httpx.MockTransport(handler))
    return crawler, asyncio.run(asyncio.wait_for(crawler.run(), 30)), requests


def test_discovers_urls_and_subdomains():
    _, results, requests = crawl()
    urls = {url for url, _ in requests}
    for path in ("/app/rel", "/api/v1/users", "/old-admin", "/hidden/panel", "/app/rel2.json"):
        assert f"https://example.com{path}" in urls
    assert {"cdn.example.com", "lvl.example.com", "deep.lvl.example.com"} <= set(results.subdomains)


def test_respects_scope_exclusions_and_credentials():
    _, _, requests = crawl()
    urls = [url for url, _ in requests]
    assert len(urls) == len(set(urls))
    assert not any("evil-example" in url or "logout" in url or "submit" in url for url in urls)
    assert all(cookie is None for url, cookie in requests if url.split("/")[2] != "example.com")


def test_session_resumes_without_repeating_requests(tmp_path):
    path = str(tmp_path / "audit.session")
    _, first, _ = crawl("--session", path, "-m", "3")
    crawler, second, requests = crawl("--session", path)
    assert crawler.resumed and not crawler.pending
    assert set(first.pages) <= set(second.pages)
    assert len(requests) == crawler.requested - 3


def test_reports_escape_target_content():
    crawler, results, _ = crawl()
    results.pages[crawler.target].title = "</script><img src=x>"
    page = build_html(results, crawler.target, crawler.args.extensions)
    assert "</script><img" not in page and "__DATA__" not in page
    assert "=== INTERESTING ===" in build_url_report(results)


@pytest.mark.parametrize("url, expected", [
    ("HTTPS://Example.COM:443/a/../b#frag", "https://example.com/b"),
    ("javascript:alert(1)", None),
])
def test_normalize_url(url, expected):
    assert normalize_url(url) == expected


def test_scope_and_documents():
    scope = Scope.for_target("www.example.com.ar")
    assert scope.describe() == "example.com.ar"
    assert not scope.contains("evilexample.com.ar")
    assert is_document("https://example.com/.env", ("env",))


def test_detects_and_masks_secrets():
    key = "AKIA" + "Q7WJ2MXN4PLR8TZK"
    text = f'line\nconst k = "{key}";\napi_key: "your_api_key_here"\npassword = "aaaaaaaaaa"'
    findings = {}
    scan(text, "https://example.com/app.js", findings)
    [finding] = findings.values()
    assert finding["rule"] == "aws-access-key"
    assert key not in finding["value"]
    assert finding["locations"] == ["https://example.com/app.js:2"]


def test_reads_text_secrets_served_as_binary():
    def handler(request):
        if request.url.path == "/.env":
            return httpx.Response(200, headers={"content-type": "application/octet-stream"}, text='DB_PASS="k9#Lm2$xQ7vR"')
        return httpx.Response(200, headers=HTML, text='<a href="/.env">e</a>')

    args = build_parser().parse_args(["-u", "https://example.com", "-r", "0", "--no-resolve"])
    crawler = Crawler(args, {}, httpx.MockTransport(handler))
    results = asyncio.run(asyncio.wait_for(crawler.run(), 30))
    assert [item["rule"] for item in results.secrets.values()] == ["generic-secret"]


@pytest.mark.parametrize("body", [
    "%252Fwww.example.com %2Fapps.example.com",
    "https%253A%252F%252Fwww.example.com%252Fa",
    r"\u002Fwww.example.com \\u002Fapps.example.com \x2Fwww.example.com \nwww.example.com",
    "&#x2F;www.example.com &quot;apps.example.com&quot; %3Dapps.example.com",
])
def test_encoded_text_does_not_create_fake_subdomains(body):
    found = Extractor(Scope.for_target("example.com")).extract("https://example.com/", "https://example.com/", "text/plain", body)
    assert found
    assert {url.split("/")[2] for url, _ in found} <= {"www.example.com", "apps.example.com", "example.com"}


@pytest.mark.parametrize("content_type, body", [
    ("application/xml", "<urlset><url><loc><![CDATA[https://www.example.com/news]]></loc></url></urlset>"),
    ("text/html", '<a href="<![CDATA[https://www.example.com/news]]>">a</a>'),
    ("text/html", "<p>https://www.example.com/news https://www.example.com/long-title...</p>"),
])
def test_wrapped_and_truncated_urls(content_type, body):
    found = Extractor(Scope.for_target("example.com")).extract("https://example.com/s", "https://example.com/", content_type, body)
    urls = {url for url, _ in found}
    assert "https://www.example.com/news" in urls
    assert not any("CDATA" in url or "]]" in url or "long-title" in url for url in urls)


def test_default_file_extensions():
    args = build_parser().parse_args(
        ["-u", "https://example.com", "--html", "report", "--urls", "u.TXT", "--docs", "d.v2", "--session", "s", "-o", "audit.txt"]
    )
    normalize_file_names(args)
    assert (args.html, args.urls, args.docs, args.session, args.output) == ("audit_report.html", "audit_u.TXT", "audit_d.v2.txt", "audit_s.session", "audit")


def test_scope_list_rules():
    scope, seeds = Scope.from_entries(
        ["# program", "https://app.example.com/login", "api.other.org:8443", "*.example.net", "!blog.example.net"]
    )
    assert seeds == ["https://app.example.com/login", "https://api.other.org:8443/", "https://example.net/"] or seeds == [
        "https://app.example.com/login", "https://api.other.org:8443/", "https://www.example.net/"
    ]
    assert scope.contains("app.example.com") and scope.contains("dev.example.net")
    for host in ("example.com", "x.app.example.com", "example.net", "blog.example.net", "other.org"):
        assert not scope.contains(host)


@pytest.mark.parametrize("entry", ["example.*", "*.*.example.com", "10.0.0.0/24", "api-*.example.com"])
def test_scope_list_rejects_unsupported_entries(entry):
    with pytest.raises(ValueError, match="line 1"):
        Scope.from_entries([entry])


def test_list_crawl_stays_in_scope_and_resumes(tmp_path):
    scope_file = tmp_path / "scope.txt"
    scope_file.write_text("https://a.example.com\nb.other.org\n")
    requests = []

    def handler(request):
        requests.append((request.url.host, request.headers.get("x-test")))
        return httpx.Response(200, headers=HTML, text='<a href="https://out.example.com/">o</a><a href="/p">p</a>')

    def run(*extra):
        args = build_parser().parse_args(["-r", "0", "--no-resolve", "--session", str(tmp_path / "s"), *extra])
        crawler = Crawler(args, {"X-Test": "1"}, httpx.MockTransport(handler))
        return asyncio.run(asyncio.wait_for(crawler.run(), 30))

    results = run("-l", str(scope_file), "-m", "2")
    assert set(results.pages) >= {"https://a.example.com/", "https://b.other.org/"}
    results = run()
    assert {host for host, _ in requests} == {"a.example.com", "b.other.org"}
    assert all(header is None for _, header in requests)
    assert results.subdomains["out.example.com"]["in_scope"] is False
    assert "https://b.other.org/p" in results.pages


def test_flags_without_a_name_use_defaults():
    flags = ["--urls", "--html", "--docs", "--secrets", "--session"]
    for prefix, start in (([], ""), (["-o", "out/acme"], "out/acme_")):
        args = build_parser().parse_args(["-u", "https://example.com", *prefix, *flags])
        normalize_file_names(args)
        assert [args.urls, args.html, args.docs, args.secrets, args.session] == [
            f"{start}{name}" for name in ("urls.txt", "html.html", "docs.txt", "secrets.txt", "session.session")
        ]


def test_resume_retries_network_failures(tmp_path):
    def fail(request):
        raise httpx.ConnectError("certificate verify failed", request=request)

    def run(handler):
        args = build_parser().parse_args(
            ["-u", "https://example.com", "-r", "0", "--no-resolve", "--session", str(tmp_path / "a.session")]
        )
        return asyncio.run(Crawler(args, {}, httpx.MockTransport(handler)).run())

    assert all(page.status is None for page in run(fail).pages.values())
    results = run(lambda request: httpx.Response(200, headers=HTML, text=""))
    assert all(page.status == 200 and not page.note for page in results.pages.values())


def test_prefix_alone_saves_nothing_and_lists_are_opt_in(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _, results, _ = crawl()
    assert save_results(results, "acme", False, False) == []
    names = [name for name, _ in save_results(results, None, True, False)]
    assert names[:3] == ["subdomains.txt", "paths.txt", "external.txt"]
    assert save_results(results, "acme", False, True) == [("acme_results.json", None)]


def test_empty_results_create_no_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    outcome = save_results(Results(), None, True, False)
    assert all(reason for _, reason in outcome)
    assert not list(tmp_path.iterdir())
    assert build_url_report(Results()) == ""
