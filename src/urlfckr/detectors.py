"""Detection of exposed secrets in response bodies and URLs."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

MAX_LOCATIONS = 20
MIN_GENERIC_ENTROPY = 3.0

RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (name, confidence, re.compile(pattern))
    for name, confidence, pattern in (
        ("private-key", "high", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"),
        ("aws-access-key", "high", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        ("google-api-key", "medium", r"\bAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])"),
        ("github-token", "high", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
        ("slack-token", "high", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
        ("slack-webhook", "high", r"https://hooks\.slack\.com/services/T[A-Za-z0-9_]+/B[A-Za-z0-9_]+/[A-Za-z0-9_]+"),
        ("stripe-secret-key", "high", r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}"),
        ("sendgrid-key", "high", r"\bSG\.[\w\-]{22}\.[\w\-]{43}"),
        ("anthropic-key", "high", r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
        ("openai-key", "high", r"\bsk-proj-[A-Za-z0-9_\-]{20,}"),
        ("jwt", "medium", r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{10,}"),
        ("credentials-in-url", "high", r"\b(?:https?|ftp|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s/:@\"'<>]+:[^\s/@\"'<>]+@[\w.\-]+"),
        (
            "generic-secret",
            "low",
            r"(?i)(?:password|passwd|db_pass|secret|secret_key|api_?key|access_?token|auth_?token|client_?secret)"
            r"[\"']?\s*(?:=>|[:=])\s*[\"']([^\"'\s]{8,128})[\"']",
        ),
    )
)
PLACEHOLDER = re.compile(r"(?i)(\$\{|\{\{|<[^>]*>|example|change_?me|placeholder|your[_\-]|x{5,}|\*{4,})")


def entropy(value: str) -> float:
    """Return the Shannon entropy of a string in bits per character."""
    return -sum(count / len(value) * math.log2(count / len(value)) for count in Counter(value).values())


def mask(value: str) -> str:
    if value.startswith("-----BEGIN"):
        return value
    return f"{value[:4]}...{value[-2:]} ({len(value)} chars)"


def scan(text: str, url: str, findings: dict[str, dict], reveal: bool = False, with_lines: bool = True) -> list[dict]:
    """Add the secrets found in text to findings and return the ones seen for the first time."""
    new = []
    for rule, confidence, pattern in RULES:
        for match in pattern.finditer(text):
            value = match.group(1) if pattern.groups else match.group(0)
            if rule == "generic-secret" and (PLACEHOLDER.search(value) or entropy(value) < MIN_GENERIC_ENTROPY):
                continue
            key = f"{rule}:{hashlib.sha256(value.encode()).hexdigest()[:16]}"
            finding = findings.get(key)
            if finding is None:
                finding = findings[key] = {
                    "rule": rule,
                    "confidence": confidence,
                    "value": value if reveal else mask(value),
                    "locations": [],
                }
                new.append(finding)
            source = url if reveal else url.replace(value, "***")
            location = f"{source}:{text.count(chr(10), 0, match.start()) + 1}" if with_lines else source
            if location not in finding["locations"] and len(finding["locations"]) < MAX_LOCATIONS:
                finding["locations"].append(location)
    return new
