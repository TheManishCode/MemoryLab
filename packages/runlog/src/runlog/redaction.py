"""Key redaction. The plan: before any event is written, replace any occurrence of the visitor's
key (and of known key patterns) with [REDACTED]; the same scan runs again at export.

Two layers: `Redactor` knows the exact key (worker side, memory only) and also its common
encodings; the pattern scan needs no key and runs in ingest, at export and in log scrubbing.
Every replacement increments `hits` (metric: should stay ~0; any hit alerts).
"""

import base64
import json
import logging
import re
import threading
import urllib.parse
from typing import Any

REDACTED = "[REDACTED]"
KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "anthropic_key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),
    "openai_style_key": re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{32,}"),
    "bearer_token": re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/\-]{20,}=*"),
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    # A personal access token is the credential most likely to sit in a CI log: classic tokens carry a four-letter
    # prefix and fine-grained ones carry github_pat_. Both are long enough that nothing else looks like them.
    "github_token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    # The same argument for the other three a run log carries: a Slack bot token, a Stripe secret key and an npm token.
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "stripe_key": re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    "npm_token": re.compile(r"\bnpm_[A-Za-z0-9]{36,}\b"),
    # A Basic credential is only a base64 pair, so the whole header goes: there is nothing in it worth keeping.
    "basic_auth": re.compile(r"(?i)\bauthorization\s*:\s*basic\s+[A-Za-z0-9+/=]{8,}"),
    # the whole block, not just its BEGIN line: the base64 between the lines is the secret. An unterminated block
    # is redacted to the end of the text, which over-redacts rather than leaving key material behind.
    "private_key_block": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
}
# Patterns that keep part of what they match. A connection string is the one place a password sits in plain sight, and a
# run log that records an environment records these; once the password is gone the rest is worth reading, so only the
# password is replaced and the template says which group stays.
PARTIAL_PATTERNS: dict[str, tuple[re.Pattern[str], str]] = {
    "url_credentials": (
        re.compile(r"(?P<keep>[A-Za-z][A-Za-z0-9+.\-]*://[^:@/\s]{1,64}:)(?P<secret>[^:@/\s]{1,256})(?=@)"),
        "\\g<keep>" + REDACTED,
    ),
}
_BYTE_PATTERNS = {name: re.compile(p.pattern.encode(), p.flags & ~re.UNICODE) for name, p in KEY_PATTERNS.items()}
_BYTE_PARTIAL = {
    name: (re.compile(p.pattern.encode(), p.flags & ~re.UNICODE), template.encode())
    for name, (p, template) in PARTIAL_PATTERNS.items()
}


def scan_text(text: str) -> list[str]:
    """Names of key patterns present in `text` (never the matches themselves)."""
    found = [name for name, pat in KEY_PATTERNS.items() if pat.search(text)]
    found.extend(name for name, (pat, _) in PARTIAL_PATTERNS.items() if pat.search(text))
    return found


def scan_bytes(data: bytes) -> list[str]:
    found = [name for name, pat in _BYTE_PATTERNS.items() if pat.search(data)]
    found.extend(name for name, (pat, _) in _BYTE_PARTIAL.items() if pat.search(data))
    return found


MIN_NEEDLE = 8  # same floor as SecretKey: anything shorter is not a key


def _variants(key: str) -> set[str]:
    """Strings to search for: the key and its common encodings. For base64 embedded in other
    data at any byte offset, only the characters fully determined by the key are used (the
    first and last characters mix in neighbouring bytes)."""
    raw = key.encode()
    out = {key, json.dumps(key)[1:-1], urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key), raw.hex(),
           raw.hex().upper(), key[::-1]}
    for enc in (base64.b64encode, base64.urlsafe_b64encode):
        for shift in range(3):
            body = enc(b"x" * shift + raw).decode().rstrip("=")
            start = (4 * shift + 2) // 3  # first character that depends on key bytes only
            out.add(body[start:-2])       # drop the trailing character(s) that mix in following data
            if shift == 0:
                out.add(body)             # the standalone encoding
                out.add(enc(raw).decode())
    return {v for v in out if len(v) >= MIN_NEEDLE}


class Redactor:
    """Thread-safe. Holds the key only in process memory; its repr never shows it."""

    def __init__(self, keys: list[str] | None = None) -> None:
        self._needles = sorted({v for k in keys or [] for v in _variants(k)}, key=len, reverse=True)
        self._lock = threading.Lock()
        self.hits = 0

    def __repr__(self) -> str:
        return f"Redactor(keys={len(self._needles) > 0}, hits={self.hits})"

    def text(self, value: str) -> str:
        count = 0
        for needle in self._needles:
            found = value.count(needle)
            if found:
                value = value.replace(needle, REDACTED)
                count += found
        for pat in KEY_PATTERNS.values():
            value, n = pat.subn(REDACTED, value)
            count += n
        for pat, template in PARTIAL_PATTERNS.values():
            value, n = pat.subn(template, value)
            count += n
        if count:
            with self._lock:
                self.hits += count
        return value

    def obj(self, value: Any) -> Any:
        """Redact every string (and dict key) in a JSON-like structure; returns a new object."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.obj(v) for v in value]
        if isinstance(value, dict):
            return {self.text(k) if isinstance(k, str) else k: self.obj(v) for k, v in value.items()}
        return value


class ScrubFilter(logging.Filter):
    """Log filter: scrubs messages and args so a key can never reach a log sink."""

    def __init__(self, redactor: Redactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor or Redactor()

    def _arg(self, value: Any) -> Any:
        """Numbers, booleans and None are left alone (`%d` must still format); a str is scrubbed; anything else
        is rendered with str() and scrubbed, as before."""
        if value is None or isinstance(value, bool | int | float):
            return value
        return self._redactor.text(value if isinstance(value, str) else str(value))

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redactor.text(str(record.msg))
        if isinstance(record.args, tuple):
            record.args = tuple(self._arg(a) for a in record.args)
        elif record.args:                                  # logging unwraps a lone dict into the mapping form
            record.args = {k: self._arg(v) for k, v in record.args.items()}
        return True
