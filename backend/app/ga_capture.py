"""GA4 network observation parsing (US-11).

GA4 browser hits look like ``/g/collect?v=2&tid=G-XXX&en=event&ep.x=..``.
gtag batches several events into one POST: shared parameters are in the query
string and every body line is one event's own parameters. v0.5 only read the
URL, so batched events were silently lost. Items are encoded as
``pr1=id123~nmShirt~pr10~qt2``.

Matching is by path (``/g/collect`` + ``v=2``), so first-party / server-side GTM
endpoints are recognized as well as google-analytics.com.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

GA_COLLECT_RE = re.compile(r"/g/collect(\?|$)")
# Route pattern handed to Playwright (matched driver-side, so only these requests are intercepted)
GA_ROUTE_PATTERN = re.compile(r"/g/collect\?")
TAG_SCRIPT_PATTERN = re.compile(r"(/gtm\.js\?|/gtag/js\?)")

PROTOCOL_KEYS = {
    "v", "tid", "gtm", "_p", "_dbg", "_eu", "_s", "sid", "sct", "seg", "dl", "dt", "dr", "sr", "ul", "cid",
    "_fv", "_ss", "_ee", "_et", "en", "_gaz", "frm", "pscdl", "tfd", "_z", "uaa", "uab", "uafvl", "uamb",
    "uam", "uap", "uapv", "uaw", "are", "gcs", "gcd", "npa", "dma", "dma_cps", "_ng", "_tu", "ecid",
    "richsstsse", "gtm_up", "_gsid", "gdid", "_r", "_nsi", "_uc", "_ul", "ir", "_c", "_glv", "tag_exp",
}
ITEM_KEYS = {
    "id": "item_id", "nm": "item_name", "af": "affiliation", "cp": "coupon", "ds": "discount",
    "lp": "index", "br": "item_brand", "ca": "item_category", "c2": "item_category2",
    "c3": "item_category3", "c4": "item_category4", "c5": "item_category5", "ln": "item_list_name",
    "li": "item_list_id", "lo": "location_id", "va": "item_variant", "pr": "price", "qt": "quantity",
}
NUMERIC_ITEM_FIELDS = {"price", "quantity", "discount", "index"}
TOP_LEVEL_ALIASES = {"cu": "currency"}
_PR_KEY = re.compile(r"^pr(\d{1,3})$")


def is_ga_collect(url: str) -> bool:
    parts = urlsplit(url)
    return parts.path.endswith("/g/collect") and "v=2" in parts.query.split("&")


def _num(v: str) -> Any:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if f.is_integer() and "." not in v and "e" not in v.lower() else f


def parse_item(encoded: str) -> dict[str, Any]:
    item: dict[str, Any] = {}
    custom_k: dict[str, str] = {}
    custom_v: dict[str, str] = {}
    for part in encoded.split("~"):
        if len(part) < 2:
            continue
        key, val = part[:2], part[2:]
        if key in ITEM_KEYS:
            name = ITEM_KEYS[key]
            item[name] = _num(val) if name in NUMERIC_ITEM_FIELDS else val
        elif key[0] == "k" and key[1:].isdigit():
            custom_k[key[1:]] = val
        elif key[0] == "v" and key[1:].isdigit():
            custom_v[key[1:]] = val
    for idx, name in custom_k.items():
        if idx in custom_v:
            item[name] = custom_v[idx]
    return item


def comparable_ga_params(params: dict[str, str]) -> dict[str, Any]:
    """Return GA event parameters keyed like the DL comparable paths.

    ``ep.foo`` -> ``foo`` (string), ``epn.foo`` -> ``foo`` (number), ``cu`` -> ``currency``,
    ``pr1`` -> ``items[0].<field>``. User properties and protocol keys are dropped.
    """
    out: dict[str, Any] = {}
    items: list[tuple[int, dict]] = []
    for k, v in params.items():
        if k.startswith("ep."):
            if k != "ep.event":
                out[k[3:]] = v
        elif k.startswith("epn."):
            out[k[4:]] = _num(v)
        elif k in TOP_LEVEL_ALIASES:
            out[TOP_LEVEL_ALIASES[k]] = v
        elif (m := _PR_KEY.match(k)):
            items.append((int(m.group(1)), parse_item(v)))
        elif k in PROTOCOL_KEYS or k.startswith("_") or k.startswith("up.") or k.startswith("upn."):
            continue
        else:
            out[k] = v  # unknown top level keys are kept as evidence
    for pos, (_, item) in enumerate(sorted(items)):
        for field, val in item.items():
            out[f"items[{pos}].{field}"] = val
    return out


def parse_collect(url: str, body: str | None, timestamp_ms: float, method: str = "GET",
                  resource_type: str = "") -> list[dict[str, Any]]:
    """Expand one collect request into one observation per GA4 event."""
    shared = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    lines = [ln for ln in (body or "").splitlines() if ln.strip()] if body else []
    request_type = "beacon" if resource_type == "ping" else ("fetch" if resource_type in ("fetch", "xhr") else (resource_type or method.lower()))
    events = []
    batches = [dict(parse_qsl(ln, keep_blank_values=True)) for ln in lines] or [{}]
    for idx, own in enumerate(batches):
        params = {**shared, **own}
        if not params.get("en") and not params.get("tid"):
            continue
        events.append({
            "measurement_id": params.get("tid") or params.get("measurement_id"),
            "event_name": params.get("en") or params.get("event_name"),
            "request_url": url,
            "request_method": method,
            "request_type": request_type,
            "params": params,
            "timestamp_ms": timestamp_ms,
            "batch_index": idx,
            "batch_size": len(batches),
        })
    return events


def parse_ga(url: str, ts: float) -> dict[str, Any]:
    """v0.5 compatible single-observation parser."""
    obs = parse_collect(url, None, ts)
    return obs[0] if obs else {"measurement_id": None, "event_name": None, "request_url": url, "params": {}, "timestamp_ms": ts}


def tag_script_ids(url: str) -> tuple[str, str | None, str | None]:
    """For gtm.js / gtag/js requests return (kind, id, dataLayer name)."""
    q = dict(parse_qsl(urlsplit(url).query))
    kind = "gtm.js" if "/gtm.js" in url else "gtag.js"
    return kind, q.get("id"), q.get("l")
