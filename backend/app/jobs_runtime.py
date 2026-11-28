"""Job orchestration: scheduling, pause/resume/cancel, restart recovery (US-32/33/34).

Job states:  QUEUED -> STARTING -> RUNNING <-> PAUSED -> COMPLETED | PARTIAL | FAILED | CANCELLED
URL states (job_urls): PENDING -> RUNNING -> COMPLETED | FAILED | SKIPPED

* URLs are streamed from the database in chunks - a 100k URL job never sits in
  memory as one list.
* A page's evidence and its ``job_urls`` state commit in the same transaction,
  so after a crash/restart ``resume`` re-runs exactly the incomplete URLs.
* Cancellation stops scheduling immediately, lets in-flight pages finish for a
  grace period, then terminates them (contexts are always closed). Results
  already persisted remain available.
* All jobs share one browser pool and one adaptive limiter - concurrency is a
  property of the machine, not of a job.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import db as dbmod
from .browser_pool import BrowserPool
from .concurrency import AdaptiveLimiter
from .config import settings
from .crawler import crawl_url
from .metrics import metrics
from .writer import writer

log = logging.getLogger("ga.jobs")
TERMINAL = {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}
CANCEL_GRACE_S = 5.0
CHUNK = 200


class JobRunner:
    def __init__(self, manager: "JobManager", job_id: int, project_id: int, allowed_domains: list[str], include_failed: bool = False):
        self.m = manager
        self.job_id = job_id
        self.project_id = project_id
        self.allowed_domains = allowed_domains
        self.include_failed = include_failed
        self.cancel = asyncio.Event()
        self.unpaused = asyncio.Event()
        self.unpaused.set()
        self.tasks: set[asyncio.Task] = set()
        self.status = "QUEUED"
        self.started = time.time()
        self.task: asyncio.Task | None = None

    async def _set_status(self, status: str, error: str | None = None, extra_sql: str = "") -> None:
        self.status = status

        def fn(c):
            c.execute(f"UPDATE crawl_jobs SET status=?,error=COALESCE(?,error),updated_at=CURRENT_TIMESTAMP{extra_sql} WHERE id=?",
                      (status, error, self.job_id))
        await writer.call(fn)
        log.info("job status", extra={"job_id": self.job_id, "status": status, "stage": "CRAWL"})

    async def run(self) -> None:
        try:
            await self._set_status("STARTING", extra_sql=",started_at=COALESCE(started_at,CURRENT_TIMESTAMP)")
            await self.m.pool.start()
            # A pause requested while starting must win (both writes go through the ordered writer queue).
            await self._set_status("RUNNING" if self.unpaused.is_set() else "PAUSED")
            await self._dispatch()
            await self._finish()
        except asyncio.CancelledError:
            await self._finish(force="CANCELLED")
            raise
        except Exception as exc:
            log.exception("job failed", extra={"job_id": self.job_id, "status": "error", "stage": "CRAWL"})
            await self._finish(force="FAILED", error=str(exc)[:1000])
        finally:
            self.m.runners.pop(self.job_id, None)

    async def _dispatch(self) -> None:
        last_url = 0
        states = "('PENDING','RUNNING','FAILED')" if self.include_failed else "('PENDING','RUNNING')"
        while not self.cancel.is_set():
            async with dbmod.read_db() as c:
                rows = await (await c.execute(
                    f"SELECT ju.url_id, u.url FROM job_urls ju JOIN urls u ON u.id=ju.url_id WHERE ju.job_id=? AND ju.state IN {states} "
                    f"AND ju.url_id>? ORDER BY ju.url_id LIMIT ?", (self.job_id, last_url, CHUNK))).fetchall()
            if not rows:
                break
            for r in rows:
                last_url = r["url_id"]
                await self.unpaused.wait()
                if self.cancel.is_set():
                    break
                await self.m.limiter.acquire()
                if self.cancel.is_set():
                    await self.m.limiter.release()
                    break
                writer.call_nowait(lambda c, uid=r["url_id"]: (
                    c.execute("UPDATE job_urls SET state='RUNNING',started_at=CURRENT_TIMESTAMP WHERE job_id=? AND url_id=?",
                              (self.job_id, uid)),
                    c.execute("UPDATE urls SET status='RUNNING',updated_at=CURRENT_TIMESTAMP WHERE id=?", (uid,))))
                t = asyncio.create_task(self._work(r["url_id"], r["url"]))
                self.tasks.add(t)
                t.add_done_callback(self.tasks.discard)
        if self.cancel.is_set() and self.tasks:
            done, pending = await asyncio.wait(set(self.tasks), timeout=CANCEL_GRACE_S)
            for t in pending:
                t.cancel()
        if self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    async def _work(self, url_id: int, url: str) -> None:
        try:
            bundle = await crawl_url(self.m.pool, url, settings, job_id=self.job_id, url_id=url_id, project_id=self.project_id,
                                     allowed_domains=self.allowed_domains, cancel=self.cancel, limiter=self.m.limiter)
            if bundle.get("cancelled"):
                await self._reset_url(url_id)
                return
            page_id = await writer.submit_page(bundle)
            log.info("url done", extra={"job_id": self.job_id, "page_id": page_id, "url": url, "stage": "CRAWL",
                                        "duration_ms": bundle.get("duration_ms"), "status": bundle.get("state"),
                                        "error_code": bundle.get("error_code"), "retry_count": max(0, (bundle.get("attempts") or 1) - 1)})
        except asyncio.CancelledError:
            await asyncio.shield(self._reset_url(url_id))
            raise
        except Exception:
            log.exception("url worker failed", extra={"job_id": self.job_id, "url": url, "stage": "CRAWL", "status": "error"})
            await writer.submit_page({"job_id": self.job_id, "url_id": url_id, "project_id": self.project_id, "url": url,
                                      "attempts": 1, "state": "FAILED", "error_code": "INTERNAL_ERROR", "error": "internal error",
                                      "analysis": None})
        finally:
            await self.m.limiter.release()

    async def _reset_url(self, url_id: int) -> None:
        await writer.call(lambda c: (
            c.execute("UPDATE job_urls SET state='PENDING' WHERE job_id=? AND url_id=? AND state='RUNNING'", (self.job_id, url_id)),
            c.execute("UPDATE urls SET status='PENDING' WHERE id=? AND status='RUNNING'", (url_id,))))

    async def _finish(self, force: str | None = None, error: str | None = None) -> None:
        def fn(c):
            counts = {r[0]: r[1] for r in c.execute("SELECT state, COUNT(*) FROM job_urls WHERE job_id=? GROUP BY state", (self.job_id,))}
            c.execute("UPDATE job_urls SET state='PENDING' WHERE job_id=? AND state='RUNNING'", (self.job_id,))
            done, failed, skipped = counts.get("COMPLETED", 0), counts.get("FAILED", 0), counts.get("SKIPPED", 0)
            pending = counts.get("PENDING", 0) + counts.get("RUNNING", 0)
            if force:
                status = force
            elif self.cancel.is_set():
                status = "CANCELLED"
            elif pending:
                status = "PARTIAL"
            elif failed and not done:
                status = "FAILED"
            elif failed:
                status = "PARTIAL"
            else:
                status = "COMPLETED"
            c.execute("UPDATE crawl_jobs SET status=?,processed_urls=?,completed_urls=?,failed_urls=?,skipped_urls=?,cancelled_urls=?,"
                      "completed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP,error=COALESCE(?,error) WHERE id=?",
                      (status, done + failed + skipped, done, failed, skipped, pending if status == "CANCELLED" else 0, error, self.job_id))
            return status
        self.status = await writer.call(fn)
        log.info("job finished", extra={"job_id": self.job_id, "status": self.status, "stage": "CRAWL",
                                        "duration_ms": round((time.time() - self.started) * 1000)})


class JobManager:
    def __init__(self) -> None:
        self.pool = BrowserPool(settings)
        self.limiter: AdaptiveLimiter | None = None
        self.runners: dict[int, JobRunner] = {}
        self._adapt_task: asyncio.Task | None = None

    async def start(self) -> None:
        await writer.start()
        self.limiter = AdaptiveLimiter(settings.crawl_concurrency, settings.min_concurrency, settings.effective_max_concurrency(),
                                       settings.adaptive_concurrency, settings)
        await self.recover()
        self._adapt_task = asyncio.create_task(self._adapt_loop())

    async def _adapt_loop(self) -> None:
        while True:
            await asyncio.sleep(settings.adapt_interval_ms / 1000)
            try:
                if self.runners:
                    await self.limiter.adjust()
            except Exception:
                log.exception("adapt failed")

    async def recover(self) -> int:
        """Jobs interrupted by a process restart become PAUSED and resumable."""
        def fn(c):
            ids = [r[0] for r in c.execute("SELECT id FROM crawl_jobs WHERE status IN ('QUEUED','STARTING','RUNNING','PAUSED')")]
            for jid in ids:
                c.execute("UPDATE job_urls SET state='PENDING' WHERE job_id=? AND state='RUNNING'", (jid,))
                c.execute("UPDATE crawl_jobs SET status='PAUSED',error='interrupted: process restarted; resume to continue' "
                          "WHERE id=? AND status!='PAUSED'", (jid,))
            c.execute("UPDATE urls SET status='PENDING' WHERE status IN ('RUNNING','QUEUED') AND id IN "
                      "(SELECT url_id FROM job_urls WHERE state='PENDING')")
            return len(ids)
        return await writer.call(fn)

    async def stop(self) -> None:
        for r in list(self.runners.values()):
            r.cancel.set()
            r.unpaused.set()
            if r.task:
                r.task.cancel()
        for r in list(self.runners.values()):
            if r.task:
                try:
                    await r.task
                except (asyncio.CancelledError, Exception):
                    pass
        if self._adapt_task:
            self._adapt_task.cancel()
        await self.pool.close()
        await writer.stop()

    async def _project(self, project_id: int) -> list[str]:
        async with dbmod.read_db() as c:
            row = await (await c.execute("SELECT allowed_domains_json FROM projects WHERE id=?", (project_id,))).fetchone()
        if row is None:
            raise ValueError(f"project {project_id} not found")
        return json.loads(row[0] or "[]")

    async def create(self, project_id: int = 1, url_ids: list[int] | None = None, config: dict | None = None) -> dict:
        allowed = await self._project(project_id)

        def fn(c):
            cur = c.execute("INSERT INTO crawl_jobs(project_id,status,config_json) VALUES(?, 'QUEUED', ?)",
                            (project_id, json.dumps(config or {})))
            jid = cur.lastrowid
            if url_ids:
                c.executemany("INSERT OR IGNORE INTO job_urls(job_id,url_id) SELECT ?, id FROM urls WHERE id=? AND project_id=?",
                              [(jid, u, project_id) for u in url_ids])
            else:
                c.execute("INSERT INTO job_urls(job_id,url_id) SELECT ?, id FROM urls WHERE project_id=? AND status IN "
                          "('PENDING','FAILED','QUEUED') ORDER BY id", (jid, project_id))
            total = c.execute("SELECT COUNT(*) FROM job_urls WHERE job_id=?", (jid,)).fetchone()[0]
            c.execute("UPDATE crawl_jobs SET total_urls=? WHERE id=?", (total, jid))
            c.execute("UPDATE urls SET status='QUEUED',updated_at=CURRENT_TIMESTAMP WHERE id IN (SELECT url_id FROM job_urls WHERE job_id=?)",
                      (jid,))
            return jid, total
        job_id, total = await writer.call(fn)
        self._launch(job_id, project_id, allowed)
        return {"id": job_id, "status": "QUEUED", "total_urls": total}

    def _launch(self, job_id: int, project_id: int, allowed: list[str], include_failed: bool = False) -> JobRunner:
        r = JobRunner(self, job_id, project_id, allowed, include_failed)
        self.runners[job_id] = r
        r.task = asyncio.create_task(r.run(), name=f"job-{job_id}")
        return r

    async def pause(self, job_id: int) -> str:
        r = self.runners.get(job_id)
        if not r:
            raise KeyError(job_id)
        r.unpaused.clear()
        await r._set_status("PAUSED")
        return "PAUSED"

    async def resume(self, job_id: int, include_failed: bool = False) -> str:
        r = self.runners.get(job_id)
        if r:
            r.unpaused.set()
            await r._set_status("RUNNING")
            return "RUNNING"
        async with dbmod.read_db() as c:
            row = await (await c.execute("SELECT project_id,status FROM crawl_jobs WHERE id=?", (job_id,))).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] == "COMPLETED" and not include_failed:
            return "COMPLETED"
        allowed = await self._project(row["project_id"])
        self._launch(job_id, row["project_id"], allowed, include_failed)
        await writer.call(lambda c: c.execute("UPDATE crawl_jobs SET status='QUEUED',completed_at=NULL,error=NULL WHERE id=?", (job_id,)))
        return "QUEUED"

    async def cancel(self, job_id: int) -> str:
        r = self.runners.get(job_id)
        if not r:
            async with dbmod.read_db() as c:
                row = await (await c.execute("SELECT status FROM crawl_jobs WHERE id=?", (job_id,))).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["status"] in TERMINAL:
                return row["status"]
            await writer.call(lambda c: c.execute("UPDATE crawl_jobs SET status='CANCELLED',completed_at=CURRENT_TIMESTAMP WHERE id=?",
                                                  (job_id,)))
            return "CANCELLED"
        r.cancel.set()
        r.unpaused.set()
        return "CANCELLING"

    async def wait(self, job_id: int, timeout: float | None = None) -> None:
        r = self.runners.get(job_id)
        if r and r.task:
            await asyncio.wait_for(asyncio.shield(r.task), timeout)

    def live_state(self, job_id: int) -> dict:
        r = self.runners.get(job_id)
        return {"in_memory": bool(r), "active_urls": len(r.tasks) if r else 0,
                "concurrency": self.limiter.state() if self.limiter else None}


manager = JobManager()
