import asyncio
import io
import json
import shutil
import tempfile

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from .. import db as dbmod
from ..config import settings
from ..ingest import ImportRejected, ImportStats, CountingReader, iter_csv_urls, prepare, run_import, validate_upload
from ..schemas import URLBulkCreate, URLCreate
from .common import Page, Where, order_clause, paged

router = APIRouter()


async def _allowed(project_id: int) -> list[str]:
    async with dbmod.read_db() as c:
        row = await (await c.execute("SELECT allowed_domains_json FROM projects WHERE id=?", (project_id,))).fetchone()
    if row is None:
        raise HTTPException(404, "project not found")
    return json.loads(row[0] or "[]")


def _import_list(project_id: int, raws: list[str], allowed: list[str]) -> dict:
    stats = ImportStats()

    def rows():
        for i, u in enumerate(raws, 1):
            if not u or not u.strip():
                stats.blank += 1
                continue
            stats.total_rows += 1
            yield i, u
    conn = dbmod.connect_sync()
    try:
        run_import(conn, project_id, prepare(rows(), stats, allowed), stats)
    finally:
        conn.close()
    return stats.as_dict()


@router.post("")
async def add_url(body: URLCreate, project_id: int = Query(1)):
    allowed = await _allowed(project_id)
    report = await asyncio.to_thread(_import_list, project_id, [str(body.url)], allowed)
    if report["invalid_urls"]:
        raise HTTPException(422, {"error": "invalid_url", **report})
    return {"ok": True, **report}


@router.post("/bulk")
async def add_bulk(body: URLBulkCreate, project_id: int = Query(1)):
    allowed = await _allowed(project_id)
    report = await asyncio.to_thread(_import_list, project_id, [str(u) for u in body.urls], allowed)
    return {"ok": True, "count": report["accepted_urls"] + report["duplicates"], **report}


def _csv_worker(project_id: int, fileobj, allowed: list[str], import_id: int, total_bytes: int) -> dict:
    stats = ImportStats()
    conn = dbmod.connect_sync()
    try:
        fileobj.seek(0)
        counter = CountingReader(fileobj, settings.max_csv_bytes)
        text = io.TextIOWrapper(io.BufferedReader(counter, 1 << 16), encoding="utf-8-sig", errors="replace", newline="")
        rows = prepare(iter_csv_urls(text, stats), stats, allowed)
        run_import(conn, project_id, rows, stats, import_id, progress=lambda: counter.count)
        return {"import_id": import_id, "status": "COMPLETED", **stats.as_dict()}
    except ImportRejected as exc:
        conn.execute("UPDATE url_imports SET status='FAILED',error=?,finished_at=CURRENT_TIMESTAMP WHERE id=?", (str(exc), import_id))
        return {"import_id": import_id, "status": "FAILED", "error": str(exc), **stats.as_dict()}
    except Exception as exc:  # never leave an import stuck in RUNNING
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute("UPDATE url_imports SET status='FAILED',error=?,finished_at=CURRENT_TIMESTAMP WHERE id=?",
                     (f"internal error: {type(exc).__name__}", import_id))
        return {"import_id": import_id, "status": "FAILED", "error": "internal error", **stats.as_dict()}
    finally:
        conn.close()
        if fileobj is not None and getattr(fileobj, "_owned_copy", False):
            fileobj.close()


@router.post("/csv")
async def import_csv(file: UploadFile = File(...), project_id: int = Query(1),
                     background: bool = Query(False, alias="async")):
    allowed = await _allowed(project_id)
    head = await file.read(8192)
    try:
        validate_upload(file.filename, file.content_type, head)
    except ImportRejected as exc:
        raise HTTPException(415, str(exc))
    size = file.size or 0
    if size > settings.max_csv_bytes:
        raise HTTPException(413, f"file exceeds the {settings.max_csv_bytes // 2**20} MB limit")

    def create(c):
        cur = c.execute("INSERT INTO url_imports(project_id,filename,bytes_total) VALUES(?,?,?)", (project_id, file.filename, size))
        return cur.lastrowid
    conn = dbmod.connect_sync()
    try:
        import_id = create(conn)
    finally:
        conn.close()
    src = file.file
    if background:
        # The request (and its UploadFile) is closed as soon as we return: hand the task its own copy.
        src = tempfile.SpooledTemporaryFile(max_size=8 * 2**20)
        file.file.seek(0)
        await asyncio.to_thread(shutil.copyfileobj, file.file, src, 1 << 20)
        src._owned_copy = True
    job = asyncio.to_thread(_csv_worker, project_id, src, allowed, import_id, size)
    if background:
        task = asyncio.create_task(job)
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
        return {"ok": True, "import_id": import_id, "status": "RUNNING", "bytes_total": size}
    result = await job
    if result["status"] == "FAILED":
        raise HTTPException(422, result)
    # v0.5 returned {"ok", "count"}; keep those keys.
    return {"ok": True, "count": result["accepted_urls"] + result["duplicates"], **result}


_BACKGROUND: set = set()


@router.get("/imports/{import_id}")
async def import_status(import_id: int):
    async with dbmod.read_db() as c:
        r = await (await c.execute("SELECT * FROM url_imports WHERE id=?", (import_id,))).fetchone()
    if not r:
        raise HTTPException(404, "import not found")
    d = dict(r)
    d["errors"] = json.loads(d.pop("errors_json") or "[]")
    d["progress"] = round(d["bytes_read"] / d["bytes_total"], 3) if d.get("bytes_total") else None
    return d


@router.get("")
async def list_urls(page: Page = Depends(), project_id: int | None = None, status: str | None = None, q: str | None = None,
                    sort: str | None = None):
    w = Where().eq("project_id", project_id).in_("status", status).like(["url"], q)
    order = order_clause(sort, {"id": "id", "url": "url", "status": "status", "updated_at": "updated_at"}, "id DESC")
    async with dbmod.read_db() as c:
        return await paged(c, "*", "urls", w, order, page)
