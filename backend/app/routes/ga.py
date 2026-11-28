import asyncio

from fastapi import APIRouter, Depends

from .. import db as dbmod
from ..ga_adapter import GA4Adapter
from .common import Page, Where, paged

router = APIRouter()


@router.get("/status")
async def status():
    # Only a boolean is exposed: credentials and property details never leave the server (US-37).
    return {"configured": GA4Adapter().configured()}


@router.post("/sync")
async def sync():
    adapter = GA4Adapter()
    data = await asyncio.to_thread(adapter.fetch_event_inventory)  # blocking Google client off the event loop
    async with dbmod.db() as c:
        await c.execute("DELETE FROM ga_inventory")
        await c.executemany("INSERT INTO ga_inventory(event_name,event_count,parameter_json) VALUES(?,?,?)",
                            [(x["event_name"], x["event_count"], x["parameter_json"]) for x in data])
        await c.commit()
    return {"ok": True, "count": len(data), "configured": adapter.configured()}


@router.get("/inventory")
async def inventory(page: Page = Depends(), limit: int = 200):
    page.limit = min(limit, 1000)
    async with dbmod.read_db() as c:
        return await paged(c, "*", "ga_inventory", Where(), "ORDER BY event_count DESC", page)
