"""Page detail, one endpoint per tab (US-24) so each section loads independently."""
import json

from fastapi import APIRouter, Depends, HTTPException

from .. import db as dbmod
from .common import Page, Where, paged

router = APIRouter()


async def _exists(c, page_id: int) -> None:
    if not await (await c.execute("SELECT 1 FROM pages WHERE id=?", (page_id,))).fetchone():
        raise HTTPException(404, "page not found")


@router.get("/{page_id}/overview")
async def overview(page_id: int):
    async with dbmod.read_db() as c:
        p = await (await c.execute("SELECT * FROM pages WHERE id=?", (page_id,))).fetchone()
        if not p:
            raise HTTPException(404, "page not found")
        d = dict(p)
        d["health_breakdown"] = json.loads(d.pop("health_breakdown_json") or "null")
        d["timings"] = json.loads(d.pop("timings_json") or "{}")
        signals = [dict(r) for r in await (await c.execute("SELECT signal_type, signal_value, evidence FROM tech_signals WHERE page_id=? ORDER BY id", (page_id,))).fetchall()]
        sev = {r[0]: r[1] for r in await (await c.execute("SELECT severity, COUNT(*) FROM issues WHERE page_id=? GROUP BY severity", (page_id,))).fetchall()}
        statuses = {r[0]: r[1] for r in await (await c.execute(
            "SELECT status||':'||direction, COUNT(*) FROM event_mappings WHERE page_id=? GROUP BY status, direction", (page_id,))).fetchall()}
        inter = (await (await c.execute("SELECT COUNT(*) FROM interactions WHERE page_id=?", (page_id,))).fetchone())[0]
    return {"page": d, "signals": signals, "issues_by_severity": sev, "mapping_statuses": statuses, "interaction_count": inter}


def _section(table: str, cols: str = "*", order: str = "ORDER BY id", filters: dict | None = None):
    async def handler(page_id: int, page: Page = Depends(), status: str | None = None, event_name: str | None = None,
                      severity: str | None = None, source: str | None = None, event_type: str | None = None):
        w = Where().eq("page_id", page_id)
        allowed = filters or {}
        for name, val in (("status", status), ("event_name", event_name), ("severity", severity), ("source", source),
                          ("event_type", event_type)):
            if val and name in allowed:
                w.in_(allowed[name], val)
        async with dbmod.read_db() as c:
            await _exists(c, page_id)
            return await paged(c, cols, table, w, order, page)
    return handler


router.get("/{page_id}/datalayer")(_section("dl_events", filters={"event_name": "event_name"}))
router.get("/{page_id}/ga")(_section("ga_observations", filters={"event_name": "event_name"}))
router.get("/{page_id}/mappings")(_section("event_mappings", filters={"status": "status"}))
router.get("/{page_id}/parameters")(_section("parameter_comparisons", filters={"status": "status", "event_name": "event_name"},
                                             order="ORDER BY mapping_id, CASE status WHEN 'VALUE_MISMATCH' THEN 0 WHEN 'TYPE_MISMATCH' THEN 1 "
                                                   "WHEN 'MISSING_IN_GA' THEN 2 WHEN 'MISSING_IN_DATA_LAYER' THEN 3 ELSE 4 END, id"))
router.get("/{page_id}/raw-parameters")(_section("event_parameters", filters={"source": "source", "event_name": "event_name"}))
router.get("/{page_id}/timeline")(_section("event_timelines", order="ORDER BY timestamp_ms, seq, id", filters={"event_type": "event_type"}))
router.get("/{page_id}/interactions")(_section("interactions", filters={"status": "probe_status"}))
router.get("/{page_id}/issues")(_section("issues", order="ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' "
                                                         "THEN 2 WHEN 'LOW' THEN 3 ELSE 4 END, id", filters={"severity": "severity"}))
router.get("/{page_id}/ecommerce")(_section("ecommerce_checks", filters={"status": "status", "event_name": "event_name"}))
