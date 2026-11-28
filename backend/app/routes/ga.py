from fastapi import APIRouter
from ..db import db
from ..ga_adapter import GA4Adapter
router=APIRouter()
@router.get("/status")
async def status(): return {"configured":GA4Adapter().configured()}
@router.post("/sync")
async def sync():
 adapter=GA4Adapter(); data=adapter.fetch_event_inventory()
 async with db() as c:
  await c.execute("DELETE FROM ga_inventory"); await c.executemany("INSERT INTO ga_inventory(event_name,event_count,parameter_json) VALUES(?,?,?)",[(x["event_name"],x["event_count"],x["parameter_json"]) for x in data]); await c.commit()
 return {"ok":True,"count":len(data),"configured":adapter.configured()}
@router.get("/inventory")
async def inventory(limit:int=200):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT * FROM ga_inventory ORDER BY event_count DESC LIMIT ?",(limit,))).fetchall()]}
