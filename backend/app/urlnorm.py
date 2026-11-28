"""URL validation and normalization (US-02 / US-03).

Normalization is deterministic and policy driven so equivalent URLs collapse to
one crawl task while the original string stays available for reporting.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit, urlunsplit

DEFAULT_PORTS = {"http": 80, "https": 443}
ALLOWED_SCHEMES = {"http", "https"}
TRACKING_PARAMS = re.compile(r"^(utm_[a-z]+|gclid|fbclid|msclkid|dclid|gbraid|wbraid|_ga|_gl|mc_cid|mc_eid)$", re.I)
_UNRESERVED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PCT = re.compile(r"%([0-9A-Fa-f]{2})")
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class InvalidURL(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class NormalizationPolicy:
    trailing_slash: str = "strip"   # strip | keep | add
    sort_query: bool = False
    strip_tracking: bool = False

    @classmethod
    def from_settings(cls, s) -> "NormalizationPolicy":
        return cls(s.url_trailing_slash, s.url_sort_query, s.url_strip_tracking_params)


def _normalize_pct(component: str, safe: str) -> str:
    """Upper-case escapes, decode escaped unreserved chars, encode unsafe chars."""
    def repl(m: re.Match) -> str:
        ch = chr(int(m.group(1), 16))
        return ch if ch in _UNRESERVED else "%" + m.group(1).upper()
    component = _PCT.sub(repl, component)
    # quote() leaves existing %XX alone because '%' is in safe.
    return quote(component, safe=safe + "%")


def _remove_dot_segments(path: str) -> str:
    if "." not in path:
        return path
    out: list[str] = []
    segments = path.split("/")
    for i, seg in enumerate(segments):
        if seg == ".":
            if i == len(segments) - 1:
                out.append("")
            continue
        if seg == "..":
            if len(out) > 1:
                out.pop()
            if i == len(segments) - 1:
                out.append("")
            continue
        out.append(seg)
    result = "/".join(out)
    return result if result.startswith("/") else "/" + result


def _normalize_host(host: str) -> str:
    host = host.strip().rstrip(".").lower()
    if not host:
        raise InvalidURL("HOST_MISSING", "URL has no hostname")
    if host.startswith("[") or ":" in host:  # IPv6 literal
        return host if host.startswith("[") else f"[{host}]"
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise InvalidURL("HOST_INVALID", f"Hostname cannot be IDNA encoded: {exc}") from None
    labels = host.split(".")
    if not all(_HOST_LABEL.match(l) for l in labels):
        raise InvalidURL("HOST_INVALID", f"Invalid hostname: {host}")
    return host


def normalize_url(raw: str, policy: NormalizationPolicy | None = None) -> str:
    """Return the canonical form of ``raw`` or raise :class:`InvalidURL`."""
    policy = policy or NormalizationPolicy()
    if raw is None:
        raise InvalidURL("EMPTY", "URL is empty")
    text = raw.strip()
    if not text:
        raise InvalidURL("EMPTY", "URL is empty")
    if len(text) > 4096:
        raise InvalidURL("TOO_LONG", "URL exceeds 4096 characters")
    if any(ord(c) < 32 for c in text):
        raise InvalidURL("CONTROL_CHARS", "URL contains control characters")
    if "://" not in text and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", text):
        text = "https://" + text  # bare host such as example.com/page
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise InvalidURL("MALFORMED", str(exc)) from None
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise InvalidURL("SCHEME_NOT_ALLOWED", f"Scheme '{scheme}' is not allowed")
    if parts.username or parts.password:
        raise InvalidURL("CREDENTIALS_IN_URL", "URLs with embedded credentials are not accepted")
    try:
        port = parts.port
    except ValueError:
        raise InvalidURL("PORT_INVALID", "Invalid port") from None
    host = _normalize_host(parts.hostname or "")
    netloc = host if port in (None, DEFAULT_PORTS[scheme]) else f"{host}:{port}"

    path = _remove_dot_segments(_normalize_pct(parts.path or "/", safe="/:@!$&'()*+,;="))
    path = re.sub(r"/{2,}", "/", path)
    if policy.trailing_slash == "strip" and len(path) > 1:
        path = path.rstrip("/") or "/"
    elif policy.trailing_slash == "add" and not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path += "/"

    query = ""
    if parts.query:
        pairs = [p for p in re.split(r"[&;]", parts.query) if p]  # drops duplicate separators
        if policy.strip_tracking:
            pairs = [p for p in pairs if not TRACKING_PARAMS.match(unquote(p.split("=", 1)[0]))]
        pairs = [_normalize_pct(p, safe="=+/:@!$'()*,?") for p in pairs]
        if policy.sort_query:
            pairs.sort()
        query = "&".join(pairs)
    # Fragments never create separate crawl tasks.
    return urlunsplit((scheme, netloc, path, query, ""))


def hostname_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()
