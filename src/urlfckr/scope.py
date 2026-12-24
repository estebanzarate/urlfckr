"""URL normalization and scope decisions."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit

import tldextract

DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_url(url: str) -> str | None:
    """Return the canonical form of an HTTP(S) URL, or None if it is not crawlable."""
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if scheme not in DEFAULT_PORTS or not re.fullmatch(r"[\w.\-]+|[0-9a-f:]+", host):
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port and port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    path = urljoin("http://x/", "/" + parts.path.lstrip("/"))[len("http://x"):]
    return urlunsplit((scheme, netloc, path, parts.query, ""))
HOSTNAME = re.compile(r"(?:[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?\.)+[a-z0-9-]+|localhost")


def registrable_domain(host: str) -> str:
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        extractor = tldextract.TLDExtract(suffix_list_urls=(), include_psl_private_domains=True)
        return extractor(host).top_domain_under_public_suffix or host


def _matches(host: str, hosts: frozenset[str], wildcards: frozenset[str]) -> bool:
    return host in hosts or any(host.endswith(f".{domain}") for domain in wildcards)


class Scope:
    """Decide which hosts may be requested and which names are worth reporting."""

    def __init__(
        self,
        hosts: Iterable[str] = (),
        wildcards: Iterable[str] = (),
        excluded_hosts: Iterable[str] = (),
        excluded_wildcards: Iterable[str] = (),
        domains: Iterable[str] = (),
    ) -> None:
        self.hosts = frozenset(hosts)
        self.wildcards = frozenset(wildcards)
        self.excluded_hosts = frozenset(excluded_hosts)
        self.excluded_wildcards = frozenset(excluded_wildcards)
        self.domains = frozenset(domains) or frozenset(map(registrable_domain, self.hosts | self.wildcards))
        alternatives = "|".join(re.escape(domain) for domain in sorted(self.domains, key=len, reverse=True))
        self.pattern = re.compile(
            rf"(?<![A-Za-z0-9_-])(?:[A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?\.)+"
            rf"(?:{alternatives})(?![A-Za-z0-9_-]|\.[A-Za-z0-9])",
            re.IGNORECASE,
        )

    @classmethod
    def for_target(cls, host: str, root: str | None = None) -> Scope:
        """Scope a single target: a root domain and all of its subdomains."""
        root = (root or registrable_domain(host)).lower().strip(".")
        return cls(hosts=[root], wildcards=[root], domains=[root])

    @classmethod
    def from_entries(cls, lines: Iterable[str]) -> tuple[Scope, list[str]]:
        """Build a scope and its starting URLs from a program scope list.

        URLs and hostnames allow that exact host, '*.domain' allows its subdomains
        and a leading '!' excludes either form.
        """
        included: tuple[set[str], set[str]] = (set(), set())
        excluded: tuple[set[str], set[str]] = (set(), set())
        urls: list[str] = []
        for number, line in enumerate(lines, 1):
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            negated = entry.startswith("!")
            entry = entry.lstrip("!").strip()
            scheme, separator, rest = entry.partition("://")
            rest = rest if separator else scheme
            wildcard = rest.startswith("*.")
            url = None
            if wildcard:
                host = rest[2:].rstrip("/").lower()
            else:
                url = normalize_url(entry if separator else f"https://{entry}")
                host = urlsplit(url).hostname if url else ""
            is_range = re.fullmatch(r"[\d.]+/\d+", rest)
            if not HOSTNAME.fullmatch(host) or "*" in entry[2 if wildcard and not separator else len(entry):] or is_range:
                raise ValueError(f"Unsupported scope entry on line {number}: {line.strip()}")
            (excluded if negated else included)[wildcard].add(host)
            if url and not negated:
                urls.append(url)
        scope = cls(*included, *excluded)
        for domain in sorted(included[1]):
            candidates = [host for host in (domain, f"www.{domain}") if scope.contains(host)]
            if candidates:
                urls.append(f"https://{candidates[0]}/")
        seeds = [url for url in dict.fromkeys(urls) if scope.contains(urlsplit(url).hostname)]
        if not seeds:
            raise ValueError("The scope list has no usable starting URL")
        return scope, seeds

    def to_dict(self) -> dict[str, list[str]]:
        names = ("hosts", "wildcards", "excluded_hosts", "excluded_wildcards", "domains")
        return {name: sorted(getattr(self, name)) for name in names}

    def describe(self) -> str:
        if self.hosts == self.wildcards == self.domains:
            return next(iter(self.domains))
        excluded = len(self.excluded_hosts) + len(self.excluded_wildcards)
        return f"{len(self.hosts)} hosts, {len(self.wildcards)} wildcards, {excluded} excluded"

    def contains(self, host: str) -> bool:
        if _matches(host, self.excluded_hosts, self.excluded_wildcards):
            return False
        return _matches(host, self.hosts, self.wildcards)

    def parents(self, host: str) -> list[str]:
        """Return the host and every intermediate subdomain below a known domain."""
        matches = [domain for domain in self.domains if host.endswith(f".{domain}")]
        if not matches:
            return []
        domain = max(matches, key=len)
        labels = host[: -len(domain) - 1].split(".")
        return [f"{'.'.join(labels[i:])}.{domain}" for i in range(len(labels))]
