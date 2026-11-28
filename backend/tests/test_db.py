"""Database: migrations, batched writer, index usage, backup (US-20 / US-21 / US-45)."""
import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from app import db as dbmod

V05 = (Path(__file__).parent / "fixtures" / "schema_v05.sql").read_text()


def test_fresh_database_schema(tmp_db):
    c = sqlite3.connect(tmp_db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"projects", "urls", "job_urls", "pages", "parameter_comparisons", "ecommerce_checks", "url_imports"} <= tables
    assert dbmod.migrate(tmp_db) == dbmod.SCHEMA_VERSION      # idempotent


def test_migrate_v05_database_in_place(tmp_path):
    path = tmp_path / "v05.db"
    c = sqlite3.connect(path)
    c.executescript(V05)
    c.execute("INSERT INTO urls(url,status) VALUES('https://shop.example/a','COMPLETED'),('https://shop.example/b','FAILED')")
    c.execute("INSERT INTO crawl_jobs(status,total_urls) VALUES('RUNNING',2)")
    c.execute("INSERT INTO pages(job_id,url_id,url,status_code,attempts,health_score) VALUES(1,1,'https://shop.example/a',200,1,80)")
    c.execute("INSERT INTO pages(job_id,url_id,url,attempts,error) VALUES(1,2,'https://shop.example/b',2,'boom')")
    c.execute("INSERT INTO dl_events(page_id,event_name,trigger_type,payload_json,timestamp_ms) VALUES(1,'add_to_cart','dataLayer.push','{}',12.5)")
    c.execute("INSERT INTO ga_observations(page_id,measurement_id,event_name,request_url,params_json,timestamp_ms) VALUES(1,'G-1','add_to_cart','u','{}',1)")
    c.execute("INSERT INTO event_mappings(page_id,dl_event_id,ga_observation_id,dl_event_name,ga_event_name,status,confidence) VALUES(1,1,1,'add_to_cart','add_to_cart','MATCHED',0.9)")
    c.execute("INSERT INTO issues(page_id,severity,issue_code,title) VALUES(1,'LOW','GTM_ID_MISSING','x'),(1,'LOW','GTM_ID_MISSING','x')")
    c.commit()
    c.close()

    assert dbmod.migrate(path) == 1
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    assert [dict(r) for r in c.execute("SELECT id,project_id,url,original_url,status FROM urls ORDER BY id")] == [
        {"id": 1, "project_id": 1, "url": "https://shop.example/a", "original_url": "https://shop.example/a", "status": "COMPLETED"},
        {"id": 2, "project_id": 1, "url": "https://shop.example/b", "original_url": "https://shop.example/b", "status": "FAILED"}]
    p = dict(c.execute("SELECT * FROM pages WHERE id=1").fetchone())
    assert p["dl_count"] == 1 and p["ga_count"] == 1 and p["issue_count"] == 2 and p["matched_count"] == 1 and p["health_score"] == 80
    assert c.execute("SELECT normalized_event_name FROM dl_events").fetchone()[0] == "addtocart"
    assert c.execute("SELECT status FROM crawl_jobs").fetchone()[0] == "COMPLETED"   # stale RUNNING job closed
    assert {(r[0], r[1]) for r in c.execute("SELECT url_id,state FROM job_urls")} == {(1, "COMPLETED"), (2, "FAILED")}
    assert c.execute("SELECT COUNT(*) FROM issues").fetchone()[0] == 2                 # legacy rows kept verbatim
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # project scoped uniqueness now applies
    c.execute("INSERT INTO projects(id,name) VALUES(2,'p2')")
    c.execute("INSERT INTO urls(project_id,url) VALUES(2,'https://shop.example/a')")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO urls(project_id,url) VALUES(1,'https://shop.example/a')")


def _analysis_stub(n_dl=3):
    from app.analysis import analyze_page
    from app.config import settings
    pushes = [{"seq": i, "timestamp_ms": 1000.0 + i, "source": "dataLayer.push", "ready_state": "complete",
               "payload": {"event": f"ev_{i}", "value": i}} for i in range(n_dl)]
    ga = [{"url": f"https://x/g/collect?v=2&tid=G-AAAAAAA&_s={i}&en=ev_{i}&epn.value={i}", "body": None, "method": "GET",
           "resource_type": "ping", "timestamp_ms": 1010.0 + i, "status": 204} for i in range(n_dl)]
    raw = {"url": "https://x/", "final_url": "https://x/", "status_code": 200, "snapshot": {"pushes": pushes, "gtag": [], "interactions": [],
           "timing": {"time_origin": 900.0, "dom_content_loaded": 950.0, "load": 990.0}, "signals": {}}, "ga_requests": ga,
           "tag_requests": [], "probes": [{"decision": "SKIPPED", "reason": "SUBMIT", "selector": "button"}], "timings": {}}
    return analyze_page(raw, settings)


