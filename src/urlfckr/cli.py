"""Command-line interface."""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import signal
import time
from collections import Counter
from pathlib import Path

from urlfckr.analysis import DOCUMENT_EXTENSIONS
from urlfckr.console import Console
from urlfckr.crawler import Crawler
from urlfckr.models import Results
from urlfckr.reports import build_document_report, build_html, build_secret_report, build_url_report, save_results

BANNER = """
╦ ╦╦═╗╦  ╔═╗╔═╗╦╔═╦═╗
║ ║╠╦╝║  ╠╣ ║  ╠╩╗╠╦╝
╚═╝╩╚═╩═╝╚  ╚═╝╩ ╩╩╚═
"""

DEFAULT_USER_AGENT = "urlfckr/2.0 (authorized security assessment)"


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Aligned two-column help with short and long flags in fixed positions."""

    def __init__(self, prog: str) -> None:
        width = min(shutil.get_terminal_size().columns - 2, 100)
        super().__init__(prog, max_help_position=34, width=width)

    def _format_action_invocation(self, action: argparse.Action) -> str:
        if not action.option_strings:
            return super()._format_action_invocation(action)
        short = next((flag for flag in action.option_strings if not flag.startswith("--")), None)
        long = next((flag for flag in action.option_strings if flag.startswith("--")), "")
        invocation = f"{short}, {long}" if short else f"    {long}"
        if action.nargs == 0:
            return invocation
        return f"{invocation} {self._format_args(action, action.dest.upper())}"
def build_parser() -> argparse.ArgumentParser:
    examples = """examples:
  Basic scan
    %(prog)s -u https://example.com

  Every target of a bug bounty scope in a single crawl
    %(prog)s -l scope.txt --html report

  Verbose scan through Burp
    %(prog)s -u https://example.com -v -p http://127.0.0.1:8080 -k

  Resumable scan (stop with Ctrl+C, run again to continue)
    %(prog)s -u https://example.com --session audit.session
    %(prog)s --session audit.session

  Authenticated scan, saving TXT and JSON
    %(prog)s -u https://example.com -H "Cookie: session=abc" -o audit --lists -j
