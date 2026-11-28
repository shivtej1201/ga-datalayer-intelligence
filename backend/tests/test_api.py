"""API contract tests (US-43), CSV ingestion (US-02) and API security (US-37).

v0.5 response keys are asserted explicitly so the optimization stays backwards compatible."""
import csv
import io
import json

import pytest

from app.config import settings
from conftest import wait_job

pytestmark = pytest.mark.browser

V05_SUMMARY = {"urls", "pages", "dl_events", "ga_observations", "matched", "unmatched", "mismatch", "issues", "high_issues", "avg_health"}
V05_PAGE = {"id", "job_id", "url_id", "url", "status_code", "final_url", "title", "attempts", "health_score", "error", "created_at",
            "dl_count", "ga_count", "issue_count"}
V05_MAPPING = {"id", "page_id", "dl_event_id", "ga_observation_id", "dl_event_name", "ga_event_name", "status", "confidence", "reason",
               "trigger_type", "time_delta_ms", "parameter_diff_json", "url"}
V05_DETAIL = {"page", "data_layer", "ga", "mappings", "issues", "signals", "timeline"}
PAGED = {"items", "limit", "offset", "next_offset", "total"}


async def test_health(client):
    r = await client.get("/health")
    assert r.json()["status"] == "ok" and r.headers["x-content-type-options"] == "nosniff"


async def test_summary_contract(client, audit_run):
    s = (await client.get("/api/audit/summary")).json()
    assert V05_SUMMARY <= set(s)
    assert all(isinstance(s[k], (int, float)) for k in V05_SUMMARY)
    assert s["matched"] > 0 and s["dl_events"] > 0
    js = (await client.get(f"/api/audit/summary?job_id={audit_run['job']['id']}")).json()
    assert js["pages"] == len([p for p in audit_run["pages"].values() if p])


async def test_pages_contract_pagination_filter_sort(client, audit_run):
    r = (await client.get("/api/audit/pages?limit=5")).json()
    assert PAGED <= set(r) and len(r["items"]) == 5 and r["next_offset"] == 5 and r["total"] >= 20
    assert V05_PAGE <= set(r["items"][0])
    assert "health_breakdown_json" not in r["items"][0]                       # lists return lean rows
    r2 = (await client.get("/api/audit/pages?limit=5&offset=5")).json()
    assert {p["id"] for p in r["items"]}.isdisjoint({p["id"] for p in r2["items"]})
    srt = (await client.get(f"/api/audit/pages?job_id={audit_run['job']['id']}&sort=health_score&limit=100")).json()["items"]
    scores = [p["health_score"] for p in srt]
    assert scores == sorted(scores)
    assert (await client.get("/api/audit/pages?sort=password")).status_code == 400   # sort columns are whitelisted
    failed = (await client.get(f"/api/audit/pages?job_id={audit_run['job']['id']}&failed=true")).json()["items"]
    assert {p["error_code"] for p in failed} == {"5XX", "HTTP_404"}


async def test_page_detail_contract_and_sections(client, audit_run):
    pid = audit_run["pages"]["param_mismatch"]["id"]
    d = (await client.get(f"/api/audit/page/{pid}")).json()
    assert V05_DETAIL <= set(d) and d["page"]["id"] == pid
    assert (await client.get("/api/audit/page/999999")).json() == {"error": "not_found"}
    ov = (await client.get(f"/api/pages/{pid}/overview")).json()
    assert ov["page"]["health_breakdown"]["dimensions"] and ov["signals"]
    for section in ("datalayer", "ga", "mappings", "parameters", "raw-parameters", "timeline", "interactions", "issues", "ecommerce"):
        r = await client.get(f"/api/pages/{pid}/{section}?limit=50")
        assert r.status_code == 200, section
        assert PAGED <= set(r.json()), section
    params = (await client.get(f"/api/pages/{pid}/parameters?status=VALUE_MISMATCH")).json()["items"]
    assert [p["parameter_name"] for p in params] == ["value"]
    assert (await client.get("/api/pages/999999/timeline")).status_code == 404


