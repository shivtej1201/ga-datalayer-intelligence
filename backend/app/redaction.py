"""Sensitive data redaction (US-10).

Two layers:
* key based  - the parameter *name* looks sensitive (email, phone, token ...)
* value based - the *value* looks like an email, card number, JWT or bearer token

Key matching works on name tokens (``userEmail`` -> ``user``, ``email``) so that
``company`` no longer matches ``pan`` and ``discard`` no longer matches ``card``.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote_plus

_SPLIT = re.compile(r"[^a-zA-Z0-9]+|(?<=[a-z0-9])(?=[A-Z])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{12,}", re.I)
_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PHONE_VALUE = re.compile(r"^\+?[\d\s().-]{7,20}$")

# token(s) -> redaction kind. Multi-token entries match consecutive tokens.
_KEY_RULES: list[tuple[tuple[str, ...], str]] = [
    (("email",), "EMAIL"), (("e", "mail"), "EMAIL"), (("mail",), "EMAIL"),
    (("phone",), "PHONE"), (("mobile",), "PHONE"), (("tel",), "PHONE"), (("telephone",), "PHONE"), (("msisdn",), "PHONE"),
    (("password",), "PASSWORD"), (("passwd",), "PASSWORD"), (("pwd",), "PASSWORD"), (("pass", "word"), "PASSWORD"),
    (("secret",), "SECRET"), (("client", "secret"), "SECRET"),
    (("access", "token"), "TOKEN"), (("refresh", "token"), "TOKEN"), (("id", "token"), "TOKEN"),
    (("token",), "TOKEN"), (("auth",), "TOKEN"), (("authorization",), "TOKEN"), (("api", "key"), "TOKEN"), (("apikey",), "TOKEN"),
    (("session", "id"), "TOKEN"), (("sessionid",), "TOKEN"), (("cookie",), "TOKEN"),
    (("card",), "CARD"), (("cc", "number"), "CARD"), (("ccnum",), "CARD"), (("pan",), "CARD"), (("iban",), "CARD"),
    (("cvv",), "CARD"), (("cvc",), "CARD"), (("cvv2",), "CARD"), (("security", "code"), "CARD"),
    (("ssn",), "NATIONAL_ID"), (("national", "id"), "NATIONAL_ID"), (("aadhaar",), "NATIONAL_ID"), (("passport",), "NATIONAL_ID"),
]
# Tokens that make a "card" key harmless (gift card type, card brand ...).
_SAFE_COMPANIONS = {"type", "brand", "count", "name", "layout", "style", "position", "index", "title", "category"}
_KEY_CACHE: dict[str, str | None] = {}


def _tokens(key: str) -> list[str]:
    return [t.lower() for t in _SPLIT.split(key) if t]


def sensitive_key_kind(key: str) -> str | None:
    """Return the redaction kind for a parameter name, or ``None``."""
    leaf = str(key).rsplit(".", 1)[-1].split("[")[0]
    cached = _KEY_CACHE.get(leaf)
    if cached is not None or leaf in _KEY_CACHE:
        return cached
    toks = _tokens(leaf)
    kind = None
    for pattern, k in _KEY_RULES:
        n = len(pattern)
        for i in range(len(toks) - n + 1):
            if tuple(toks[i:i + n]) == pattern:
                if k == "CARD" and pattern == ("card",) and _SAFE_COMPANIONS & set(toks):
                    continue
                if k == "TOKEN" and pattern in {("auth",), ("token",)} and {"type", "method", "status", "provider"} & set(toks):
                    continue
                kind = k
                break
        if kind:
            break
    if len(_KEY_CACHE) < 10000:
        _KEY_CACHE[leaf] = kind
    return kind


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def redact_string(value: str) -> str:
    """Value-based redaction of strings embedded anywhere (also inside URLs)."""
    if len(value) < 6:
        return value
    out = value
    if "@" in out:
        out = _EMAIL.sub("[REDACTED_EMAIL]", out)
    if "eyJ" in out:
        out = _JWT.sub("[REDACTED_TOKEN]", out)
    if " " in out:
        out = _BEARER.sub(lambda m: f"{m.group(1)} [REDACTED_TOKEN]", out)
    if sum(c.isdigit() for c in out) >= 13:
        def card(m: re.Match) -> str:
            digits = re.sub(r"\D", "", m.group(0))
            return "[REDACTED_CARD]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group(0)
        out = _CARD_CANDIDATE.sub(card, out)
    return out


def _redactable(kind: str, value: Any) -> bool:
    if value is None or value == "" or value == [] or value == {} or isinstance(value, bool):
        return False  # flags such as email_opt_in=true carry no personal data
    if kind == "EMAIL" and not isinstance(value, (str, dict, list)):
        return False
    return True


def redact_value(key: str, value: Any) -> Any:
    kind = sensitive_key_kind(key) if key else None
    if kind and _redactable(kind, value):
        return f"[REDACTED_{kind}]"
    if isinstance(value, str):
        return redact_string(value)
    return value


def redact(value: Any, key: str = "", _depth: int = 0) -> Any:
    """Deep redaction of a JSON-like structure. Returns a new structure."""
    if _depth > 32:
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kind = sensitive_key_kind(str(k))
            if kind and _redactable(kind, v):
                out[k] = f"[REDACTED_{kind}]"
            else:
                out[k] = redact(v, str(k), _depth + 1)
        return out
    if isinstance(value, list):
        return [redact(v, key, _depth + 1) for v in value]
    if isinstance(value, str):
        return redact_string(value)
    return value


def redact_url(url: str) -> str:
    """Redact sensitive query values and embedded emails/tokens in a URL."""
    if not url or "?" not in url:
        return redact_string(url or "")
    base, _, rest = url.partition("?")
    query, hsh, frag = rest.partition("#")
    parts = []
    for pair in query.split("&"):
        k, eq, v = pair.partition("=")
        kd = unquote_plus(k)
        leaf = kd.split(".", 1)[1] if kd.startswith(("ep.", "epn.", "up.", "upn.")) else kd
        kind = sensitive_key_kind(leaf)
        if kind and v:
            parts.append(f"{k}=%5BREDACTED_{kind}%5D")
        else:
            decoded = unquote_plus(v)
            red = redact_string(decoded)
            parts.append(pair if red == decoded else f"{k}{eq}{red.replace(' ', '%20')}")
    return redact_string(base) + "?" + "&".join(parts) + (hsh + frag if hsh else "")
