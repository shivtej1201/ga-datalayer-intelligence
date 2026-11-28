"""Event correlation + parameter comparison (US-14 / US-16).

Complexity: GA observations are bucketed by normalized event name, so each DL
event is only scored against GA hits with the same name - O(n + m + sum(k_i^2))
instead of O(n x m). Buckets are tiny in practice (duplicates of one event).

Per-parameter statuses: COMMON (value + type agree), MISSING_IN_GA,
MISSING_IN_DATA_LAYER, VALUE_MISMATCH, TYPE_MISMATCH (same value, different
wire type - e.g. ``value`` sent as ``ep.value`` string instead of ``epn.value``).

Event statuses: MATCHED, PARAMETER_MISMATCH, UNMATCHED, UNCERTAIN.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from .ga_capture import comparable_ga_params as _ga_comparable
from .normalizer import comparable_dl_params, event_key, flatten, value_type

# v0.5 kept this here; re-exported for compatibility.
IGNORED_GA_KEYS = {"v", "tid", "gtm", "_p", "_dbg", "_eu", "_s", "sid", "sct", "seg", "dl", "dt", "dr", "sr", "ul",
                   "cid", "_fv", "_ss", "_ee", "_et"}


def comparable_ga_params(params: dict) -> dict:
    return _ga_comparable(params)


def _leaf(k: str) -> str:
    return k.rsplit(".", 1)[-1].split("[", 1)[0]


def _loose_equal(a: Any, b: Any) -> bool:
    if a == b:
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return str(a).lower() == str(b).lower()
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


def _wire_type(v: Any) -> str:
    t = value_type(v)
    return "number" if t == "number" else ("string" if t in ("string", "boolean") else t)


def compare_parameters(dl_params: dict[str, Any], ga_params: dict[str, Any]) -> list[dict]:
    """Row per parameter. Exact path match first, then a unique leaf-name fallback
    (so ``ecommerce.items[0].item_id`` vs ``ep.item_id`` still lines up)."""
    rows: list[dict] = []
    ga_left = dict(ga_params)
    dl_unmatched: dict[str, Any] = {}
    for k, dv in dl_params.items():
        if k in ga_left:
            rows.append(_row(k, k, dv, ga_left.pop(k)))
        else:
            dl_unmatched[k] = dv
    if dl_unmatched and ga_left:
        ga_by_leaf: dict[str, list[str]] = defaultdict(list)
        for gk in ga_left:
            ga_by_leaf[_leaf(gk)].append(gk)
        dl_by_leaf: dict[str, list[str]] = defaultdict(list)
        for dk in dl_unmatched:
            dl_by_leaf[_leaf(dk)].append(dk)
        for leaf, dks in dl_by_leaf.items():
            gks = ga_by_leaf.get(leaf)
            if gks and len(dks) == 1 and len(gks) == 1:
                dk, gk = dks[0], gks[0]
                rows.append(_row(dk, gk, dl_unmatched.pop(dk), ga_left.pop(gk)))
    for k, dv in dl_unmatched.items():
        rows.append({"name": k, "dl_path": k, "ga_path": None, "data_layer": dv, "ga": None,
                     "dl_type": value_type(dv), "ga_type": None, "status": "MISSING_IN_GA"})
    for k, gv in ga_left.items():
        rows.append({"name": k, "dl_path": None, "ga_path": k, "data_layer": None, "ga": gv,
                     "dl_type": None, "ga_type": value_type(gv), "status": "MISSING_IN_DATA_LAYER"})
    return rows


def _row(dk: str, gk: str, dv: Any, gv: Any) -> dict:
    if isinstance(dv, list):  # primitive array vs GA string (e.g. comma joined)
        dv_cmp = ",".join(map(str, dv))
    else:
        dv_cmp = dv
    if _loose_equal(dv_cmp, gv):
        status = "COMMON" if (_wire_type(dv) == _wire_type(gv) or isinstance(dv, (list, bool))) else "TYPE_MISMATCH"
    else:
        status = "VALUE_MISMATCH"
    return {"name": dk if dk == gk else _leaf(dk), "dl_path": dk, "ga_path": gk,
            "data_layer": dv, "ga": gv, "dl_type": value_type(dv), "ga_type": value_type(gv), "status": status}


def summarize_rows(rows: list[dict]) -> dict:
    """Legacy v0.5 diff shape (+ the new per-parameter rows)."""
    common = sorted({r["name"] for r in rows if r["status"] in ("COMMON", "TYPE_MISMATCH")})
    return {
        "common": common,
        "missing_in_ga": sorted(r["name"] for r in rows if r["status"] == "MISSING_IN_GA"),
        "missing_in_data_layer": sorted(r["name"] for r in rows if r["status"] == "MISSING_IN_DATA_LAYER"),
        "different_values": [{"name": r["name"], "data_layer": r["data_layer"], "ga": r["ga"]}
                             for r in rows if r["status"] == "VALUE_MISMATCH"],
        "type_mismatches": [{"name": r["name"], "data_layer_type": r["dl_type"], "ga_type": r["ga_type"]}
                            for r in rows if r["status"] == "TYPE_MISMATCH"],
    }


def _dl_comparable(dl: dict) -> dict:
    if "comparable" in dl:
        return dl["comparable"]
    leaves, _ = flatten(dl.get("payload", {}))
    return comparable_dl_params(leaves)


def _ga_comparable_of(ga: dict) -> dict:
    if "comparable" in ga:
        return ga["comparable"]
    return comparable_ga_params(ga.get("params", {}))


def parameter_diff(dl: dict, ga: dict) -> dict:
    return summarize_rows(compare_parameters(_dl_comparable(dl), _ga_comparable_of(ga)))


def _status_for(rows: list[dict]) -> tuple[str, float]:
    total = len(rows)
    agree = sum(1 for r in rows if r["status"] in ("COMMON", "TYPE_MISMATCH"))
    ratio = agree / max(1, total)
    if any(r["status"] in ("VALUE_MISMATCH", "MISSING_IN_GA") for r in rows):
        return "PARAMETER_MISMATCH", round(.65 + .25 * ratio, 2)
    return "MATCHED", round(.85 + .1 * ratio, 2)


def compare_events(dl: dict, ga: dict):
    """v0.5 signature: returns (status, confidence, reason, legacy_diff)."""
    if not event_key(dl.get("event_name")) or event_key(dl.get("event_name")) != event_key(ga.get("event_name")):
        return "UNMATCHED", 0, "Event names did not match.", {}
    rows = compare_parameters(_dl_comparable(dl), _ga_comparable_of(ga))
    status, conf = _status_for(rows)
    diff = summarize_rows(rows)
    if status == "PARAMETER_MISMATCH":
        return status, conf, "Event name matched but parameter coverage/value differs.", diff
    return status, conf, f"Event name matched; {len(diff['common'])} comparable parameters overlap.", diff


def _similarity(rows: list[dict]) -> float:
    if not rows:
        return 1.0
    good = sum(1.0 if r["status"] == "COMMON" else .8 if r["status"] == "TYPE_MISMATCH" else 0 for r in rows)
    return good / len(rows)


def correlate(dl_events: list[dict], ga_events: list[dict], window_ms: float = 10000,
              early_tolerance_ms: float = 250) -> list[dict]:
    """Correlate DL events (dicts with ``idx``) with GA observations (``idx``).

    Each DL event may match at most one GA hit **per Measurement ID** (a push
    forwarded to two GA4 properties is two legitimate hits). Each GA hit is used
    at most once. Unused GA hits are returned with ``direction='GA_ONLY'``.
    """
    buckets: dict[str, list[dict]] = defaultdict(list)
    for g in ga_events:
        k = event_key(g.get("event_name"))
        if k:
            buckets[k].append(g)
    used: set[int] = set()
    results: list[dict] = []
    for dl in sorted(dl_events, key=lambda d: (d.get("timestamp_ms") or 0, d.get("seq") or 0)):
        k = event_key(dl.get("event_name"))
        cands = [g for g in buckets.get(k, ()) if g["idx"] not in used]
        if not cands:
            results.append(_unmatched(dl))
            continue
        dl_cmp = _dl_comparable(dl)
        dts = dl.get("timestamp_ms")
        by_mid: dict[str | None, list[tuple[float, dict, list, float | None]]] = defaultdict(list)
        for g in cands:
            rows = compare_parameters(dl_cmp, _ga_comparable_of(g))
            delta = (g["timestamp_ms"] - dts) if (dts is not None and g.get("timestamp_ms") is not None) else None
            if delta is None:
                t_score = .5
            elif -early_tolerance_ms <= delta <= window_ms:
                t_score = 1 - min(max(delta, 0), window_ms) / window_ms * .5
            else:
                t_score = 0.0
            score = .6 * _similarity(rows) + .4 * t_score
            by_mid[g.get("measurement_id")].append((score, g, rows, delta))
        for mid, scored in by_mid.items():
            scored.sort(key=lambda x: (-x[0], x[1].get("timestamp_ms") or 0))
            score, g, rows, delta = scored[0]
            status, conf = _status_for(rows)
            reasons = []
            in_window = delta is None or -early_tolerance_ms <= delta <= window_ms
            ambiguous = len(scored) > 1 and abs(scored[1][0] - score) < 1e-6 and \
                summarize_rows(scored[1][2]) != summarize_rows(rows)
            if not in_window:
                # A same-name hit far outside the causal window is not good evidence: only
                # claim it when nothing better exists, and say so.
                status, conf = "UNCERTAIN", round(min(conf, .4), 2)
                reasons.append(f"GA hit is {delta:+.0f} ms from the push, outside the "
                               f"[-{early_tolerance_ms:.0f}, +{window_ms:.0f}] ms correlation window.")
            elif ambiguous:
                status, conf = "UNCERTAIN", round(min(conf, .5), 2)
                reasons.append("Several GA hits match equally well but carry different parameters.")
            elif status == "PARAMETER_MISMATCH":
                reasons.append("Event name matched but parameter coverage/value differs.")
            else:
                n_common = sum(1 for r in rows if r["status"] == "COMMON")
                reasons.append(f"Event name matched; {n_common} comparable parameters overlap.")
            used.add(g["idx"])
            results.append({
                "direction": "DL_TO_GA", "dl_idx": dl["idx"], "ga_idx": g["idx"],
                "dl_event_name": dl["event_name"], "ga_event_name": g.get("event_name"),
                "measurement_id": mid, "status": status, "confidence": conf, "reason": " ".join(reasons),
                "time_delta_ms": None if delta is None else round(delta, 1), "parameters": rows,
                "parameter_diff": summarize_rows(rows), "trigger_type": dl.get("trigger_type") or "UNKNOWN",
            })
    for g in ga_events:
        if g["idx"] not in used:
            results.append({
                "direction": "GA_ONLY", "dl_idx": None, "ga_idx": g["idx"], "dl_event_name": None,
                "ga_event_name": g.get("event_name"), "measurement_id": g.get("measurement_id"),
                "status": "UNMATCHED", "confidence": 0, "reason": "GA4 hit without a corresponding Data Layer event.",
                "time_delta_ms": None, "parameters": [], "parameter_diff": {}, "trigger_type": g.get("trigger_type") or "UNKNOWN",
            })
    return results


def _unmatched(dl: dict) -> dict:
    return {"direction": "DL_TO_GA", "dl_idx": dl["idx"], "ga_idx": None, "dl_event_name": dl["event_name"],
            "ga_event_name": None, "measurement_id": None, "status": "UNMATCHED", "confidence": 0,
            "reason": "No corresponding GA network observation was found.", "time_delta_ms": None,
            "parameters": [], "parameter_diff": {}, "trigger_type": dl.get("trigger_type") or "UNKNOWN"}


def build_mappings(dl_events: list[dict], ga_events: list[dict]) -> list[dict]:
    """v0.5 compatible API: inputs carry DB ``id``; output uses dl_event_id/ga_observation_id."""
    dl = [{**d, "idx": d["id"]} for d in dl_events]
    ga = [{**g, "idx": g["id"]} for g in ga_events]
    out = []
    for m in correlate(dl, ga):
        if m["direction"] != "DL_TO_GA":
            continue
        out.append({"dl_event_id": m["dl_idx"], "ga_observation_id": m["ga_idx"], "dl_event_name": m["dl_event_name"],
                    "ga_event_name": m["ga_event_name"], "status": m["status"], "confidence": m["confidence"],
                    "reason": m["reason"], "parameter_diff": m["parameter_diff"], "time_delta_ms": m["time_delta_ms"],
                    "trigger_type": m["trigger_type"]})
    return out
