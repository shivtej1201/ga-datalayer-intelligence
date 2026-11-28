"""Payload normalization helpers (US-09).

``flatten`` is a single-pass, iterative traversal (no recursion, no repeated
``dict.update`` of sub-results) with a configurable leaf limit. Each payload is
flattened exactly once per page analysis and the result is reused for
parameter rows, correlation and ecommerce validation.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .redaction import redact  # re-exported for backwards compatibility

__all__ = [
    "event_key", "flatten", "flatten_params", "redact", "likely_event_name", "value_type",
    "extract_measurement_ids", "extract_gtm_ids", "hash_value", "payload_hash", "comparable_dl_params",
    "is_lifecycle_event", "json_size",
]

_NON_ALNUM = re.compile(r"[^a-z0-9]")
_MID = re.compile(r"\bG-[A-Z0-9]{6,12}\b")
_GTM = re.compile(r"\bGTM-[A-Z0-9]{4,10}\b")
_EVENT_KEY_CACHE: dict[str, str] = {}

# DL keys that are GTM/transport metadata rather than event parameters.
DL_META_KEYS = {"event", "eventCallback", "eventTimeout", "event_callback", "event_timeout", "send_to",
                "eventModel", "event_name", "eventName"}
LIFECYCLE_EVENTS = {"gtm.js", "gtm.dom", "gtm.load", "gtm.init", "gtm.init_consent", "gtm.historyChange",
                    "gtm.historyChange-v2", "gtm.scrollDepth", "gtm.timer", "gtm.elementVisibility",
                    "gtm.video", "gtm.formSubmit", "gtm.linkClick", "gtm.click", "gtm.triggerGroup"}


def event_key(value: str | None) -> str:
    if not value:
        return ""
    hit = _EVENT_KEY_CACHE.get(value)
    if hit is None:
        hit = _NON_ALNUM.sub("", value.lower())
        if len(_EVENT_KEY_CACHE) < 20000:
            _EVENT_KEY_CACHE[value] = hit
    return hit


def is_lifecycle_event(name: str | None) -> bool:
    """GTM lifecycle/auto events are never forwarded to GA4 as-is."""
    return bool(name) and (name in LIFECYCLE_EVENTS or name.startswith("gtm."))


def flatten(value: Any, max_leaves: int = 1000, include_containers: bool = False) -> tuple[dict[str, Any], bool]:
    """Flatten nested dict/list into dotted paths. Returns ``(leaves, truncated)``.

    ``{"ecommerce": {"items": [{"item_id": 1}]}}`` -> ``{"ecommerce.items[0].item_id": 1}``
    Empty containers are kept as leaves so they remain visible as evidence.
    """
    out: dict[str, Any] = {}
    truncated = False
    stack: list[tuple[str, Any]] = [("", value)]
    while stack:
        prefix, cur = stack.pop()
        if isinstance(cur, dict):
            if not cur and prefix:
                out[prefix] = {}
                continue
            if include_containers and prefix:
                out[prefix] = cur
            # reversed so the resulting dict keeps natural key order
            for k in reversed(list(cur.keys())):
                stack.append((f"{prefix}.{k}" if prefix else str(k), cur[k]))
        elif isinstance(cur, list):
            if not cur or not any(isinstance(x, (dict, list)) for x in cur):
                out[prefix] = cur  # primitive arrays stay one comparable leaf
                continue
            if include_containers:
                out[prefix] = cur
            for i in range(len(cur) - 1, -1, -1):
                stack.append((f"{prefix}[{i}]", cur[i]))
        else:
            out[prefix] = cur
        if len(out) >= max_leaves:
            truncated = bool(stack)
            break
    return out, truncated


def flatten_params(value: Any, prefix: str = "") -> dict[str, Any]:
    """Backwards compatible wrapper used by v0.5 callers/tests."""
    leaves, _ = flatten(value if not prefix else {prefix: value})
    return leaves


def comparable_dl_params(leaves: dict[str, Any]) -> dict[str, Any]:
    """Map flattened DL leaves to GA-comparable parameter paths.

    * transport/GTM metadata (``event``, ``gtm.*``, callbacks) is ignored
    * ``ecommerce.`` prefix is dropped, GA4 sends ecommerce fields top level
    """
    out = {}
    for path, v in leaves.items():
        root = path.split(".", 1)[0].split("[", 1)[0]
        if root in DL_META_KEYS or root.startswith("gtm") or path.startswith("gtm."):
            continue
        if path.startswith("ecommerce."):
            path = path[len("ecommerce."):]
        elif path == "ecommerce":
            continue
        out[path] = v
    return out


def likely_event_name(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for k in ("event", "event_name", "eventName"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def extract_measurement_ids(text: str) -> set[str]:
    return set(_MID.findall(text or ""))


def extract_gtm_ids(text: str) -> set[str]:
    return set(_GTM.findall(text or ""))


def value_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "string"


def json_size(v: Any) -> int:
    try:
        return len(json.dumps(v, default=str, separators=(",", ":")))
    except (TypeError, ValueError):
        return len(str(v))


def hash_value(v: Any) -> str:
    return hashlib.sha256(repr(v).encode()).hexdigest()[:12]


def payload_hash(v: Any) -> str:
    try:
        s = json.dumps(v, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        s = repr(v)
    return hashlib.blake2b(s.encode(), digest_size=8).hexdigest()


# --- v0.5 compatibility shims -------------------------------------------------
def ecommerce_diagnostics(payload: Any) -> list[dict]:
    from .ecommerce import validate_ecommerce
    name = likely_event_name(payload) or ""
    return [{"code": f["code"], "severity": f["severity"], "message": f["message"]}
            for f in validate_ecommerce(name, payload)]


def health_score(dl: int, ga: int, matched: int, issues: int) -> float:
    """Legacy signature. New code uses :func:`app.health.compute_health`."""
    if not dl and not ga:
        return 0.0
    base = 30 + (20 if dl else 0) + (20 if ga else 0) + 30 * min(1, matched / max(dl, 1))
    return round(max(0, min(100, base - min(40, issues * 5))), 1)
