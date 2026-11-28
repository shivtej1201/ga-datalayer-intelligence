from fastapi import APIRouter, Depends, Query

from .. import db as dbmod
from .common import Page, Where, paged

router = APIRouter()


@router.get("/data-layer")
async def data_layer(page: Page = Depends(), limit: int = Query(300, ge=1, le=1000), job_id: int | None = None,
                     event_name: str | None = None, trigger_type: str | None = None):
    page.limit = limit
    w = Where().eq("p.job_id", job_id).in_("d.event_name", event_name).in_("d.trigger_type", trigger_type)
    async with dbmod.read_db() as c:
        return await paged(c, "d.*, p.url", "dl_events d JOIN pages p ON p.id=d.page_id", w, "ORDER BY d.id DESC", page)


@router.get("/ga-observations")
async def ga_observations(page: Page = Depends(), limit: int = Query(300, ge=1, le=1000), job_id: int | None = None,
                          event_name: str | None = None, measurement_id: str | None = None):
    page.limit = limit
    w = Where().eq("p.job_id", job_id).in_("g.event_name", event_name).in_("g.measurement_id", measurement_id)
    async with dbmod.read_db() as c:
        return await paged(c, "g.*, p.url", "ga_observations g JOIN pages p ON p.id=g.page_id", w, "ORDER BY g.id DESC", page)


async def _by_page(table: str, page_id: int, order: str):
    async with dbmod.read_db() as c:
        return {"items": [dict(r) for r in await (await c.execute(f"SELECT * FROM {table} WHERE page_id=? {order} LIMIT 5000",
                                                                    (page_id,))).fetchall()]}


@router.get("/timeline/{page_id}")
async def timeline(page_id: int):
    return await _by_page("event_timelines", page_id, "ORDER BY timestamp_ms, seq, id")


@router.get("/issues/{page_id}")
async def issues(page_id: int):
    return await _by_page("issues", page_id, "ORDER BY id DESC")


@router.get("/parameters/{page_id}")
async def parameters(page_id: int):
    return await _by_page("event_parameters", page_id, "ORDER BY id")


@router.get("/comparisons/{page_id}")
async def comparisons(page_id: int):
    return await _by_page("parameter_comparisons", page_id, "ORDER BY mapping_id, id")