"""
    parser = argparse.ArgumentParser(
        prog="urlfckr",
        usage="%(prog)s (-u URL | -l FILE | --session FILE) [options]",
        description="Recursively discover in-scope URLs and subdomains. Use only with authorization.",
        epilog=examples,
        formatter_class=HelpFormatter,
        add_help=False,
    )

    target = parser.add_argument_group("target")
    target.add_argument("-u", "--url", help="target URL, including http:// or https://")
    target.add_argument("-l", "--list", metavar="FILE", help="scope list: URLs, hosts, *.domain and !exclusions")
    target.add_argument("-s", "--scope", metavar="DOMAIN", help="scope root (default: registrable domain)")

    limits = parser.add_argument_group("crawl limits")
    limits.add_argument("-d", "--max-depth", metavar="DEPTH", type=int, default=0, help="maximum depth, 0 = unlimited (default: 0)")
    limits.add_argument("-m", "--max-pages", metavar="N", type=int, default=5000, help="maximum requested URLs, 0 = unlimited (default: 5000)")
    limits.add_argument("--max-variants", metavar="N", type=int, default=30, help="maximum similar URLs, 0 = unlimited (default: 30)")
    limits.add_argument("--max-size", metavar="MB", type=int, default=5, help="maximum body size in MB (default: 5)")
    limits.add_argument("-x", "--exclude", metavar="REGEX", action="append", default=[], help="regex of URLs not to request (repeatable)")
    limits.add_argument("--no-default-exclude", action="store_true", help="also request logout/delete-like URLs")

    speed = parser.add_argument_group("performance")
    speed.add_argument("-w", "--workers", metavar="N", type=int, default=5, help="concurrent requests (default: 5)")
    speed.add_argument("-r", "--rate-limit", metavar="SECONDS", type=float, default=0.2, help="seconds between requests (default: 0.2)")
    speed.add_argument("-t", "--timeout", metavar="SECONDS", type=float, default=10, help="request timeout in seconds (default: 10)")
    speed.add_argument("--retries", metavar="N", type=int, default=2, help="retries on HTTP 429/503 (default: 2)")

    http = parser.add_argument_group("http")
    http.add_argument("-a", "--user-agent", metavar="STRING", default=DEFAULT_USER_AGENT, help="custom User-Agent")
    http.add_argument("-H", "--header", metavar="HEADER", action="append", default=[], dest="headers", help="'Name: Value' (repeatable)")
    http.add_argument("--headers-file", metavar="FILE", help="file with one 'Name: Value' per line")
    http.add_argument("--headers-all-hosts", action="store_true", help="send custom headers to all in-scope hosts")
    http.add_argument("-p", "--proxy", metavar="URL", help="HTTP proxy, e.g. http://127.0.0.1:8080")
    http.add_argument("-k", "--insecure", action="store_true", help="skip TLS certificate verification")
    http.add_argument("--no-resolve", action="store_true", help="skip DNS resolution of subdomains")

    output = parser.add_argument_group("output (nothing is saved unless requested)")
    output.add_argument("-o", "--output", metavar="PREFIX", help="prefix for every output file name")
    output.add_argument("--lists", action="store_true", help="plain URL and subdomain lists (*.txt)")
    output.add_argument("-j", "--json", action="store_true", dest="json_output", help="save all results as JSON (results.json)")
    output.add_argument("--urls", metavar="FILE", nargs="?", const="", help="organized URL report (urls.txt)")
    output.add_argument("--html", metavar="FILE", nargs="?", const="", help="filterable HTML report (html.html)")
    output.add_argument("--docs", metavar="FILE", nargs="?", const="", help="sensitive file URLs (docs.txt)")
    output.add_argument("--secrets", metavar="FILE", nargs="?", const="", help="exposed secrets, masked (secrets.txt)")
    output.add_argument("--show-secrets", action="store_true", help="store secrets in clear text")
    output.add_argument("--ext", metavar="LIST", help="comma-separated extensions for --docs and --html")
    output.add_argument("--verify", action="store_true", help="check those files with HEAD requests")
    output.add_argument("--session", metavar="FILE", nargs="?", const="", help="save and resume progress (session.session)")
    output.add_argument("-v", "--verbose", action="store_true", help="keep one line per requested URL")
    output.add_argument("--no-color", action="store_true", help="disable colored output")
    output.add_argument("-h", "--help", action="help", help="show this help and exit")
    return parser
def with_extension(value: str, extension: str, *accepted: str) -> str:
    """Append the default extension unless the name already has an accepted one."""
    if value.lower().endswith((extension, *accepted)):
        return value
    return f"{value}{extension}"


def with_prefix(value: str, prefix: str) -> str:
    """Prepend the output prefix to a file name unless it already has it."""
    path = Path(value)
    start = f"{Path(prefix).name}_"
    if path.name.startswith(start):
        return value
    if path.parent == Path("."):
        return f"{prefix}_{value}"
    return str(path.with_name(f"{start}{path.name}"))


def normalize_file_names(args: argparse.Namespace) -> None:
    """Resolve default names, extensions and the shared prefix of every output file."""
    if args.output:
        args.output = re.sub(r"(?i)\.(txt|json)$", "", args.output)
    for option, extension, accepted in (
        ("urls", ".txt", ()),
        ("html", ".html", (".htm",)),
        ("docs", ".txt", ()),
        ("secrets", ".txt", ()),
        ("session", ".session", ()),
    ):
        value = getattr(args, option)
        if value is None or (option == "session" and value and Path(value).exists()):
            continue
        name = with_extension(value or option, extension, *accepted)
        setattr(args, option, with_prefix(name, args.output) if args.output else name)


def parse_headers(args: argparse.Namespace) -> dict[str, str]:
    lines = []
    if args.headers_file:
        lines += Path(args.headers_file).read_text(encoding="utf-8").splitlines()
    lines += args.headers
    headers = {}
    for line in (line.strip() for line in lines):
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition(":")
        if not separator or not name.strip():
            raise ValueError("Invalid header, expected 'Name: Value'")
        headers[name.strip()] = value.strip()
    return headers
async def run_crawler(crawler: Crawler) -> Results:
    loop = asyncio.get_running_loop()

    def stop() -> None:
        crawler.stopping = True
        crawler.console.log("INTERRUPTED", "Finishing in-flight requests...", "warning")

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signum, stop)
    except NotImplementedError:
        pass
    return await crawler.run()
def report_outcome(console: Console, name: str, reason: str | None) -> None:
    """Tell the user whether a requested file was saved and, if not, why."""
    if reason is None:
        console.log("SAVED", name, "success")
        return
    stale = " (the existing file is from an earlier run)" if Path(name).exists() else ""
    console.log("SKIPPED", f"{name} not created: {reason}{stale}", "warning")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.workers < 1 or min(args.rate_limit, args.max_depth, args.max_pages, args.max_variants, args.retries) < 0:
        parser.error("numeric options must not be negative and --workers must be at least 1")
    if (args.ext or args.verify) and args.docs is None and args.html is None:
        parser.error("--ext and --verify require --docs or --html")
    args.extensions = DOCUMENT_EXTENSIONS
    if args.ext:
        args.extensions = tuple(item.strip().lstrip(".").lower() for item in args.ext.split(",") if item.strip(". "))
        if not args.extensions:
            parser.error("--ext needs at least one extension")

    if args.list and args.scope:
        parser.error("--scope cannot be combined with --list")
    normalize_file_names(args)
    console = Console(not args.no_color)
    try:
        crawler = Crawler(args, parse_headers(args))
        for line in BANNER.splitlines():
            print(console.paint(line[:9], "success") + console.paint(line[9:], "error"))
        console.log("TARGET", crawler.target)
        console.log("SCOPE", crawler.scope.describe())
        if crawler.headers and not crawler.header_host and not args.headers_all_hosts:
            console.log("WARNING", "Custom headers are not sent; add --headers-all-hosts to send them", "warning")
        if crawler.resumed:
            console.log("RESUMED", f"{crawler.requested} requested, {len(crawler.pending)} pending")
        print()
        start = time.monotonic()
        results = asyncio.run(run_crawler(crawler))
    except (OSError, ValueError, re.error) as error:
        console.log("ERROR", str(error), "error")
        return 1

    skipped = Counter(page.note for page in results.pages.values() if page.status is None and page.note)
    print(f"\n{console.paint('=' * 60, 'dim')}\n{console.paint('RESULTS', 'title')}\n")
    for label, value, style in (
        ("Requested", crawler.requested, "info"),
        ("In-scope URLs", len(results.pages), "success"),
        ("External URLs", len(results.external), "warning"),
        ("Secrets", len(results.secrets), "error" if results.secrets else "success"),
        ("Subdomains", len(results.subdomains), "success"),
        ("Time", f"{time.monotonic() - start:.1f}s", "info"),
    ):
        print(f"  {label:<16}{console.paint(str(value), style)}")
    for note, count in skipped.most_common(8):
        print(console.paint(f"  not fetched ({console.clean(note)}): {count}", "dim"))

    if results.subdomains:
        print(f"\n{console.paint('SUBDOMAINS', 'title')}\n")
        width = max(map(len, results.subdomains))
        for name, data in sorted(results.subdomains.items()):
            details = ", ".join(data["addresses"])
            if not data["observed"]:
                details = f"{details} (inferred)".strip()
            if not data.get("in_scope", True):
                details = f"{details} (out of scope)".strip()
            print(f"  {console.paint(name.ljust(width), 'success')}  {console.paint(details, 'dim')}")
    print()

    if crawler.session:
        console.log("SESSION", f"{len(crawler.pending)} pending, saved to {crawler.session}", "success")
    elif crawler.stopping:
        console.log("WARNING", "Progress not saved (use --session FILE to be able to resume)", "warning")
    if not any((args.output, args.urls, args.docs, args.html, args.secrets, args.lists, args.json_output)):
        console.log("INFO", "Results not saved (use --lists, -j, --html, --urls, --docs or --secrets)")
        return 0
    try:
        renderers = (
            (args.urls, build_url_report, "no URLs found"),
            (args.secrets, build_secret_report, "no secrets found"),
            (args.docs, lambda data: build_document_report(data, args.extensions), "no sensitive files found"),
            (args.html, lambda data: build_html(data, crawler.label, args.extensions), "no results to show"),
        )
        for name, render, reason in renderers:
            if name:
                content = render(results)
                if content:
                    Path(name).write_text(content, encoding="utf-8")
                report_outcome(console, name, None if content else reason)
        if args.lists or args.json_output:
            for name, reason in save_results(results, args.output, args.lists, args.json_output):
                report_outcome(console, name, reason)
    except OSError as error:
        console.log("ERROR", str(error), "error")
        return 1
    return 0
