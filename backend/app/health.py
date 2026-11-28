"""Deterministic, explainable page health score (US-26).

score = sum(weight_d * ratio_d) over the dimensions below, then capped:
  * any CRITICAL issue caps the score at 49
  * a page with neither Data Layer nor GA evidence scores 0
Each dimension is reported with its ratio, points and a plain explanation, so
the number can always be reproduced by hand.
"""
from __future__ import annotations

WEIGHTS = {
    "data_layer_coverage": 15,
    "ga_coverage": 15,
    "event_matching": 25,
    "parameter_accuracy": 15,
    "ecommerce_health": 10,
    "implementation_signals": 10,
    "issue_severity": 10,
}
CRITICAL_CAP = 49.0


def compute_health(*, dl_count: int, ga_count: int, correlatable: int, matched: int, mismatched: int,
                   uncertain: int, param_rows: int, param_ok: int, ecommerce_events: int,
                   ecommerce_findings: int, has_measurement_id: bool, gtm_status: str, config_observed: bool,
                   severities: dict[str, int]) -> tuple[float, dict]:
    if not dl_count and not ga_count:
        return 0.0, {"score": 0.0, "dimensions": [], "explanation": "No Data Layer or GA4 evidence observed."}
    dims = []

    def add(key: str, ratio: float, why: str) -> None:
        ratio = max(0.0, min(1.0, ratio))
        dims.append({"dimension": key, "weight": WEIGHTS[key], "ratio": round(ratio, 3),
                     "points": round(WEIGHTS[key] * ratio, 2), "explanation": why})

    add("data_layer_coverage", 1.0 if dl_count else 0.0,
        f"{dl_count} Data Layer events captured." if dl_count else "No Data Layer events captured.")
    add("ga_coverage", 1.0 if ga_count else 0.0,
        f"{ga_count} GA4 hits observed." if ga_count else "No GA4 collect requests observed.")
    if correlatable:
        r = (matched + .5 * mismatched + .25 * uncertain) / correlatable
        add("event_matching", r, f"{matched} matched, {mismatched} parameter mismatch, {uncertain} uncertain of "
                                 f"{correlatable} correlatable Data Layer events.")
    else:
        add("event_matching", 1.0 if ga_count else 0.0, "No correlatable Data Layer events (GA-only page)."
            if ga_count else "Nothing to correlate.")
    add("parameter_accuracy", (param_ok / param_rows) if param_rows else (1.0 if matched or not correlatable else 0.0),
        f"{param_ok}/{param_rows} compared parameters agree." if param_rows else "No parameters to compare.")
    if ecommerce_events:
        add("ecommerce_health", max(0.0, 1 - ecommerce_findings / (ecommerce_events * 3)),
            f"{ecommerce_findings} ecommerce findings across {ecommerce_events} ecommerce events.")
    else:
        add("ecommerce_health", 1.0, "No ecommerce events on this page (not applicable).")
    sig = (.5 if has_measurement_id else 0) + (.25 if gtm_status == "DETECTED" else .1 if gtm_status == "INCONCLUSIVE" else 0) \
        + (.25 if config_observed or gtm_status == "DETECTED" else 0)
    add("implementation_signals", sig, f"Measurement ID {'found' if has_measurement_id else 'missing'}; GTM {gtm_status.lower()}; "
                                       f"config {'observed' if config_observed else 'not observed'}.")
    crit, high, med = severities.get("CRITICAL", 0), severities.get("HIGH", 0), severities.get("MEDIUM", 0)
    add("issue_severity", 0.0 if crit else max(0.0, 1 - .25 * high - .1 * med),
        f"{crit} critical, {high} high, {med} medium issues.")
    score = round(sum(d["points"] for d in dims), 1)
    capped = False
    if crit and score > CRITICAL_CAP:
        score, capped = CRITICAL_CAP, True
    return score, {"score": score, "dimensions": dims, "critical_cap_applied": capped,
                   "explanation": "Weighted sum of dimensions" + ("; capped at 49 because of critical issues." if capped else ".")}
