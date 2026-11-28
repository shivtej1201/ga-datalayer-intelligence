import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db as dbmod
from .. import ga_config
from ..config import settings
from ..ga_adapter import GA4Adapter
from .common import Page, Where, paged

router = APIRouter()


class GAConfigBody(BaseModel):
    """Partial update: omitted fields keep their saved value."""
    property_id: str | None = Field(default=None, max_length=40)
    credentials_json: str | None = Field(default=None, max_length=20000)
    measurement_id: str | None = Field(default=None, max_length=20)     # "" clears it
    api_secret: str | None = Field(default=None, max_length=120)
    clear_api_secret: bool = False


def _local_only(request: Request) -> None:
    """The app has no login yet, so keys may only be changed from the machine running the API."""
    host = request.client.host if request.client else ""
    if not settings.allow_remote_config and host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "GA keys can only be changed from the machine running the API "
                                 "(set ALLOW_REMOTE_CONFIG=true behind an authenticated proxy to override).")


@router.get("/status")
async def status():
    # Only a boolean: credentials and property details never leave the server via this endpoint (US-37).
    return {"configured": GA4Adapter().configured()}


@router.get("/config")
async def get_config():
    return ga_config.public_view(ga_config.load())


@router.put("/config")
async def put_config(body: GAConfigBody, request: Request):
    _local_only(request)
    try:
        cfg = await asyncio.to_thread(ga_config.save, body.property_id, body.credentials_json, body.measurement_id,
                                      body.api_secret, body.clear_api_secret)
    except ga_config.GAConfigError as exc:
        raise HTTPException(422, str(exc))
    return ga_config.public_view(cfg)


@router.delete("/config")
async def delete_config(request: Request):
    _local_only(request)
    return ga_config.public_view(await asyncio.to_thread(ga_config.clear))


@router.post("/test")
async def test_connection(request: Request):
    _local_only(request)
    adapter = GA4Adapter()
    try:
        return await asyncio.wait_for(asyncio.to_thread(adapter.test_connection), 45)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "Timed out talking to the Google Analytics Data API."}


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
