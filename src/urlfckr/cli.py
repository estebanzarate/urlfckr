"""Command-line interface."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import signal
import time
import webbrowser
from pathlib import Path

import httpx

from urlfckr.console import Console
from urlfckr.crawler import SAVED_OPTIONS, Crawler
from urlfckr.report import build_html
from urlfckr.session import load_session
from urlfckr.viewer import Viewer, create_server

BANNER = """
╦ ╦╦═╗╦  ╔═╗╔═╗╦╔═╦═╗
║ ║╠╦╝║  ╠╣ ║  ╠╩╗╠╦╝
╚═╝╩╚═╩═╝╚  ╚═╝╩ ╩╩╚═
"""

DEFAULT_USER_AGENT = "urlfckr/3.6 (authorized security assessment)"


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Help output with a wide, aligned option column."""

    def __init__(self, prog: str) -> None:
        width = min(shutil.get_terminal_size().columns - 2, 100)
        super().__init__(prog, max_help_position=30, width=width)


def build_parser() -> argparse.ArgumentParser:
    examples = """examples:
  %(prog)s -u https://example.com
  %(prog)s -l scope.txt
  %(prog)s -u https://example.com -o acme --html
  %(prog)s -u https://example.com --session acme
  %(prog)s --session acme.txt
  %(prog)s -u https://example.com --pdf --html
  %(prog)s --view report.html
  %(prog)s -u https://example.com -H "Cookie: session=abc" -k
"""
    parser = argparse.ArgumentParser(
        prog="urlfckr",
        usage="%(prog)s (-u URL | -l FILE | --session FILE | --view FILE) [options]",
        description="Recursively discover subdomains from HTML links.",
        epilog=examples,
        formatter_class=HelpFormatter,
        add_help=False,
    )

    target = parser.add_argument_group("target")
    target.add_argument("-u", metavar="URL", help="target URL, including http:// or https://")
    target.add_argument("-l", metavar="FILE", help="scope list: URLs, hosts, *.domain and !exclusions")

    limits = parser.add_argument_group("limits and speed")
    limits.add_argument("-d", metavar="DEPTH", type=int, default=0, help="maximum depth, 0 = unlimited (default: 0)")
    limits.add_argument("-m", metavar="N", type=int, default=0, help="maximum requested URLs, 0 = unlimited (default: 0)")
    limits.add_argument("-w", metavar="N", type=int, default=5, help="concurrent requests (default: 5)")
    limits.add_argument("-r", metavar="SECONDS", type=float, default=0.2, help="seconds between requests (default: 0.2)")
    limits.add_argument("-t", metavar="SECONDS", type=float, default=10, help="request timeout (default: 10)")

    http = parser.add_argument_group("http")
    http.add_argument("-a", metavar="STRING", default=DEFAULT_USER_AGENT, help="User-Agent")
    http.add_argument("-H", metavar="HEADER", action="append", default=[], dest="headers", help="'Name: Value' (repeatable)")
    http.add_argument("-hf", metavar="FILE", dest="headers_file", help="file with one 'Name: Value' per line")
    http.add_argument("-k", action="store_true", help="skip TLS certificate verification")

    output = parser.add_argument_group("output")
    output.add_argument("--html", metavar="FILE", nargs="?", const="", help="HTML report with URL tree and responses (report.html)")
    output.add_argument("--pdf", metavar="FILE", nargs="?", const="", help="save the URLs of PDF files (pdfs.txt)")
    output.add_argument("--view", metavar="FILE", nargs="?", const="", help="open a report with file downloads and metadata")
    output.add_argument("--session", metavar="FILE", nargs="?", const="", help="save and resume progress (session.txt)")
    output.add_argument("-o", metavar="PREFIX", help="prefix for output file names")

    other = parser.add_argument_group("other")
    other.add_argument("-nd", action="store_true", help="do not resolve subdomains in DNS")
    other.add_argument("-h", action="help", help="show this help and exit")
    return parser


def output_name(value: str, default: str, extension: str, prefix: str | None, *accepted: str) -> str:
    """Resolve a requested file name, adding its default, extension and prefix."""
    name = value or default
    if not name.lower().endswith((extension, *accepted)):
        name = f"{name}{extension}"
    if not prefix:
        return name
    path = Path(name)
    start = f"{Path(prefix).name}_"
    if path.name.startswith(start):
        return name
    if path.parent == Path("."):
        return f"{prefix}_{name}"
    return str(path.with_name(f"{start}{path.name}"))


def save_report(crawler: Crawler, name: str) -> bool:
    """Write the HTML report and tell the user the outcome."""
    content = build_html(
        crawler.confirmed, crawler.title, crawler.responses, crawler.listings, crawler.kinds, crawler.header_host,
        sources=crawler.sources,
    )
    return save_output(crawler.console, name, content, "no URLs found")