async def test_mappings_issues_events_contract(client, audit_run):
    m = (await client.get("/api/audit/mappings?limit=50")).json()
    assert V05_MAPPING <= set(m["items"][0])
    assert all(x["direction"] == "DL_TO_GA" for x in m["items"])
    mm = (await client.get("/api/audit/mappings?status=PARAMETER_MISMATCH&limit=100")).json()["items"]
    assert mm and all(x["status"] == "PARAMETER_MISMATCH" for x in mm)
    iss = (await client.get("/api/audit/issues?severity=CRITICAL&limit=100")).json()
    assert iss["items"] and {i["severity"] for i in iss["items"]} == {"CRITICAL"}
    assert {"issue_code", "event_name", "parameter", "occurrences", "url"} <= set(iss["items"][0])
    summ = (await client.get("/api/audit/issues/summary")).json()
    assert "by_severity" in summ and summ["items"]
    pid = audit_run["pages"]["click"]["id"]
    for path in ("/api/events/data-layer", "/api/events/ga-observations", f"/api/events/timeline/{pid}",
                 f"/api/events/issues/{pid}", f"/api/events/parameters/{pid}", f"/api/events/comparisons/{pid}"):
        r = (await client.get(path)).json()
        assert isinstance(r["items"], list) and r["items"], path


async def test_jobs_contract_and_sse(client, audit_run):
    jid = audit_run["job"]["id"]
    j = (await client.get(f"/api/jobs/{jid}")).json()
    assert {"id", "status", "total_urls", "processed_urls", "completed_urls", "failed_urls", "url_states", "progress", "live"} <= set(j)
    assert j["processed_urls"] == j["total_urls"] and j["progress"] == 1.0
    assert (await client.get("/api/jobs")).json()["items"][0]["id"] >= jid
    ju = (await client.get(f"/api/jobs/{jid}/urls?state=FAILED")).json()
    assert {r["error_code"] for r in ju["items"]} == {"5XX", "HTTP_404"}
    async with client.stream("GET", f"/api/jobs/{jid}/events?interval_ms=250") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = []
        async for line in resp.aiter_lines():
            if line.startswith("event:"):
                events.append(line.split(":", 1)[1].strip())
            if line.startswith("data:") and events and events[-1] == "status":
                assert json.loads(line[5:])["id"] == jid
            if "done" in events:
                break
    assert events[0] == "status" and events[-1] == "done"
    assert (await client.post("/api/jobs/999999/pause")).status_code == 404


async def test_report_contract(client, audit_run):
    r = (await client.get(f"/api/audit/report?job_id={audit_run['job']['id']}")).json()
    for k in ("total_urls", "processed", "failed", "data_layer_coverage", "ga4_coverage", "matched_events", "unmatched_events",
              "parameter_mismatches", "critical_issues", "ecommerce_issues", "gtm_coverage", "measurement_id_coverage",
              "average_health_score"):
        assert k in r, k
    assert r["total_urls"] == len(audit_run["urls"]) and r["failed"] == 2
    assert 0 < r["data_layer_coverage"] <= 100 and r["critical_issues"] >= 1 and r["ecommerce_issues"] >= 3


@pytest.mark.parametrize("kind", ["pages", "datalayer", "ga4", "mappings", "parameters", "issues", "ecommerce", "interactions", "timeline",
                                  "data_layer", "event_mappings"])
async def test_exports_stream_csv(client, audit_run, kind):
    async with client.stream("GET", f"/api/audit/export/{kind}.csv?job_id={audit_run['job']['id']}") as resp:
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
        body = "".join([chunk async for chunk in resp.aiter_text()])
    rows = list(csv.reader(io.StringIO(body)))
    assert len(rows) > 1 and "page_id" in rows[0] or "id" in rows[0]
    assert len({len(r) for r in rows}) == 1                                    # rectangular


async def test_csv_import_reports_counts(client):
    big = "x" * 200_000                                                         # > csv field limit -> malformed row
    text = ("id,URL,notes\n1,https://csv.example/a,\n2,https://CSV.example/a/,dup by normalization\n3,https://csv.example/a#top,dup\n"
            ",,\n4,javascript:alert(1),bad scheme\n5,http://localhost/admin,ssrf\n6,https://csv.example/b,\n"
            f'7,"{big}",too long\n8,https://csv.example/c?x=1&&y=2,\n')
    r = await client.post("/api/urls/csv?project_id=1", files={"file": ("urls.csv", text, "text/csv")})
    assert r.status_code == 200, r.text
    rep = r.json()
    # rows: a, A/ (dup), a#top (dup), javascript: (invalid), localhost (valid: tests allow private targets),
    # b, oversized field (malformed, import continues), c?x=1&&y=2
    assert rep["total_rows"] == 8 and rep["blank_rows"] == 1
    assert rep["valid_urls"] == 6 and rep["invalid_urls"] == 2
    assert rep["duplicates"] == 2 and rep["accepted_urls"] == 4
    reasons = {e["row"]: e["reason"] for e in rep["errors"]}
    assert "SCHEME_NOT_ALLOWED" in reasons.values() and any("malformed" in v for v in reasons.values())
    urls = {u["url"]: u for u in (await client.get("/api/urls?q=csv.example&limit=100")).json()["items"]}
    assert "https://csv.example/a" in urls and "https://csv.example/c?x=1&y=2" in urls
    assert urls["https://csv.example/a"]["original_url"] == "https://csv.example/a"


