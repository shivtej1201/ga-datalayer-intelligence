"""Pure page analysis: raw browser capture -> persistable evidence.

No database or browser access happens here, which makes the whole diagnostic
pipeline unit-testable and lets it run off the event loop. Order:

    DL events -> gtag calls -> GA hits -> interactions/probes -> triggers
    -> GTM / GA4 config detection -> correlation -> parameter comparison
    -> ecommerce validation -> issues (deduplicated) -> health -> timeline
    -> redaction (last, so comparisons use real values but nothing sensitive is stored)
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from typing import Any

from .correlation import correlate
from .ecommerce import ECOMMERCE_EVENTS, REVENUE_EVENTS, is_ecommerce, validate_ecommerce
from .ga_capture import comparable_ga_params, parse_collect, tag_script_ids
from .health import compute_health
from .normalizer import (comparable_dl_params, event_key, flatten, is_lifecycle_event, likely_event_name,
                         payload_hash, value_type)
from .redaction import redact, redact_url, redact_value
from .triggers import GA_AUTO_EVENTS, InteractionIndex, classify_dl, classify_ga_only

SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}


def _issue(code: str, severity: str, title: str, description: str, evidence: dict,
           event_name: str | None = None, parameter: str | None = None) -> dict:
    return {"issue_code": code, "severity": severity, "title": title, "description": description,
            "evidence": evidence or {"note": "page-level finding"}, "event_name": event_name, "parameter": parameter}


def fingerprint(issue: dict) -> str:
    key = "|".join(str(issue.get(k) or "") for k in ("issue_code", "event_name", "parameter"))
    return hashlib.blake2b(key.encode(), digest_size=10).hexdigest()


def dedupe_issues(issues: list[dict]) -> list[dict]:
    """Dedupe by (page, event, issue_code, parameter); keep the most severe and count occurrences."""
    by: dict[str, dict] = {}
    for i in issues:
        fp = fingerprint(i)
        cur = by.get(fp)
        if cur is None:
            by[fp] = {**i, "fingerprint": fp, "occurrences": 1}
        else:
            cur["occurrences"] += 1
            if SEVERITY_ORDER[i["severity"]] < SEVERITY_ORDER[cur["severity"]]:
                cur["severity"] = i["severity"]
            ev = cur["evidence"]
            if isinstance(ev, dict):
                ev.setdefault("additional_occurrences", [])
                if len(ev["additional_occurrences"]) < 10:
                    ev["additional_occurrences"].append(i["evidence"])
    return sorted(by.values(), key=lambda x: (SEVERITY_ORDER[x["severity"]], x["issue_code"], x.get("event_name") or ""))


def _parse_gtag(calls: list[dict]) -> list[dict]:
    out = []
    for c in calls:
        args = c.get("args") or []
        if not args or not isinstance(args[0], str):
            continue
        kind = args[0]
        if kind not in ("config", "event", "js", "set", "consent", "get"):
            continue
        a1 = args[1] if len(args) > 1 else None
        a2 = args[2] if len(args) > 2 else None
        out.append({
            "call_type": kind,
            "measurement_id": a1 if kind == "config" and isinstance(a1, str) else
                              (a2.get("send_to") if kind == "event" and isinstance(a2, dict) and isinstance(a2.get("send_to"), str) else None),
            "event_name": a1 if kind == "event" and isinstance(a1, str) else None,
            "payload": a2 if isinstance(a2, dict) else (a1 if isinstance(a1, dict) else {}),
            "timestamp_ms": c.get("timestamp_ms"), "seq": c.get("seq"), "source": c.get("source"),
            "dispatch_event": c.get("dispatch_event"),
        })
    return out


def detect_gtm(snapshot: dict, tag_requests: list[dict], dl_events: list[dict]) -> tuple[str, list[dict], set[str]]:
    sig = snapshot.get("signals") or {}
    ids: set[str] = set()
    evidence: list[dict] = []
    for r in tag_requests:
        kind, tid, dl_name = tag_script_ids(r["url"])
        if kind == "gtm.js" and tid:
            ids.add(tid)
            evidence.append({"signal": "gtm.js request", "id": tid, "status": r.get("status"), "data_layer_name": dl_name or "dataLayer"})
    for tid in (sig.get("src_ids") or {}).get("gtm", []):
        ids.add(tid); evidence.append({"signal": "gtm.js script tag", "id": tid})
    for tid in (sig.get("inline_ids") or {}).get("gtm", []):
        ids.add(tid); evidence.append({"signal": "inline bootstrap / noscript", "id": tid})
    runtime = [k for k in sig.get("gtm_runtime_keys", []) if k.startswith("GTM-")]
    for tid in runtime:
        ids.add(tid); evidence.append({"signal": "window.google_tag_manager runtime", "id": tid})
    gtm_js_event = any(e["event_name"] == "gtm.js" for e in dl_events)
    if gtm_js_event:
        evidence.append({"signal": "dataLayer 'gtm.js' event (gtm.start)"})
    if sig.get("inline_gtm_bootstrap"):
        evidence.append({"signal": "inline gtm.start bootstrap snippet"})
    loaded = any(r.get("status") and int(r["status"]) < 400 for r in tag_requests if "/gtm.js" in r["url"])
    custom_dl = [e for e in evidence if e.get("data_layer_name") not in (None, "dataLayer")]
    if ids and (runtime or (loaded and gtm_js_event)) and not custom_dl:
        status = "DETECTED"
    elif ids or gtm_js_event or sig.get("inline_gtm_bootstrap") or sig.get("has_gtm_object"):
        status = "INCONCLUSIVE"
        if custom_dl:
            evidence.append({"signal": "container uses a custom dataLayer name; association with window.dataLayer not observable"})
    else:
        status = "NOT_DETECTED"
    return status, evidence, ids


def analyze_page(raw: dict, cfg) -> dict:
    snap = raw.get("snapshot") or {}
    redact_on = cfg.redact_sensitive_values
    window_ms, early_ms, dup_ms = cfg.correlation_window_ms, cfg.correlation_early_tolerance_ms, cfg.duplicate_window_ms

    # ---- 1. Data Layer events -------------------------------------------------
    dl_events: list[dict] = []
    state_pushes: list[dict] = []
    for p in snap.get("pushes", []):
        payload = p.get("payload")
        name = likely_event_name(payload)
        base = {"seq": p.get("seq"), "timestamp_ms": p.get("timestamp_ms"), "push_source": p.get("source"),
                "dispatch_event": p.get("dispatch_event"), "ready_state": p.get("ready_state"),
                "script": p.get("script"), "probe_id": p.get("probe_id"), "detached": bool(p.get("detached")),
                "truncated": bool(p.get("truncated"))}
        if not name:
            state_pushes.append({**base, "payload": payload})
            continue
        leaves, flat_trunc = flatten(payload, cfg.max_flatten_leaves)
        dl_events.append({**base, "idx": len(dl_events), "event_name": name, "normalized_event_name": event_key(name),
                          "payload": payload, "leaves": leaves, "comparable": comparable_dl_params(leaves),
                          "flatten_truncated": flat_trunc, "is_lifecycle": is_lifecycle_event(name),
                          "payload_hash": payload_hash({k: v for k, v in (payload or {}).items() if not str(k).startswith("gtm.")})})

    # ---- 2. gtag() calls --------------------------------------------------------
    gtag_calls = _parse_gtag(snap.get("gtag", []))
    gtag_events = [g for g in gtag_calls if g["call_type"] == "event"]
    config_calls = [g for g in gtag_calls if g["call_type"] == "config"]

    # ---- 3. GA4 hits (batched POST bodies expanded, exact duplicates folded) -----
    ga_obs: list[dict] = []
    seen_req: dict[str, dict] = {}
    for r in raw.get("ga_requests", []):
        key = hashlib.blake2b((r["url"] + "\n" + (r.get("body") or "")).encode(), digest_size=10).hexdigest()
        # Fold only true retransmissions: GA4 numbers every hit on a page with ``_s``, so an identical
        # URL+body *with the same _s* is the same hit seen twice. Without ``_s`` identical requests may be
        # genuine double-fires, which must stay visible (GA_DUPLICATE_EVENT).
        has_seq = "&_s=" in r["url"] or "?_s=" in r["url"]
        if has_seq and key in seen_req and abs(seen_req[key]["timestamp_ms"] - r["timestamp_ms"]) < 5000:
            for o in ga_obs:
                if o["request_key"] == key:
                    o["duplicate_count"] += 1
            continue
        seen_req[key] = r
        for o in parse_collect(r["url"], r.get("body"), r["timestamp_ms"], r.get("method", "GET"), r.get("resource_type", "")):
            o.update(idx=len(ga_obs), request_key=key, duplicate_count=0, response_status=r.get("status"),
                     normalized_event_name=event_key(o.get("event_name")), comparable=comparable_ga_params(o["params"]))
            ga_obs.append(o)

    # ---- 4. interactions + probes ---------------------------------------------
    interactions = [dict(i) for i in snap.get("interactions", [])]
    probes = raw.get("probes", [])
    iidx = InteractionIndex(interactions)
    load_ts = (snap.get("timing") or {}).get("load")

    # ---- 5. trigger classification ---------------------------------------------
    for e in dl_events:
        e["trigger_type"], e["trigger_evidence"] = classify_dl(e, iidx, load_ts)

    # ---- 6. GTM / GA4 configuration -------------------------------------------
    gtm_status, gtm_evidence, gtm_ids = detect_gtm(snap, raw.get("tag_requests", []), dl_events)
    sig = snap.get("signals") or {}
    mids_source = set((sig.get("src_ids") or {}).get("mids", [])) | set((sig.get("inline_ids") or {}).get("mids", []))
    mids_source |= {tid for r in raw.get("tag_requests", []) for k, tid, _ in [tag_script_ids(r["url"])] if k == "gtag.js" and tid and tid.startswith("G-")}
    mids_config = {g["measurement_id"] for g in config_calls if g.get("measurement_id", "") and g["measurement_id"].startswith("G-")}
    mids_network = {o["measurement_id"] for o in ga_obs if o.get("measurement_id")}
    mids_runtime = {k for k in sig.get("gtm_runtime_keys", []) if k.startswith("G-")}
    all_mids = mids_source | mids_config | mids_network | mids_runtime

    # ---- 7/8. correlation + parameter comparison -------------------------------
    correlatable = [e for e in dl_events if not e["is_lifecycle"]]
    mappings = correlate(correlatable, ga_obs, window_ms, early_ms)
    ga_by_idx = {o["idx"]: o for o in ga_obs}
    dl_by_idx = {e["idx"]: e for e in dl_events}
    for m in mappings:
        if m["direction"] == "DL_TO_GA" and m["ga_idx"] is not None:
            ga_by_idx[m["ga_idx"]]["trigger_type"] = dl_by_idx[m["dl_idx"]]["trigger_type"]
            ga_by_idx[m["ga_idx"]]["trigger_evidence"] = {**dl_by_idx[m["dl_idx"]]["trigger_evidence"],
                                                         "related_ga_request": m["ga_idx"]}
    for o in ga_obs:
        if "trigger_type" not in o:
            o["trigger_type"], o["trigger_evidence"] = classify_ga_only(o, gtag_events, iidx)
    for m in mappings:
        if m["direction"] == "GA_ONLY":
            m["trigger_type"] = ga_by_idx[m["ga_idx"]]["trigger_type"]

    # ---- 9. ecommerce -------------------------------------------------------------
    issues: list[dict] = []
    ecommerce_rows: list[dict] = []
    ecommerce_events = 0
    for e in dl_events:
        if e["is_lifecycle"] or not is_ecommerce(e["event_name"], e["payload"]):
            continue
        ecommerce_events += 1
        findings = validate_ecommerce(e["event_name"], e["payload"])
        ecommerce_rows.append({"dl_idx": e["idx"], "event_name": e["event_name"], "findings": findings,
                               "status": "INVALID" if any(f["severity"] in ("CRITICAL", "HIGH") for f in findings) else ("WARN" if findings else "VALID")})
        for f in findings:
            issues.append(_issue(f["code"], f["severity"], "Ecommerce validation", f["message"],
                                 {"dl_seq": e["seq"], "event": e["event_name"], **f["evidence"],
                                  "payload": e["payload"]}, e["event_name"], f.get("parameter")))

    # ---- 10. correlation issues ---------------------------------------------------
    for m in mappings:
        ev = {"mapping": {k: m[k] for k in ("dl_event_name", "ga_event_name", "status", "confidence", "reason",
                                             "time_delta_ms", "measurement_id", "trigger_type")}}
        if m["direction"] == "GA_ONLY":
            continue
        name = m["dl_event_name"]
        if m["status"] == "UNMATCHED":
            sev = "CRITICAL" if name in REVENUE_EVENTS else "HIGH"
            issues.append(_issue("DL_WITHOUT_GA", sev, "Data Layer event not observed in GA",
                                 f"{name} was captured but no matching GA collect request was observed.",
                                 {**ev, "dl_seq": dl_by_idx[m["dl_idx"]]["seq"]}, name))
        elif m["status"] == "UNCERTAIN":
            issues.append(_issue("EVENT_MATCH_UNCERTAIN", "LOW", "Uncertain Data Layer / GA correlation", m["reason"], ev, name))
        elif m["status"] == "PARAMETER_MISMATCH":
            issues.append(_issue("GA_PARAMETER_MISMATCH", "MEDIUM", "GA/Data Layer parameter mismatch",
                                 f"{name} matched by name but parameter coverage or values differ.",
                                 {**ev, "parameter_diff": m["parameter_diff"]}, name))
        for r in m["parameters"]:
            if r["status"] == "VALUE_MISMATCH":
                issues.append(_issue("GA_PARAMETER_VALUE_MISMATCH", "MEDIUM", "Parameter value differs",
                                     f"{name}.{r['name']}: Data Layer '{r['data_layer']}' vs GA '{r['ga']}'.",
                                     {"dl_path": r["dl_path"], "ga_path": r["ga_path"], "data_layer": r["data_layer"], "ga": r["ga"]},
                                     name, r["name"]))
            elif r["status"] == "TYPE_MISMATCH":
                issues.append(_issue("GA_PARAMETER_TYPE_MISMATCH", "LOW", "Parameter sent with a different type",
                                     f"{name}.{r['name']} is {r['dl_type']} in the Data Layer but {r['ga_type']} in GA4.",
                                     {"dl_path": r["dl_path"], "ga_path": r["ga_path"], "dl_type": r["dl_type"], "ga_type": r["ga_type"]},
                                     name, r["name"]))
    named = [e for e in correlatable]
    ga_only = [m for m in mappings if m["direction"] == "GA_ONLY"]
    if not named and ga_obs:
        ga_names_seen = sorted({o.get("event_name") or "" for o in ga_obs})
        only_auto = all(n in GA_AUTO_EVENTS for n in ga_names_seen)
        issues.append(_issue("GA_WITHOUT_DL", "INFO" if only_auto else "MEDIUM", "GA observed without Data Layer",
                             "A GA4 event was observed without a corresponding Data Layer event" +
                             (" (only automatic events such as page_view)." if only_auto else "."),
                             {"ga_events": ga_names_seen[:50]}))
    elif named:
        for m in ga_only:
            n = m["ga_event_name"] or ""
            auto = n in GA_AUTO_EVENTS
            issues.append(_issue("GA_EVENT_WITHOUT_DATA_LAYER", "INFO" if auto else "LOW", "GA4 event without Data Layer push",
                                 f"GA4 '{n}' was sent without a matching Data Layer event" + (" (automatic/enhanced measurement event)." if auto else "."),
                                 {"ga_idx": m["ga_idx"], "trigger_type": m["trigger_type"], "measurement_id": m["measurement_id"]}, n))
    if not ga_obs and named:
        issues.append(_issue("NO_GA_OBSERVATION", "HIGH", "No GA4 network event observed",
                             "Data Layer events were captured but no GA4 collect request was observed during the audit window.",
                             {"dl_events": sorted({e["event_name"] for e in named})[:50]}))

    # ---- 11. implementation signal issues -------------------------------------------
    if not all_mids:
        issues.append(_issue("MEASUREMENT_ID_MISSING", "MEDIUM", "GA4 Measurement ID not detected",
                             "No G-* Measurement ID was detected in page source, gtag config, GTM runtime or GA network hits.",
                             {"sources_checked": ["script src", "inline scripts", "gtag config", "gtm runtime", "collect tid"],
                              "expected": raw.get("expected_measurement_id") or None}))
    expected = (raw.get("expected_measurement_id") or "").upper()
    if expected and all_mids:
        if expected not in all_mids:
            issues.append(_issue("MEASUREMENT_ID_MISMATCH", "HIGH", "Page is not tagged with the expected Measurement ID",
                                 f"Expected {expected} (GA settings) but the page uses {', '.join(sorted(all_mids))}.",
                                 {"expected": expected, "observed": sorted(all_mids), "on_network": sorted(mids_network)}))
        elif mids_network - {expected}:
            others = sorted(mids_network - {expected})
            issues.append(_issue("UNEXPECTED_MEASUREMENT_ID", "LOW", "GA4 hits also sent to another property",
                                 f"Besides {expected}, GA4 hits were sent to {', '.join(others)} (staging tag or duplicate setup?).",
                                 {"expected": expected, "other_measurement_ids": others}))
    if gtm_status == "NOT_DETECTED":
        issues.append(_issue("GTM_ID_MISSING", "LOW", "GTM container not detected",
                             "No GTM-* container was detected in page source, network or runtime.", {"gtm_status": gtm_status}))
    elif gtm_status == "INCONCLUSIVE":
        issues.append(_issue("GTM_DETECTION_INCONCLUSIVE", "INFO", "GTM detection inconclusive",
                             "Some GTM signals were found but container load/runtime could not be confirmed.",
                             {"gtm_status": gtm_status, "signals": gtm_evidence[:20]}))
    if not config_calls and ga_obs:
        via_gtm = gtm_status == "DETECTED"
        issues.append(_issue("CONFIG_NOT_OBSERVED", "INFO" if via_gtm else "LOW", "GA4 config call not observed",
                             "GA4 traffic exists but no gtag('config') call was observable" +
                             (" (expected when GA4 is configured inside GTM)." if via_gtm else " in the page runtime."),
                             {"measurement_ids_on_network": sorted(mids_network), "gtm_status": gtm_status}))
    ga_names = {o["normalized_event_name"] for o in ga_obs}
    for g in gtag_events:
        if event_key(g["event_name"]) not in ga_names:
            issues.append(_issue("GA_EVENT_NOT_OBSERVED", "MEDIUM", "gtag event not sent to GA4",
                                 f"gtag('event', '{g['event_name']}') was called but no GA4 hit for it was observed.",
                                 {"gtag_seq": g["seq"], "timestamp_ms": g["timestamp_ms"], "send_to": g.get("measurement_id")},
                                 g["event_name"]))

    # ---- 12. capture quality / duplicates -----------------------------------------
    last_seen: dict[tuple, float] = {}
    for e in sorted(dl_events, key=lambda x: x.get("timestamp_ms") or 0):
        if e["is_lifecycle"]:
            continue
        k = (e["normalized_event_name"], e["payload_hash"])
        ts = e.get("timestamp_ms") or 0
        if k in last_seen and ts - last_seen[k] <= dup_ms:
            issues.append(_issue("DL_DUPLICATE_EVENT", "LOW", "Duplicate Data Layer push",
                                 f"'{e['event_name']}' was pushed again with an identical payload within {dup_ms} ms.",
                                 {"dl_seq": e["seq"], "delta_ms": round(ts - last_seen[k], 1)}, e["event_name"]))
        last_seen[k] = ts
    last_ga: dict[tuple, float] = {}
    for o in sorted(ga_obs, key=lambda x: x["timestamp_ms"]):
        k = (o["normalized_event_name"], o.get("measurement_id"), payload_hash(o["comparable"]))
        if k in last_ga and o["timestamp_ms"] - last_ga[k] <= dup_ms and o["event_name"] not in ("user_engagement",):
            issues.append(_issue("GA_DUPLICATE_EVENT", "LOW", "Duplicate GA4 hit",
                                 f"GA4 '{o['event_name']}' was sent twice with identical parameters within {dup_ms} ms.",
                                 {"ga_idx": o["idx"], "measurement_id": o.get("measurement_id")}, o["event_name"]))
        last_ga[k] = o["timestamp_ms"]
    truncated = [e for e in dl_events if e["truncated"] or e["flatten_truncated"]]
    if truncated:
        issues.append(_issue("DL_PAYLOAD_TRUNCATED", "INFO", "Data Layer payload truncated",
                             f"{len(truncated)} payload(s) exceeded capture limits and were truncated.",
                             {"events": [e["event_name"] for e in truncated][:20], "max_payload_bytes": cfg.max_payload_bytes}))
    overflow = snap.get("overflow") or {}
    if any(overflow.get(k) for k in ("pushes", "gtag", "interactions")) or raw.get("ga_overflow"):
        issues.append(_issue("CAPTURE_LIMIT_REACHED", "INFO", "Capture limit reached",
                             "The page produced more events than the configured capture limits.",
                             {**overflow, "ga_requests_dropped": raw.get("ga_overflow", 0)}))
    if snap.get("replacements"):
        issues.append(_issue("DATA_LAYER_REPLACED", "MEDIUM", "window.dataLayer was replaced",
                             "The dataLayer array was re-assigned after it already held items; tags bound to the old array "
                             "(e.g. GTM) will not see later pushes.", {"replacements": snap["replacements"][:10]}))
    if any(e["detached"] for e in dl_events):
        issues.append(_issue("DATA_LAYER_DETACHED_PUSH", "MEDIUM", "Push to a detached dataLayer array",
                             "Events were pushed to a dataLayer array that is no longer window.dataLayer.",
                             {"events": [e["event_name"] for e in dl_events if e["detached"]][:20]}))

    issues = dedupe_issues(issues)

    # ---- 13. health --------------------------------------------------------------------
    dl_maps = [m for m in mappings if m["direction"] == "DL_TO_GA"]
    st = Counter(m["status"] for m in dl_maps)
    param_rows = sum(len(m["parameters"]) for m in dl_maps)
    param_ok = sum(1 for m in dl_maps for r in m["parameters"] if r["status"] in ("COMMON", "TYPE_MISMATCH"))
    sev = Counter(i["severity"] for i in issues)
    ecommerce_findings = sum(len(r["findings"]) for r in ecommerce_rows)
    score, breakdown = compute_health(
        dl_count=len(named), ga_count=len(ga_obs), correlatable=len({m["dl_idx"] for m in dl_maps}),
        matched=st["MATCHED"], mismatched=st["PARAMETER_MISMATCH"], uncertain=st["UNCERTAIN"],
        param_rows=param_rows, param_ok=param_ok, ecommerce_events=ecommerce_events,
        ecommerce_findings=ecommerce_findings, has_measurement_id=bool(all_mids), gtm_status=gtm_status,
        config_observed=bool(config_calls), severities=sev)

    # ---- 14. timeline -------------------------------------------------------------------
    timeline: list[dict] = []
    timing = snap.get("timing") or {}

    def tl(ts, etype, name, source, payload=None, ref=None, related=None, seq=None):
        if ts is None:
            return
        timeline.append({"timestamp_ms": ts, "event_type": etype, "event_name": name, "source": source,
                         "payload": payload, "ref_kind": ref[0] if ref else None, "ref_idx": ref[1] if ref else None,
                         "related": related or [], "seq": seq})
    tl(timing.get("time_origin"), "NAVIGATION_START", "navigation", "browser", {"url": raw.get("url")})
    tl(timing.get("dom_content_loaded"), "DOM_CONTENT_LOADED", "DOMContentLoaded", "browser")
    tl(timing.get("load"), "PAGE_LOADED", "load", "browser")
    for r in raw.get("tag_requests", []):
        kind, tid, _ = tag_script_ids(r["url"])
        tl(r["timestamp_ms"], "GTM_DETECTED" if kind == "gtm.js" else "GTAG_LOADED", tid or kind, kind,
           {"url": r["url"], "status": r.get("status")})
    m_by_dl = defaultdict(list)
    m_by_ga = {}
    for mi, m in enumerate(mappings):
        if m["dl_idx"] is not None:
            m_by_dl[m["dl_idx"]].append(mi)
        if m["ga_idx"] is not None:
            m_by_ga[m["ga_idx"]] = mi
    for e in dl_events:
        rel = [{"kind": "mapping", "idx": mi} for mi in m_by_dl.get(e["idx"], [])]
        ri = e["trigger_evidence"].get("related_interaction")
        if ri:
            rel.append({"kind": "interaction_seq", "seq": ri.get("seq")})
        tl(e["timestamp_ms"], "DATA_LAYER", e["event_name"], e["trigger_type"],
           {"payload": e["payload"], "trigger": e["trigger_type"]}, ("dl", e["idx"]), rel, e["seq"])
    for sp in state_pushes:
        tl(sp["timestamp_ms"], "DATA_LAYER_STATE", None, sp["push_source"], {"payload": sp["payload"]}, None, None, sp["seq"])
    for i, it in enumerate(interactions):
        tl(it.get("timestamp_ms"), "INTERACTION", it.get("type"), "probe" if it.get("probe_id") else "page",
           {"label": it.get("text"), "tag": it.get("tag")}, ("interaction", i), None, it.get("seq"))
    for g in gtag_calls:
        tl(g["timestamp_ms"], "GTAG", g["call_type"] if g["call_type"] != "event" else g["event_name"], "gtag",
           {"call_type": g["call_type"], "measurement_id": g["measurement_id"], "payload": g["payload"]}, None, None, g["seq"])
    for o in ga_obs:
        mi = m_by_ga.get(o["idx"])
        tl(o["timestamp_ms"], "GA4_REQUEST", o.get("event_name"), "ga4_collect",
           {"measurement_id": o.get("measurement_id"), "params": o["params"], "trigger": o.get("trigger_type")},
           ("ga", o["idx"]), [{"kind": "mapping", "idx": mi}] if mi is not None else [])
        if mi is not None and mappings[mi]["direction"] == "DL_TO_GA":
            m = mappings[mi]
            tl(o["timestamp_ms"] + 0.001, "CORRELATION", m["dl_event_name"], m["status"],
               {"status": m["status"], "confidence": m["confidence"], "time_delta_ms": m["time_delta_ms"]},
               ("mapping", mi), [{"kind": "dl", "idx": m["dl_idx"]}, {"kind": "ga", "idx": m["ga_idx"]}])
    timeline.sort(key=lambda x: (x["timestamp_ms"], x["seq"] or 0))

    # ---- 15. redaction (persistence boundary) -------------------------------------------
    R = (lambda v: redact(v)) if redact_on else (lambda v: v)
    RV = (lambda k, v: redact_value(k, v)) if redact_on else (lambda k, v: v)
    RU = redact_url if redact_on else (lambda u: u)
    for e in dl_events:
        e["payload"] = R(e["payload"])
        e["param_rows"] = [(k, RV(k, v), value_type(v)) for k, v in e["leaves"].items()]
        del e["leaves"], e["comparable"]
    for o in ga_obs:
        o["param_rows"] = [(k, RV(k, v), value_type(v)) for k, v in o["comparable"].items()]
        o["params"] = {k: RV(k.split(".", 1)[-1], v) if k != "dl" else RU(v) for k, v in o["params"].items()} if redact_on else o["params"]
        o["request_url"] = RU(o["request_url"])
        del o["comparable"]
    for m in mappings:
        for r in m["parameters"]:
            r["data_layer"], r["ga"] = RV(r["name"], r["data_layer"]), RV(r["name"], r["ga"])
        m["parameter_diff"] = R(m["parameter_diff"])
    for i in issues:
        i["evidence"] = R(i["evidence"])
    for t in timeline:
        t["payload"] = R(t["payload"])
    for g in gtag_calls:
        g["payload"] = R(g["payload"])

    signals = []
    for v in sorted(mids_source):
        signals.append(("measurement_id", v, "HTML/script source"))
    for v in sorted(mids_config):
        signals.append(("gtag_measurement_id", v, "Observed gtag('config') call"))
    for v in sorted(mids_network):
        signals.append(("ga_network_measurement_id", v, "GA4 collect request tid"))
    for v in sorted(mids_runtime):
        signals.append(("gtm_runtime_measurement_id", v, "window.google_tag_manager"))
    for v in sorted(gtm_ids):
        signals.append(("gtm_id", v, "; ".join(sorted({e["signal"] for e in gtm_evidence if e.get("id") == v}))))
    signals.append(("gtm_status", gtm_status, "; ".join(e["signal"] for e in gtm_evidence)[:500] or "no GTM signals"))
    if config_calls:
        signals.append(("ga4_config", "observed", f"{len(config_calls)} gtag('config') call(s)"))

    return {
        "url": raw.get("url"), "final_url": RU(raw.get("final_url") or snap.get("url") or ""),
        "status_code": raw.get("status_code"), "title": (snap.get("title") or raw.get("title") or "")[:500],
        "dl_events": dl_events, "state_pushes": len(state_pushes), "ga_observations": ga_obs,
        "gtag_calls": gtag_calls, "interactions": interactions, "probes": probes, "mappings": mappings,
        "issues": issues, "ecommerce": ecommerce_rows, "timeline": timeline, "signals": signals,
        "gtm_status": gtm_status, "gtm_evidence": gtm_evidence, "measurement_ids": sorted(all_mids),
        "config_observed": bool(config_calls), "health_score": score, "health_breakdown": breakdown,
        "counts": {"dl": len(named), "dl_total": len(dl_events), "ga": len(ga_obs), "issues": len(issues),
                   "matched": st["MATCHED"], "mismatch": st["PARAMETER_MISMATCH"], "unmatched": st["UNMATCHED"],
                   "uncertain": st["UNCERTAIN"], "ga_only": len(ga_only), "ecommerce_events": ecommerce_events,
                   "critical": sev["CRITICAL"], "high": sev["HIGH"]},
    }