def save_output(console: Console, name: str, content: str, empty_reason: str) -> bool:
    """Write an output file, or explain why it was not created."""
    if not content:
        console.log("SKIPPED", f"{name} not created: {empty_reason}", "warning")
        return True
    try:
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(content, encoding="utf-8", errors="replace")
    except OSError as error:
        console.log("ERROR", str(error), "error")
        return False
    console.log("SAVED", name, "success")
    return True


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line, taking the saved options of a resumed session as defaults."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.view is not None:
        if args.u or args.l or args.session is not None:
            parser.error("--view cannot be combined with -u, -l or --session")
        if not (args.view and Path(args.view).is_file()):
            args.view = output_name(args.view, "report", ".html", args.o, ".htm")
    elif args.session is None:
        if not (args.u or args.l):
            parser.error("-u, -l, --session or --view is required")
    else:
        name = args.session
        if not (name and Path(name).is_file()):
            name = output_name(name, "session", ".txt", args.o)
        try:
            state = load_session(name)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        if state:
            if args.u or args.l:
                parser.error(f"{name} already exists: resume it without -u/-l, or choose another name")
            parser.set_defaults(**{key: value for key, value in state["options"].items() if key in SAVED_OPTIONS})
            args = parser.parse_args(argv)
        elif not (args.u or args.l):
            parser.error(f"session file not found: {name}")
        args.session = name
    if args.w < 1 or min(args.r, args.d, args.m) < 0 or args.t <= 0:
        parser.error("numeric options must not be negative, -w must be at least 1 and -t greater than 0")
    if args.html is not None:
        args.html = output_name(args.html, "report", ".html", args.o, ".htm")
    if args.pdf is not None:
        args.pdf = output_name(args.pdf, "pdfs", ".txt", args.o)
    return args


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


async def run_crawler(crawler: Crawler) -> None:
    loop = asyncio.get_running_loop()
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signum, crawler.stop)
    except NotImplementedError:
        pass
    await crawler.run()


def print_summary(crawler: Crawler, elapsed: float) -> None:
    console = crawler.console
    print(f"\n{console.paint('=' * 60, 'dim')}\n{console.paint('RESULTS', 'title')}\n")
    rows = [("Analyzed URLs", crawler.analyzed, "info")]
    rows += [(f"  HTTP {status}", count, "dim") for status, count in sorted(crawler.statuses.items())]
    rows += [(f"  {name}", count, "error") for name, count in crawler.errors.most_common()]
    if crawler.excluded:
        rows.append(("Skipped unsafe", crawler.excluded, "warning"))
    if crawler.pending:
        rows.append(("Left in queue", len(crawler.pending), "warning"))
    rows.append(("Subdomains", len(crawler.subdomains), "success"))
    rows.append(("PDF files", len(crawler.pdfs), "info"))
    rows.append(("Directory listings", len(crawler.listings), "warning" if crawler.listings else "dim"))
    rows.append(("Time", f"{elapsed:.1f}s", "info"))
    for label, value, style in rows:
        print(f"  {label:<20}{console.paint(str(value), style)}")
    if crawler.first_error:
        print(f"\n  First error: {console.clean(crawler.first_error)}")

    if crawler.listings:
        print(f"\n{console.paint('DIRECTORY LISTINGS', 'title')}\n")
        for url in sorted(crawler.listings):
            print(f"  {console.paint(console.clean(url), 'warning')}")

    if crawler.subdomains:
        print(f"\n{console.paint('SUBDOMAINS', 'title')}\n")
        width = max(map(len, crawler.subdomains))
        for name, data in sorted(crawler.subdomains.items()):
            details = ", ".join(data["addresses"])
            if not data["in_scope"]:
                details = f"{details} (out of scope)".strip()
            print(f"  {console.paint(name.ljust(width), 'success')}  {console.paint(details, 'dim')}")


def serve_report(args: argparse.Namespace, console: Console) -> int:
    """Serve a saved report on the loopback interface until Ctrl+C."""
    client = httpx.Client(headers={"User-Agent": args.a}, timeout=args.t, verify=not args.k)
    with client:
        try:
            viewer = Viewer(args.view, parse_headers(args), client, args.r)
            server = create_server(viewer)
        except (OSError, ValueError, KeyError) as error:
            console.log("ERROR", str(error), "error")
            return 1
        address = f"http://127.0.0.1:{server.server_address[1]}/?token={viewer.token}"
        console.log("VIEW", address, "success")
        console.log("INFO", "Press Ctrl+C to stop")
        webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()
        finally:
            server.server_close()
    return 0


def main() -> int:
    args = parse_arguments()
    console = Console()
    if args.view is not None:
        return serve_report(args, console)
    try:
        crawler = Crawler(args, parse_headers(args))
    except (OSError, ValueError) as error:
        console.log("ERROR", str(error), "error")
        return 1

    for line in BANNER.splitlines():
        print(console.paint(line[:9], "success") + console.paint(line[9:], "error"))
    console.log("TARGET", crawler.title)
    console.log("SCOPE", crawler.scope.describe())
    if crawler.resumed:
        console.log("RESUMED", f"{crawler.analyzed} analyzed, {len(crawler.pending)} pending")
        if crawler.used_headers and not crawler.headers:
            console.log("WARNING", "The first run used custom headers; pass -H or -hf again", "warning")
    print()
    start = time.monotonic()
    try:
        with console.quiet_terminal():
            asyncio.run(run_crawler(crawler))
    except OSError as error:
        console.log("ERROR", str(error), "error")
        return 1
    print_summary(crawler, time.monotonic() - start)
    if args.session:
        print()
        console.log("SESSION", f"{len(crawler.pending)} pending, saved to {args.session}", "success")
    saved = True
    if args.pdf is not None or args.html is not None:
        print()
    if args.pdf is not None:
        content = "".join(f"{url}\n" for url in crawler.pdfs)
        saved = save_output(console, args.pdf, content, "no PDF files found")
    if args.html is not None:
        saved = save_report(crawler, args.html) and saved
    return 0 if saved else 1