async def test_writer_batches_and_links_ids(tmp_db):
    from app.writer import DBWriter
    dbmod.set_db_path(tmp_db)
    try:
        w = DBWriter()
        await w.start()
        ids = await asyncio.gather(*(w.submit_page({"url": f"https://x/{i}", "analysis": _analysis_stub(), "project_id": 1})
                                     for i in range(30)))
        await w.stop()
    finally:
        from conftest import _TMP
        dbmod.set_db_path(Path(_TMP) / "test.db")
    assert sorted(ids) == list(range(1, 31))
    c = sqlite3.connect(tmp_db)
    assert c.execute("SELECT COUNT(*) FROM dl_events").fetchone()[0] == 90
    # every mapping points at a DL event and a GA hit on the same page
    bad = c.execute("SELECT COUNT(*) FROM event_mappings m LEFT JOIN dl_events d ON d.id=m.dl_event_id "
                    "LEFT JOIN ga_observations g ON g.id=m.ga_observation_id WHERE m.direction='DL_TO_GA' AND "
                    "(d.page_id IS NOT m.page_id OR g.page_id IS NOT m.page_id OR d.event_name != g.event_name)").fetchone()[0]
    assert bad == 0
    assert c.execute("SELECT COUNT(*) FROM event_mappings WHERE status='MATCHED'").fetchone()[0] == 90
    assert c.execute("SELECT COUNT(*) FROM interactions WHERE probe_status='SKIPPED'").fetchone()[0] == 30
    tl = c.execute("SELECT ref_kind, ref_id FROM event_timelines WHERE event_type='DATA_LAYER' LIMIT 1").fetchone()
    assert tl[0] == "dl" and c.execute("SELECT 1 FROM dl_events WHERE id=?", (tl[1],)).fetchone()


async def test_writer_isolates_bad_pages(tmp_db):
    from app.writer import DBWriter
    dbmod.set_db_path(tmp_db)
    try:
        w = DBWriter()
        await w.start()
        good = w.submit_page({"url": "https://x/ok", "analysis": _analysis_stub(1), "project_id": 1})
        bad = w.submit_page({"url": None, "analysis": None, "project_id": 1})            # NOT NULL violation
        res = await asyncio.gather(good, bad, return_exceptions=True)
        await w.stop()
    finally:
        from conftest import _TMP
        dbmod.set_db_path(Path(_TMP) / "test.db")
    assert isinstance(res[0], int) and isinstance(res[1], Exception)
    assert sqlite3.connect(tmp_db).execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 1


HOT_QUERIES = {
    "pages by job": "SELECT * FROM pages p WHERE p.job_id=1 ORDER BY p.id DESC LIMIT 100",
    "pages by project": "SELECT * FROM pages p WHERE p.project_id=1 ORDER BY p.id DESC LIMIT 100",
    "issues by severity": "SELECT * FROM issues i WHERE i.severity='HIGH' AND i.issue_code='DL_WITHOUT_GA'",
    "issues by code": "SELECT COUNT(*) FROM issues WHERE issue_code='X'",
    "issues by page": "SELECT * FROM issues WHERE page_id=5",
    "mappings by status": "SELECT COUNT(*) FROM event_mappings WHERE status='MATCHED' AND direction='DL_TO_GA'",
    "mappings by event": "SELECT * FROM event_mappings WHERE normalized_event_name='purchase'",
    "dl by event": "SELECT * FROM dl_events WHERE normalized_event_name='purchase'",
    "dl by name": "SELECT * FROM dl_events WHERE event_name='purchase'",
    "dl by timestamp": "SELECT * FROM dl_events WHERE timestamp_ms > 5",
    "ga by mid": "SELECT * FROM ga_observations WHERE measurement_id='G-X'",
    "timeline by page": "SELECT * FROM event_timelines WHERE page_id=3 ORDER BY timestamp_ms",
    "job url state": "SELECT * FROM job_urls WHERE job_id=1 AND state='PENDING'",
    "urls by status": "SELECT * FROM urls WHERE project_id=1 AND status='PENDING'",
    "gtm signal": "SELECT * FROM tech_signals WHERE signal_type='gtm_id' AND signal_value='GTM-1'",
    "params by page": "SELECT * FROM parameter_comparisons WHERE page_id=1 AND status='VALUE_MISMATCH'",
}


@pytest.mark.parametrize("name", sorted(HOT_QUERIES))
def test_hot_queries_use_indexes(tmp_db, name):
    """US-21: every high-frequency query dimension is served by an index (no full table scan)."""
    c = sqlite3.connect(tmp_db)
    plan = " | ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + HOT_QUERIES[name]))
    assert "USING" in plan and not plan.startswith("SCAN "), plan


def test_online_backup(tmp_db, tmp_path):
    dbmod.set_db_path(tmp_db)
    try:
        out = dbmod.backup(tmp_path / "bk" / "copy.db")
    finally:
        from conftest import _TMP
        dbmod.set_db_path(Path(_TMP) / "test.db")
    assert sqlite3.connect(out).execute("PRAGMA integrity_check").fetchone()[0] == "ok"
