import json

from fastapi import APIRouter, HTTPException

from .. import db as dbmod
from ..config import settings
from ..jobs_runtime import manager
from ..metrics import metrics
from ..schemas import ProjectCreate, ProjectUpdate
from ..security import TargetBlocked, check_static

router = APIRouter()

# Only operational, non-secret settings are ever exposed (US-37).
PUBLIC_SETTINGS = ("crawl_concurrency", "adaptive_concurrency", "min_concurrency", "max_concurrency", "browser_count",
                   "crawl_timeout_ms", "load_timeout_ms", "observe_min_ms", "observe_quiet_ms", "observe_max_ms",
                   "interaction_timeout_ms", "url_deadline_ms", "crawl_retries", "block_images", "block_fonts", "block_media",
                   "block_ads", "probe_enabled", "max_probes", "max_payload_bytes", "redact_sensitive_values",
                   "allow_private_targets", "url_trailing_slash", "correlation_window_ms")


@router.get("/metrics")
async def get_metrics():
    snap = metrics.snapshot()
    snap["concurrency"] = manager.limiter.state() if manager.limiter else None
    snap["pool"] = manager.pool.status()
    snap["running_jobs"] = list(manager.runners)
    from ..writer import writer
    snap["db"]["generation"] = writer.generation
    return snap


@router.get("/config")
async def public_config():
    return {k: getattr(settings, k) for k in PUBLIC_SETTINGS}


@router.get("/projects")
async def projects():
    async with dbmod.read_db() as c:
        rows = [dict(r) for r in await (await c.execute("SELECT * FROM projects ORDER BY id")).fetchall()]
    for r in rows:
        r["allowed_domains"] = json.loads(r.pop("allowed_domains_json") or "[]")
        r.pop("settings_json", None)
    return {"items": rows}


def _clean_domains(domains: list[str]) -> list[str]:
    out = []
    for d in domains:
        d = d.strip().lower()
        if not d:
            continue
        try:
            check_static(f"https://{d.lstrip('*.')}/", None, allow_private=True)
        except TargetBlocked as exc:
            raise HTTPException(422, f"invalid domain '{d}': {exc}")
        out.append(d)
    return out


@router.post("/projects")
async def create_project(body: ProjectCreate):
    domains = _clean_domains(body.allowed_domains)
    async with dbmod.db() as c:
        try:
            cur = await c.execute("INSERT INTO projects(name, allowed_domains_json) VALUES(?,?)", (body.name, json.dumps(domains)))
        except Exception:
            raise HTTPException(409, "project name already exists")
        await c.commit()
        return {"id": cur.lastrowid, "name": body.name, "allowed_domains": domains}


@router.patch("/projects/{project_id}")
async def update_project(project_id: int, body: ProjectUpdate):
    async with dbmod.db() as c:
        if body.allowed_domains is not None:
            await c.execute("UPDATE projects SET allowed_domains_json=? WHERE id=?", (json.dumps(_clean_domains(body.allowed_domains)), project_id))
        if body.name:
            await c.execute("UPDATE projects SET name=? WHERE id=?", (body.name, project_id))
        await c.commit()
    return {"ok": True}
