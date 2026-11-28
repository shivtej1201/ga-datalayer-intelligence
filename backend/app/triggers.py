"""Trigger classification (US-15).

Evidence, strongest first:
1. the DOM event being dispatched when ``dataLayer.push`` ran (``window.event``)
2. a recorded click/submit shortly before the push
3. ``document.readyState`` at push time / navigation timing
4. GTM lifecycle event names
GA-only hits are classified from related gtag() calls.
"""
from __future__ import annotations

import bisect

PAGE_LOAD, DATA_LAYER_PUSH, CLICK, SUBMIT, CUSTOM, PROGRAMMATIC, UNKNOWN = (
    "PAGE_LOAD", "DATA_LAYER_PUSH", "CLICK", "SUBMIT", "CUSTOM_INTERACTION", "PROGRAMMATIC", "UNKNOWN")
TRIGGERS = (PAGE_LOAD, DATA_LAYER_PUSH, CLICK, SUBMIT, CUSTOM, PROGRAMMATIC, UNKNOWN)
LOAD_EVENTS = {"DOMContentLoaded", "load", "readystatechange", "pageshow"}
USER_EVENTS = {"keydown", "keyup", "keypress", "change", "input", "pointerdown", "pointerup", "mousedown", "mouseup",
               "touchstart", "touchend", "focus", "blur", "scroll", "wheel", "dblclick", "contextmenu", "mouseover",
               "mouseenter", "toggle"}
GA_AUTO_EVENTS = {"page_view", "user_engagement", "session_start", "first_visit", "scroll", "form_start",
                  "form_submit", "file_download", "video_start", "video_progress", "video_complete",
                  "view_search_results", "click"}
INTERACTION_WINDOW_MS = 1000


class InteractionIndex:
    def __init__(self, interactions: list[dict]):
        self.items = sorted((i for i in interactions if i.get("timestamp_ms") is not None), key=lambda i: i["timestamp_ms"])
        self.ts = [i["timestamp_ms"] for i in self.items]

    def before(self, ts: float, window: float = INTERACTION_WINDOW_MS) -> dict | None:
        pos = bisect.bisect_right(self.ts, ts) - 1
        if pos >= 0 and ts - self.ts[pos] <= window:
            return self.items[pos]
        return None


def classify_dl(ev: dict, idx: InteractionIndex, load_ts: float | None) -> tuple[str, dict]:
    ts = ev.get("timestamp_ms")
    evidence = {"timestamp_ms": ts, "push_source": ev.get("push_source"), "related_dl_seq": ev.get("seq"),
                "dispatch_event": ev.get("dispatch_event"), "ready_state": ev.get("ready_state"),
                "script": ev.get("script")}
    name = ev.get("event_name") or ""
    d = ev.get("dispatch_event")
    rel = idx.before(ts) if ts is not None else None
    if rel:
        evidence["related_interaction"] = {"seq": rel.get("seq"), "type": rel.get("type"), "label": rel.get("text"),
                                           "probe_id": rel.get("probe_id"), "delta_ms": round(ts - rel["timestamp_ms"], 1)}
    if d == "click":
        return CLICK, {**evidence, "trigger_source": "DOM click event dispatching during push"}
    if d == "submit":
        return SUBMIT, {**evidence, "trigger_source": "DOM submit event dispatching during push"}
    if d in USER_EVENTS:
        return CUSTOM, {**evidence, "trigger_source": f"DOM '{d}' event dispatching during push"}
    if d in LOAD_EVENTS:
        return PAGE_LOAD, {**evidence, "trigger_source": f"'{d}' handler"}
    if name.startswith("gtm.") and name in ("gtm.js", "gtm.dom", "gtm.load", "gtm.init", "gtm.init_consent"):
        return PAGE_LOAD, {**evidence, "trigger_source": "GTM lifecycle event"}
    if ev.get("push_source") == "assignment":
        return PAGE_LOAD, {**evidence, "trigger_source": "present when window.dataLayer was assigned"}
    if rel and rel.get("type") in ("click", "submit"):
        return (CLICK if rel["type"] == "click" else SUBMIT), {**evidence, "trigger_source": f"{rel['type']} {evidence['related_interaction']['delta_ms']} ms before push"}
    if ev.get("ready_state") in ("loading", "interactive") or (load_ts and ts and ts <= load_ts + 50):
        return PAGE_LOAD, {**evidence, "trigger_source": f"pushed while document was '{ev.get('ready_state')}'"}
    if ev.get("ready_state") == "complete":
        return DATA_LAYER_PUSH, {**evidence, "trigger_source": "asynchronous push after page load"}
    return UNKNOWN, {**evidence, "trigger_source": "insufficient evidence"}


def classify_ga_only(ga: dict, gtag_events: list[dict], idx: InteractionIndex) -> tuple[str, dict]:
    name = ga.get("event_name") or ""
    ts = ga.get("timestamp_ms")
    ev = {"timestamp_ms": ts, "related_ga_request": ga.get("idx")}
    for g in gtag_events:
        if g.get("event_name") == name and g.get("timestamp_ms") is not None and ts is not None and 0 <= ts - g["timestamp_ms"] <= 10000:
            ev["related_gtag_seq"] = g.get("seq")
            if g.get("dispatch_event") == "click":
                return CLICK, {**ev, "trigger_source": "gtag('event') during click"}
            return PROGRAMMATIC, {**ev, "trigger_source": "direct gtag('event') call"}
    if name in ("page_view", "session_start", "first_visit"):
        return PAGE_LOAD, {**ev, "trigger_source": "GA4 config / enhanced measurement"}
    rel = idx.before(ts, 1500) if ts is not None else None
    if rel:
        ev["related_interaction"] = {"seq": rel.get("seq"), "type": rel.get("type"), "label": rel.get("text")}
        return (CLICK if rel.get("type") == "click" else SUBMIT if rel.get("type") == "submit" else CUSTOM), {**ev, "trigger_source": "interaction shortly before GA hit"}
    if name in GA_AUTO_EVENTS:
        return PROGRAMMATIC, {**ev, "trigger_source": "GA4 automatic / enhanced measurement event"}
    return UNKNOWN, {**ev, "trigger_source": "no related push, gtag call or interaction observed"}
