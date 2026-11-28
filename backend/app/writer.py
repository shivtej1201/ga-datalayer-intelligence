"""Batched, single-writer persistence (US-20).

v0.5 issued one ``execute`` per parameter/event/timeline row on a fresh
connection per URL and re-read the rows it had just written to correlate them.
Now:

* the analysis is computed in memory before persistence,
* one dedicated writer connection (own thread) commits **many pages per
  transaction** (``db_batch_max_pages`` / ``db_flush_interval_ms``),
* every table is written with ``executemany`` (statements are prepared once and
  cached by sqlite3),
* row ids are allocated by the writer so cross references (mapping -> DL event,
  timeline -> GA hit) need no read-back,
* each page is isolated in a SAVEPOINT: one bad page never rolls back the batch,
* the page row, its evidence and the job/URL state change commit atomically,
  which is what makes resume safe (US-34),
* the queue is bounded, so a slow disk back-pressures the crawler instead of
  growing memory (US-30).
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import db as dbmod
from .config import settings
from .metrics import metrics
from .normalizer import event_key

log = logging.getLogger("ga.writer")
ALLOCATED = ("pages", "dl_events", "ga_observations", "interactions", "event_mappings")


def _j(v: Any) -> str:
    return json.dumps(v, default=str, separators=(",", ":"), ensure_ascii=False)


class DBWriter:
    def __init__(self) -> None:
        self._queue: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-writer")
        self._conn = None
        self._next: dict[str, int] = {}
        self.generation = 0          # bumps on every commit; used for API cache invalidation
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        if self._task:
            return
        self._queue = asyncio.Queue(maxsize=settings.db_queue_max)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._exec, self._open)
        self._task = asyncio.create_task(self._run(), name="db-writer")

    def _open(self) -> None:
        self._conn = dbmod.connect_sync()
        for t in ALLOCATED:
            self._next[t] = self._conn.execute(f"SELECT COALESCE(MAX(id),0) FROM {t}").fetchone()[0] + 1

    async def stop(self) -> None:
        if not self._task:
            return
        await self._queue.put(None)
        await self._task
        self._task = None
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._exec, self._close)

    def _close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    async def flush(self) -> None:
        await self.call(lambda conn: None)

    # ---------------------------------------------------------------- API
    async def submit_page(self, bundle: dict) -> int:
        fut = asyncio.get_running_loop().create_future()
        await self._queue.put(("page", bundle, fut))
        metrics.gauge("db_queue_depth", self._queue.qsize())
        return await fut

    def call_nowait(self, fn: Callable[[Any], Any]) -> asyncio.Future:
        """Enqueue ``fn`` without waiting for its commit (FIFO: it still precedes later items)."""
        fut = asyncio.get_running_loop().create_future()
        try:
            self._queue.put_nowait(("call", fn, fut))
        except asyncio.QueueFull:  # writer far behind: fall back to an ordered blocking put
            asyncio.ensure_future(self._queue.put(("call", fn, fut)))
        return fut

    async def call(self, fn: Callable[[Any], Any]) -> Any:
        """Run ``fn(conn)`` inside the writer's next transaction."""
        fut = asyncio.get_running_loop().create_future()
        await self._queue.put(("call", fn, fut))
        return await fut

    # ---------------------------------------------------------------- loop
    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        stopping = False
        while not stopping:
            item = await self._queue.get()
            if item is None:
                break
            batch = [item]
            # Group commit: take everything that queued up while the previous transaction ran.
            # No artificial wait - under load the queue fills by itself; when idle, latency stays ~0.
            if settings.db_flush_interval_ms > 0:
                await asyncio.sleep(settings.db_flush_interval_ms / 1000)
            while len(batch) < settings.db_batch_max_pages and not self._queue.empty():
                nxt = self._queue.get_nowait()
                if nxt is None:
                    stopping = True
                    break
                batch.append(nxt)
            t0 = time.perf_counter()
            try:
                results = await loop.run_in_executor(self._exec, self._write_batch, batch)
            except Exception as exc:  # whole transaction failed (disk full, locked ...)
                log.exception("db batch failed", extra={"stage": "DB_WRITE", "status": "error"})
                for _, _, fut in batch:
                    if not fut.done():
                        fut.set_exception(exc)
                continue
            dt = (time.perf_counter() - t0) * 1000
            pages = sum(1 for k, _, _ in batch if k == "page")
            metrics.observe("db_write_batch_ms", dt)
            if pages:
                metrics.observe("db_write_per_page_ms", dt / pages)
                metrics.inc("db_pages_written", pages)
            log.debug("db batch committed", extra={"stage": "DB_WRITE", "duration_ms": round(dt, 2), "status": "ok",
                                                    "batch_size": len(batch)})
            self.generation += 1
            for (_, _, fut), res in zip(batch, results):
                if fut.done():
                    continue
                if isinstance(res, BaseException):
                    fut.set_exception(res)
                else:
                    fut.set_result(res)
            metrics.gauge("db_queue_depth", self._queue.qsize())

    def _write_batch(self, batch: list) -> list:
        conn = self._conn
        results: list = []
        conn.execute("BEGIN IMMEDIATE")
        try:
            for kind, payload, _ in batch:
                conn.execute("SAVEPOINT item")
                snapshot = dict(self._next)
                try:
                    res = self._write_page(conn, payload) if kind == "page" else payload(conn)
                    conn.execute("RELEASE item")
                    results.append(res)
                except Exception as exc:  # isolate the bad item
                    conn.execute("ROLLBACK TO item")
                    conn.execute("RELEASE item")
                    self._next = snapshot
                    log.exception("db item failed", extra={"stage": "DB_WRITE", "status": "error"})
                    results.append(exc)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return results

    def _alloc(self, table: str, n: int) -> int:
        start = self._next[table]
        self._next[table] = start + n
        return start

    # ---------------------------------------------------------------- page
    def _write_page(self, c, b: dict) -> int:
        a = b.get("analysis")
        page_id = self._alloc("pages", 1)
        job_id, url_id, project_id = b.get("job_id"), b.get("url_id"), b.get("project_id", 1)
        if a is None:  # failed / skipped URL
            c.execute("INSERT INTO pages(id,job_id,url_id,project_id,url,status_code,attempts,error,error_code,duration_ms,timings_json) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (page_id, job_id, url_id, project_id, b["url"], b.get("status_code"), b.get("attempts", 0),
                       b.get("error"), b.get("error_code"), b.get("duration_ms"), _j(b.get("timings", {}))))
        else:
            cnt = a["counts"]
            c.execute(
                "INSERT INTO pages(id,job_id,url_id,project_id,url,status_code,final_url,title,attempts,health_score,error,error_code,"
                "duration_ms,gtm_status,measurement_ids,dl_count,ga_count,issue_count,matched_count,mismatch_count,unmatched_count,"
                "critical_count,ecommerce_count,health_breakdown_json,timings_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (page_id, job_id, url_id, project_id, b["url"], a["status_code"], a["final_url"], a["title"], b.get("attempts", 1),
                 a["health_score"], b.get("error"), b.get("error_code"), b.get("duration_ms"), a["gtm_status"],
                 ",".join(a["measurement_ids"]), cnt["dl_total"], cnt["ga"], cnt["issues"], cnt["matched"], cnt["mismatch"],
                 cnt["unmatched"], cnt["critical"], cnt["ecommerce_events"], _j(a["health_breakdown"]), _j(b.get("timings", {}))))
            self._write_evidence(c, page_id, project_id, a)
        if job_id is not None and url_id is not None:
            state = b.get("state", "COMPLETED" if a is not None and not b.get("error_code") else "FAILED")
            c.execute("UPDATE job_urls SET state=?,attempts=?,error_code=?,error=?,page_id=?,finished_at=CURRENT_TIMESTAMP "
                      "WHERE job_id=? AND url_id=?",
                      (state, b.get("attempts", 0), b.get("error_code"), (b.get("error") or "")[:2000] or None, page_id, job_id, url_id))
            col = {"COMPLETED": "completed_urls", "FAILED": "failed_urls", "SKIPPED": "skipped_urls"}.get(state, "failed_urls")
            c.execute(f"UPDATE crawl_jobs SET processed_urls=processed_urls+1,{col}={col}+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                      (job_id,))
            c.execute("UPDATE urls SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                      ("COMPLETED" if state == "COMPLETED" else state, url_id))
        return page_id

    def _write_evidence(self, c, page_id: int, project_id: int, a: dict) -> None:
        dl, ga, maps = a["dl_events"], a["ga_observations"], a["mappings"]
        dl0 = self._alloc("dl_events", len(dl))
        ga0 = self._alloc("ga_observations", len(ga))
        dl_id = {e["idx"]: dl0 + n for n, e in enumerate(dl)}
        ga_id = {o["idx"]: ga0 + n for n, o in enumerate(ga)}
        c.executemany(
            "INSERT INTO dl_events(id,page_id,event_name,trigger_type,payload_json,timestamp_ms,normalized_event_name,seq,push_source,"
            "trigger_evidence_json,payload_truncated,is_lifecycle) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [(dl_id[e["idx"]], page_id, e["event_name"], e["trigger_type"], _j(e["payload"]), e["timestamp_ms"],
              e["normalized_event_name"], e["seq"], e["push_source"], _j(e["trigger_evidence"]),
              int(e["truncated"] or e["flatten_truncated"]), int(e["is_lifecycle"])) for e in dl])
        c.executemany(
            "INSERT INTO ga_observations(id,page_id,measurement_id,event_name,request_url,params_json,timestamp_ms,normalized_event_name,"
            "request_method,request_type,response_status,duplicate_count,trigger_type,trigger_evidence_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(ga_id[o["idx"]], page_id, o.get("measurement_id"), o.get("event_name"), o["request_url"], _j(o["params"]), o["timestamp_ms"],
              o["normalized_event_name"], o.get("request_method"), o.get("request_type"), o.get("response_status"),
              o.get("duplicate_count", 0), o.get("trigger_type"), _j(o.get("trigger_evidence"))) for o in ga])
        params = [(page_id, "dataLayer", dl_id[e["idx"]], e["event_name"], k, _j(v), t) for e in dl for k, v, t in e["param_rows"]]
        params += [(page_id, "ga", ga_id[o["idx"]], o.get("event_name") or "", k, _j(v), t) for o in ga for k, v, t in o["param_rows"]]
        c.executemany("INSERT INTO event_parameters(page_id,source,event_id,event_name,parameter_name,parameter_value_json,value_type) "
                      "VALUES(?,?,?,?,?,?,?)", params)

        m0 = self._alloc("event_mappings", len(maps))
        c.executemany(
            "INSERT INTO event_mappings(id,page_id,dl_event_id,ga_observation_id,dl_event_name,ga_event_name,status,confidence,reason,"
            "trigger_type,time_delta_ms,parameter_diff_json,direction,measurement_id,normalized_event_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(m0 + n, page_id, dl_id.get(m["dl_idx"]), ga_id.get(m["ga_idx"]), m["dl_event_name"], m["ga_event_name"], m["status"],
              m["confidence"], m["reason"], m["trigger_type"], m["time_delta_ms"], _j(m["parameter_diff"]), m["direction"],
              m["measurement_id"], event_key(m["dl_event_name"] or m["ga_event_name"]))
             for n, m in enumerate(maps)])
        c.executemany(
            "INSERT INTO parameter_comparisons(page_id,mapping_id,event_name,parameter_name,dl_path,ga_path,dl_value_json,ga_value_json,"
            "dl_type,ga_type,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(page_id, m0 + n, m["dl_event_name"], r["name"], r["dl_path"], r["ga_path"], _j(r["data_layer"]), _j(r["ga"]),
              r["dl_type"], r["ga_type"], r["status"]) for n, m in enumerate(maps) for r in m["parameters"]])

        inter = a["interactions"]
        probes = [p for p in a["probes"] if p.get("decision") != "CLICKED"]
        clicked = {p.get("probe_id"): p for p in a["probes"] if p.get("decision") == "CLICKED"}
        i0 = self._alloc("interactions", len(inter) + len(probes))
        rows = []
        for n, i in enumerate(inter):
            p = clicked.get(i.get("probe_id"))
            rows.append((i0 + n, page_id, i.get("type"), (p or {}).get("selector") or i.get("id") or i.get("tag"), i.get("text", ""),
                         _j({**i, **({"probe": p} if p else {})}), i.get("timestamp_ms"), "CLICKED" if p else None, None,
                         (p or {}).get("category"), i.get("seq")))
        for n, p in enumerate(probes):
            rows.append((i0 + len(inter) + n, page_id, "probe", p.get("selector"), p.get("text", ""), _j(p), p.get("timestamp_ms"),
                         p.get("decision"), p.get("reason"), p.get("category"), None))
        c.executemany("INSERT INTO interactions(id,page_id,interaction_type,selector,label,metadata_json,timestamp_ms,probe_status,"
                      "probe_reason,category,seq) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)

        ref = {"dl": dl_id, "ga": ga_id, "mapping": {n: m0 + n for n in range(len(maps))},
               "interaction": {n: i0 + n for n in range(len(inter))}}

        def resolve(rel):
            out = []
            for r in rel or []:
                if r.get("kind") in ref and r.get("idx") is not None:
                    out.append({"kind": r["kind"], "id": ref[r["kind"]].get(r["idx"])})
                else:
                    out.append(r)
            return out
        c.executemany(
            "INSERT INTO event_timelines(page_id,event_type,event_name,source,timestamp_ms,payload_json,ref_kind,ref_id,related_json,seq) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(page_id, t["event_type"], t["event_name"], t["source"], t["timestamp_ms"], _j(t["payload"]), t["ref_kind"],
              ref.get(t["ref_kind"], {}).get(t["ref_idx"]) if t["ref_kind"] else None, _j(resolve(t["related"])), t["seq"])
             for t in a["timeline"]])
        c.executemany(
            "INSERT OR IGNORE INTO issues(page_id,severity,issue_code,title,description,evidence_json,project_id,event_name,parameter,"
            "fingerprint,occurrences) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(page_id, i["severity"], i["issue_code"], i["title"], i["description"], _j(i["evidence"]), project_id, i.get("event_name"),
              i.get("parameter"), i["fingerprint"], i["occurrences"]) for i in a["issues"]])
        c.executemany("INSERT OR IGNORE INTO tech_signals(page_id,signal_type,signal_value,evidence) VALUES(?,?,?,?)",
                      [(page_id, t, v, e) for t, v, e in a["signals"]])
        c.executemany("INSERT INTO ecommerce_checks(page_id,dl_event_id,event_name,status,finding_count,findings_json) VALUES(?,?,?,?,?,?)",
                      [(page_id, dl_id.get(r["dl_idx"]), r["event_name"], r["status"], len(r["findings"]), _j(r["findings"]))
                       for r in a["ecommerce"]])


writer = DBWriter()
