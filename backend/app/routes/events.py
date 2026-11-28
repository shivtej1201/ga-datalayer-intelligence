from fastapi import APIRouter
from ..db import db
router=APIRouter()
@router.get("/data-layer")
async def data_layer(limit:int=300):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT d.*,p.url FROM dl_events d JOIN pages p ON p.id=d.page_id ORDER BY d.id DESC LIMIT ?",(limit,))).fetchall()]}
@router.get("/ga-observations")
async def ga_observations(limit:int=300):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT g.*,p.url FROM ga_observations g JOIN pages p ON p.id=g.page_id ORDER BY g.id DESC LIMIT ?",(limit,))).fetchall()]}
@router.get("/timeline/{page_id}")
async def timeline(page_id:int):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT * FROM event_timelines WHERE page_id=? ORDER BY timestamp_ms,id",(page_id,))).fetchall()]}
@router.get("/issues/{page_id}")
async def issues(page_id:int):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT * FROM issues WHERE page_id=? ORDER BY id DESC",(page_id,))).fetchall()]}
@router.get("/parameters/{page_id}")
async def parameters(page_id:int):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT * FROM event_parameters WHERE page_id=? ORDER BY id",(page_id,))).fetchall()]}
