"""Reliability: crash recovery, timeouts, cancel, pause/resume, restart-resume, SSRF redirects, cleanup
(US-04 / US-27 / US-28 / US-29 / US-33 / US-34 / US-38)."""
import asyncio
import sqlite3
import time

import psutil
import pytest

from app import db as dbmod
from app.config import settings
from app.metrics import metrics
from conftest import wait_job

pytestmark = pytest.mark.browser


def q(sql, *args):
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def chromium_procs():
    out = []
    for p in psutil.Process().children(recursive=True):
        try:
            if "chrom" in p.name().lower() or "headless" in p.name().lower():
                out.append(p)
        except psutil.NoSuchProcess:
            pass
    return out


async def _job_for(client, project_id, urls):
    r = await client.post(f"/api/urls/bulk?project_id={project_id}", json={"urls": urls})
    assert r.status_code == 200, r.text
    ids = [row["id"] for row in (await client.get(f"/api/urls?project_id={project_id}&limit=1000")).json()["items"]]
    return (await client.post("/api/jobs", json={"project_id": project_id, "url_ids": ids})).json()


async def _project(client, name, domains=()):
    r = await client.post("/api/system/projects", json={"name": name, "allowed_domains": list(domains)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def test_browser_crash_recovery(client, site):
    """US-28: kill Chromium mid-job -> dead browser replaced, affected URLs retried, nothing lost."""
    pid = await _project(client, "crash")
    launches = metrics.counters.get("browser_launches", 0)
    job = await _job_for(client, pid, [f"{site.base}/gen/{i}.html?crash" for i in range(12)])
    for _ in range(100):  # wait until pages are actually being processed
        if q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state IN ('RUNNING','COMPLETED')", job["id"])[0]["n"] >= 2:
            break
        await asyncio.sleep(0.1)
    victims = chromium_procs()
    assert victims, "no chromium process found"
    for p in victims:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    final = await wait_job(client, job["id"])
    states = [r["state"] for r in q("SELECT state FROM job_urls WHERE job_id=?", job["id"])]
    assert states.count("COMPLETED") == 12, states
    assert final["status"] == "COMPLETED"
    assert metrics.counters.get("browser_launches", 0) > launches       # a replacement browser was launched
    assert q("SELECT COUNT(*) n FROM pages WHERE job_id=? AND error_code IS NULL", job["id"])[0]["n"] == 12


async def test_navigation_timeout_is_bounded(client, site):
    """US-29: a hanging server response cannot block the job; it fails as TIMEOUT within its stage budget."""
    pid = await _project(client, "timeout")
    old = settings.crawl_timeout_ms, settings.crawl_retries
    settings.crawl_timeout_ms, settings.crawl_retries = 1200, 1
    try:
        t = time.monotonic()
        job = await _job_for(client, pid, [f"{site.base}/slow?ms=15000", f"{site.base}/normal.html?t"])
        final = await wait_job(client, job["id"], timeout=60)
        elapsed = time.monotonic() - t
    finally:
        settings.crawl_timeout_ms, settings.crawl_retries = old
    rows = {r["url"]: r for r in q("SELECT ju.*, u.url FROM job_urls ju JOIN urls u ON u.id=ju.url_id WHERE job_id=?", job["id"])}
    slow = next(v for k, v in rows.items() if "/slow" in k)
    assert slow["state"] == "FAILED" and slow["error_code"] == "TIMEOUT" and slow["attempts"] == 2
    assert next(v for k, v in rows.items() if "normal" in k)["state"] == "COMPLETED"
    assert final["status"] == "PARTIAL" and elapsed < 15


async def test_cancel_job(client, site):
    """US-33: scheduling stops, in-flight pages finish/terminate, resources released, results kept."""
    pid = await _project(client, "cancel")
    job = await _job_for(client, pid, [f"{site.base}/gen/{i}.html?cancel" for i in range(40)])
    for _ in range(200):
        if q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state='COMPLETED'", job["id"])[0]["n"] >= 2:
            break
        await asyncio.sleep(0.1)
    assert (await client.post(f"/api/jobs/{job['id']}/cancel")).json()["status"] == "CANCELLING"
    final = await wait_job(client, job["id"], timeout=60)
    assert final["status"] == "CANCELLED"
    done = q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state='COMPLETED'", job["id"])[0]["n"]
    pending = q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state='PENDING'", job["id"])[0]["n"]
    assert done >= 2 and pending > 0 and done + pending == 40
    assert q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state='RUNNING'", job["id"])[0]["n"] == 0
    assert q("SELECT COUNT(*) n FROM pages WHERE job_id=?", job["id"])[0]["n"] == done   # persisted results remain
    await asyncio.sleep(0.3)
    assert metrics.gauges.get("active_contexts", 0) == 0 and metrics.gauges.get("active_pages", 0) == 0

    # US-34: resuming the cancelled job crawls only the URLs that never completed.
    assert (await client.post(f"/api/jobs/{job['id']}/resume")).json()["status"] == "QUEUED"
    final = await wait_job(client, job["id"], timeout=120)
    assert final["status"] == "COMPLETED"
    per_url = q("SELECT url_id, COUNT(*) n FROM pages WHERE job_id=? GROUP BY url_id", job["id"])
    assert len(per_url) == 40 and all(r["n"] == 1 for r in per_url)       # no URL crawled twice


async def test_pause_and_resume(client, site):
    pid = await _project(client, "pause")
    job = await _job_for(client, pid, [f"{site.base}/gen/{i}.html?pause" for i in range(10)])
    assert (await client.post(f"/api/jobs/{job['id']}/pause")).json()["status"] == "PAUSED"
    await asyncio.sleep(3)
    n1 = q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state!='PENDING'", job["id"])[0]["n"]
    await asyncio.sleep(2)
    n2 = q("SELECT COUNT(*) n FROM job_urls WHERE job_id=? AND state!='PENDING'", job["id"])[0]["n"]
    assert n1 == n2 < 10                                                    # nothing new scheduled while paused
    assert (await client.get(f"/api/jobs/{job['id']}")).json()["status"] == "PAUSED"
    assert (await client.post(f"/api/jobs/{job['id']}/resume")).json()["status"] == "RUNNING"
    assert (await wait_job(client, job["id"]))["status"] == "COMPLETED"


async def test_restart_recovery_resumes_only_incomplete(client, site):
    """Simulate a process crash: job left RUNNING with half its URLs done -> recover() -> resume."""
    from app.jobs_runtime import manager
    pid = await _project(client, "restart")
    job = await _job_for(client, pid, [f"{site.base}/gen/{i}.html?restart" for i in range(6)])
    await wait_job(client, job["id"])
    jid = job["id"]
    conn = sqlite3.connect(dbmod.DB_PATH)
    half = [r[0] for r in conn.execute("SELECT url_id FROM job_urls WHERE job_id=? ORDER BY url_id LIMIT 3", (jid,))]
    conn.executemany("UPDATE job_urls SET state='RUNNING' WHERE job_id=? AND url_id=?", [(jid, u) for u in half])
    conn.execute("DELETE FROM pages WHERE job_id=? AND url_id IN (%s)" % ",".join("?" * 3), (jid, *half))
    conn.execute("UPDATE crawl_jobs SET status='RUNNING' WHERE id=?", (jid,))
    conn.commit()
    conn.close()
    assert await manager.recover() >= 1
    assert (await client.get(f"/api/jobs/{jid}")).json()["status"] == "PAUSED"
    await client.post(f"/api/jobs/{jid}/resume")
    final = await wait_job(client, jid)
    assert final["status"] == "COMPLETED"
    counts = {r["url_id"]: r["n"] for r in q("SELECT url_id, COUNT(*) n FROM pages WHERE job_id=? GROUP BY url_id", jid)}
    assert set(counts) == set(r["url_id"] for r in q("SELECT url_id FROM job_urls WHERE job_id=?", jid))
    assert all(n == 1 for n in counts.values())


async def test_redirect_outside_project_domains_is_blocked(client, site):
    """US-38: the redirect chain is validated before the browser follows it."""
    pid = await _project(client, "redirects", ["127.0.0.1"])
    target = site.base.replace("127.0.0.1", "localhost") + "/normal.html"
    job = await _job_for(client, pid, [f"{site.base}/redirect?to={target}", f"{site.base}/normal.html?ok"])
    await wait_job(client, job["id"])
    rows = {r["url"]: r for r in q("SELECT ju.*, u.url FROM job_urls ju JOIN urls u ON u.id=ju.url_id WHERE job_id=?", job["id"])}
    red = next(v for k, v in rows.items() if "redirect" in k)
    assert red["error_code"] == "DOMAIN_NOT_ALLOWED" and red["state"] == "FAILED" and red["attempts"] == 1
    # a URL outside the allowed domains is rejected at ingestion already
    r = await client.post(f"/api/urls/bulk?project_id={pid}", json={"urls": ["https://not-allowed.example/x"]})
    assert r.json()["invalid_urls"] == 1 and r.json()["errors"][0]["reason"] == "DOMAIN_NOT_ALLOWED"


async def test_browser_reuse_and_cleanup(site):
    """US-04/US-45: one Chromium serves many URLs; closing the pool leaves no orphan processes."""
    from app.browser_pool import BrowserPool
    from app.crawler import crawl_url
    before = {p.pid for p in chromium_procs()}
    pool = BrowserPool(settings)
    await pool.start()
    launches = metrics.counters.get("browser_launches", 0)
    results = await asyncio.gather(*(crawl_url(pool, f"{site.base}/gen/{i}.html?reuse") for i in range(8)))
    assert all(r["state"] == "COMPLETED" for r in results)
    assert metrics.counters.get("browser_launches", 0) == launches            # no launch per URL
    mine = {p.pid for p in chromium_procs()} - before
    assert mine
    await pool.close()
    await asyncio.sleep(0.5)
    alive = [p for p in psutil.Process().children(recursive=True) if p.pid in mine and p.is_running()
             and p.status() != psutil.STATUS_ZOMBIE]
    assert alive == []
