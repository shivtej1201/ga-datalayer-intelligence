"""Functional accuracy suite (US-42): every fixture page through the full pipeline
(API -> job -> browser -> analysis -> DB) compared with tests/fixtures/expected.json."""
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

import pytest

from app import db as dbmod

EXPECTED = {k: v for k, v in json.loads((Path(__file__).parent / "fixtures" / "expected.json").read_text()).items() if not k.startswith("_")}
pytestmark = pytest.mark.browser


def q(sql, *args):
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


@pytest.mark.parametrize("name", sorted(EXPECTED))
async def test_fixture_matches_expectation(audit_run, name):
    exp = EXPECTED[name]
    page = audit_run["pages"][name]
    assert page is not None, f"{name} was not crawled"
    assert page["error_code"] is None, f"{name} failed: {page['error_code']} {page['error']}"
    pid = page["id"]

    maps = q("SELECT m.*, d.trigger_type dl_trigger FROM event_mappings m LEFT JOIN dl_events d ON d.id=m.dl_event_id "
             "WHERE m.page_id=? AND m.direction='DL_TO_GA'", pid)
    got = defaultdict(list)
    for m in maps:
        got[m["dl_event_name"]].append(m["status"])
    assert {k: sorted(v) for k, v in got.items()} == {k: sorted(v) for k, v in exp["dl"].items()}, f"{name}: mappings"

    codes = {i["issue_code"]: i for i in q("SELECT * FROM issues WHERE page_id=?", pid)}
    for c in exp.get("require", []):
        assert c in codes, f"{name}: expected issue {c}, got {sorted(codes)}"
    for c in exp.get("forbid", []):
        assert c not in codes, f"{name}: unexpected issue {c}"
    for prefix in exp.get("forbid_prefix", []):
        assert not [c for c in codes if c.startswith(prefix)], f"{name}: unexpected {prefix}* issues"
    for c, sev in exp.get("severity", {}).items():
        assert codes[c]["severity"] == sev
    for i in codes.values():                                    # US-25: every issue carries evidence
        assert i["evidence_json"] and i["evidence_json"] not in ("{}", "null"), f"{name}: {i['issue_code']} has no evidence"
    if "gtm" in exp:
        assert page["gtm_status"] == exp["gtm"]
    for ev, trig in exp.get("triggers", {}).items():
        assert {m["dl_trigger"] for m in maps if m["dl_event_name"] == ev} == {trig}, f"{name}: trigger for {ev}"
    ga = q("SELECT * FROM ga_observations WHERE page_id=?", pid)
    if "ga_events" in exp:
        assert sorted(g["event_name"] for g in ga) == sorted(exp["ga_events"])
    for ev, trig in exp.get("ga_triggers", {}).items():
        assert {g["trigger_type"] for g in ga if g["event_name"] == ev} == {trig}, f"{name}: GA trigger for {ev}"
    if "params" in exp:
        rows = {r["parameter_name"]: r["status"] for r in q("SELECT * FROM parameter_comparisons WHERE page_id=?", pid)}
        for p, st in exp["params"].items():
            assert rows.get(p) == st, f"{name}: parameter {p} -> {rows.get(p)} (expected {st})"
    for t, v in exp.get("signals", {}).items():
        assert v in {s["signal_value"] for s in q("SELECT * FROM tech_signals WHERE page_id=? AND signal_type=?", pid, t)}
    if "min_health" in exp:
        assert page["health_score"] >= exp["min_health"]
    if "max_health" in exp:
        assert page["health_score"] <= exp["max_health"]
    if "max_duration_ms" in exp:
        assert page["duration_ms"] <= exp["max_duration_ms"]
    dl_names = {d["event_name"] for d in q("SELECT event_name FROM dl_events WHERE page_id=?", pid)}
    for ev in exp.get("absent_events", []):
        assert ev not in dl_names, f"{name}: dangerous control was clicked ({ev})"
    probes = q("SELECT * FROM interactions WHERE page_id=?", pid)
    if exp.get("probe_skips"):
        reasons = {p["probe_reason"] for p in probes if p["probe_status"] == "SKIPPED"}
        assert set(exp["probe_skips"]) <= reasons, f"{name}: probe skip reasons {reasons}"
    if exp.get("probes_clicked_min"):
        assert sum(1 for p in probes if p["probe_status"] == "CLICKED") >= exp["probes_clicked_min"]
    for secret in exp.get("never_stored", []):
        for table, cols in (("dl_events", "payload_json"), ("ga_observations", "params_json || request_url"),
                            ("event_parameters", "parameter_value_json"), ("event_timelines", "payload_json"),
                            ("issues", "evidence_json"), ("parameter_comparisons", "dl_value_json || ga_value_json"),
                            ("event_mappings", "parameter_diff_json")):
            hits = q(f"SELECT COUNT(*) n FROM {table} WHERE page_id=? AND ({cols}) LIKE ?", pid, f"%{secret}%")[0]["n"]
            assert hits == 0, f"{name}: '{secret}' persisted in {table}"


async def test_failure_routes(audit_run):
    p = audit_run["pages"]
    assert p["status_500"]["error_code"] == "5XX" and p["status_500"]["attempts"] == 2        # retried once
    assert p["status_404"]["error_code"] == "HTTP_404" and p["status_404"]["attempts"] == 1   # permanent: not retried
    assert p["flaky"]["error_code"] is None and p["flaky"]["attempts"] == 2                   # recovered on retry
    states = {r["url_id"]: r["state"] for r in q("SELECT * FROM job_urls WHERE job_id=?", audit_run["job"]["id"])}
    assert states[p["status_500"]["url_id"]] == "FAILED" and states[p["flaky"]["url_id"]] == "COMPLETED"
    assert audit_run["job"]["status"] == "PARTIAL"


async def test_timeline_is_sorted_and_linked(audit_run):
    pid = audit_run["pages"]["click"]["id"]
    tl = q("SELECT * FROM event_timelines WHERE page_id=? ORDER BY timestamp_ms, seq, id", pid)
    ts = [t["timestamp_ms"] for t in tl]
    assert ts == sorted(ts)
    types = [t["event_type"] for t in tl]
    for needed in ("NAVIGATION_START", "DOM_CONTENT_LOADED", "PAGE_LOADED", "GTM_DETECTED", "DATA_LAYER", "INTERACTION",
                   "GA4_REQUEST", "CORRELATION"):
        assert needed in types, needed
    assert types.index("INTERACTION") < max(i for i, t in enumerate(types) if t == "CORRELATION")
    corr = next(t for t in tl if t["event_type"] == "CORRELATION" and t["event_name"] == "cta_click")
    kinds = {r["kind"] for r in json.loads(corr["related_json"])}
    assert kinds == {"dl", "ga"}
    dl_row = next(t for t in tl if t["event_type"] == "DATA_LAYER" and t["event_name"] == "cta_click")
    assert dl_row["ref_kind"] == "dl" and dl_row["ref_id"]


async def test_no_duplicate_issue_rows(audit_run):
    dups = q("SELECT page_id, fingerprint, COUNT(*) n FROM issues GROUP BY page_id, fingerprint HAVING n>1")
    assert dups == []