async def test_csv_import_async_progress_and_headerless(client):
    body = "\n".join(f"https://bulk.example/p{i}" for i in range(2500)) + "\nhttps://bulk.example/p1\n"
    r = (await client.post("/api/urls/csv?async=true", files={"file": ("list.txt", body, "text/plain")})).json()
    assert r["status"] == "RUNNING"
    import asyncio
    for _ in range(100):
        st = (await client.get(f"/api/urls/imports/{r['import_id']}")).json()
        if st["status"] != "RUNNING":
            break
        await asyncio.sleep(0.05)
    assert st["status"] == "COMPLETED" and st["accepted_urls"] == 2500 and st["duplicates"] == 1 and st["progress"] == 1.0


async def test_csv_import_rejects_binary(client):
    r = await client.post("/api/urls/csv", files={"file": ("book.xlsx", b"PK\x03\x04binary", "application/vnd.ms-excel")})
    assert r.status_code == 415


async def test_single_and_bulk_url_validation(client):
    assert (await client.post("/api/urls", json={"url": "file:///etc/passwd"})).status_code == 422
    r = (await client.post("/api/urls/bulk", json={"urls": ["https://ok.example/", "not a url at all", ""]})).json()
    assert r["accepted_urls"] + r["duplicates"] == 1 and r["invalid_urls"] == 1 and r["blank_rows"] == 1


async def test_no_secrets_in_api_responses(client, audit_run):
    """US-37: GA credentials stay server-side - no endpoint may echo them."""
    old = settings.ga_credentials_json, settings.ga_property_id
    secret = "SUPER-SECRET-KEY-6f1e"
    settings.ga_credentials_json = json.dumps({"private_key": secret, "client_email": "svc@proj.iam"})
    settings.ga_property_id = "987654321987"
    try:
        pid = audit_run["pages"]["normal"]["id"]
        paths = ["/health", "/api/ga/status", "/api/system/config", "/api/system/metrics", "/api/system/projects", "/api/audit/summary",
                 "/api/audit/report", f"/api/audit/page/{pid}", f"/api/pages/{pid}/overview", "/api/jobs", "/api/urls"]
        for p in paths:
            text = (await client.get(p)).text
            assert secret not in text and "svc@proj.iam" not in text and "987654321987" not in text, p
        assert (await client.get("/api/ga/status")).json() == {"configured": True}
    finally:
        settings.ga_credentials_json, settings.ga_property_id = old


async def test_metrics_contract(client, audit_run):
    m = (await client.get("/api/system/metrics")).json()
    for k in ("resources", "urls_processed", "urls_per_sec", "url_duration_ms", "error_rate", "db", "browser", "concurrency", "stages"):
        assert k in m, k
    for k in ("cpu_percent", "rss_mb", "browser_rss_mb"):
        assert k in m["resources"]
    for k in ("launch_ms", "context_ms", "page_ms", "navigation_ms", "extraction_ms", "active_browsers", "active_pages", "crashes"):
        assert k in m["browser"], k
    assert m["url_duration_ms"]["count"] > 0 and m["db"]["write_batch_ms"]["count"] > 0
    assert m["concurrency"]["min"] <= m["concurrency"]["limit"] <= m["concurrency"]["max"]


async def test_project_crud(client):
    r = await client.post("/api/system/projects", json={"name": "contract-proj", "allowed_domains": ["shop.example"]})
    pid = r.json()["id"]
    assert (await client.post("/api/system/projects", json={"name": "contract-proj"})).status_code == 409
    assert (await client.patch(f"/api/system/projects/{pid}", json={"allowed_domains": ["a.example", "b.example"]})).json()["ok"]
    items = {p["id"]: p for p in (await client.get("/api/system/projects")).json()["items"]}
    assert items[pid]["allowed_domains"] == ["a.example", "b.example"]
    assert (await client.post("/api/jobs", json={"project_id": 99999})).status_code == 404
