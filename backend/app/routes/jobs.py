import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from .. import db as dbmod
from ..jobs_runtime import TERMINAL, manager
from ..schemas import JobCreate
from .common import Page, Where, order_clause, paged

router = APIRouter()


async def _job(job_id: int) -> dict | None:
    async with dbmod.read_db() as c:
        r = await (await c.execute("SELECT * FROM crawl_jobs WHERE id=?", (job_id,))).fetchone()
        if not r:
            return None
        d = dict(r)
        d["url_states"] = {row[0]: row[1] for row in await (await c.execute(
            "SELECT state, COUNT(*) FROM job_urls WHERE job_id=? GROUP BY state", (job_id,))).fetchall()}
    d["progress"] = round(d["processed_urls"] / d["total_urls"], 4) if d.get("total_urls") else 0.0
    d["live"] = manager.live_state(job_id)
    return d


@router.post("")
async def create_job(body: JobCreate | None = None, project_id: int | None = Query(None)):
    body = body or JobCreate()
    try:
        return await manager.create(project_id or body.project_id, body.url_ids or None)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.get("")
async def jobs(page: Page = Depends(), project_id: int | None = None, status: str | None = None, sort: str | None = None,
               limit: int = Query(20, ge=1, le=1000)):
    page.limit = limit
    w = Where().eq("project_id", project_id).in_("status", status)
    async with dbmod.read_db() as c:
        return await paged(c, "*", "crawl_jobs", w, order_clause(sort, {"id": "id", "status": "status", "created_at": "created_at"}, "id DESC"), page)


@router.get("/{job_id}")
async def get_job(job_id: int):
    d = await _job(job_id)
    return d if d else {"error": "job not found"}


@router.get("/{job_id}/urls")
async def job_urls(job_id: int, page: Page = Depends(), state: str | None = None, error_code: str | None = None):
    w = Where().eq("ju.job_id", job_id).in_("ju.state", state).in_("ju.error_code", error_code)
    async with dbmod.read_db() as c:
        return await paged(c, "ju.*, u.url, u.original_url", "job_urls ju JOIN urls u ON u.id=ju.url_id", w, "ORDER BY ju.url_id", page)


async def _control(fn, job_id: int, *args):
    try:
        status = await fn(job_id, *args)
    except KeyError:
        raise HTTPException(404, "job not found or not running")
    return {"id": job_id, "status": status}


@router.post("/{job_id}/pause")
async def pause(job_id: int):
    return await _control(manager.pause, job_id)


@router.post("/{job_id}/resume")
async def resume(job_id: int, include_failed: bool = False):
    return await _control(manager.resume, job_id, include_failed)


@router.post("/{job_id}/cancel")
async def cancel(job_id: int):
    return await _control(manager.cancel, job_id)


@router.get("/{job_id}/events")
async def job_events(job_id: int, request: Request, interval_ms: int = Query(1000, ge=250, le=10000)):
    """Server-Sent Events stream of job status + live metrics (US-32)."""
    from ..metrics import metrics

    async def gen():
        last = None
        while True:
            if await request.is_disconnected():
                return
            d = await _job(job_id)
            if d is None:
                yield "event: error\ndata: {\"error\":\"job not found\"}\n\n"
                return
            snap = metrics.snapshot()
            d["metrics"] = {"urls_per_sec": snap["urls_per_sec"], "url_duration_ms": snap["url_duration_ms"],
                            "resources": snap["resources"], "browser": snap["browser"], "error_rate": snap["error_rate"]}
            payload = json.dumps(d, default=str)
            if payload != last:
                yield f"event: status\ndata: {payload}\n\n"
                last = payload
            else:
                yield ": keep-alive\n\n"
            if d["status"] in TERMINAL and not d["live"]["in_memory"]:
                yield f"event: done\ndata: {json.dumps({'status': d['status']})}\n\n"
                return
            await asyncio.sleep(interval_ms / 1000)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
