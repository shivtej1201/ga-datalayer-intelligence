from fastapi import APIRouter
from fastapi.responses import StreamingResponse
import csv,io
from ..db import db
router=APIRouter()
@router.get("/summary")
async def summary():
 async with db() as c:
  qs={"urls":"SELECT COUNT(*) c FROM urls","pages":"SELECT COUNT(*) c FROM pages","dl_events":"SELECT COUNT(*) c FROM dl_events","ga_observations":"SELECT COUNT(*) c FROM ga_observations","matched":"SELECT COUNT(*) c FROM event_mappings WHERE status='MATCHED'","unmatched":"SELECT COUNT(*) c FROM event_mappings WHERE status='UNMATCHED'","mismatch":"SELECT COUNT(*) c FROM event_mappings WHERE status='PARAMETER_MISMATCH'","issues":"SELECT COUNT(*) c FROM issues","high_issues":"SELECT COUNT(*) c FROM issues WHERE severity='HIGH'"}; out={}
  for k,q in qs.items():out[k]=(await (await c.execute(q)).fetchone())["c"]
  out["avg_health"]=round((await (await c.execute("SELECT COALESCE(AVG(health_score),0) v FROM pages")).fetchone())["v"],1); return out
@router.get("/mappings")
async def mappings(limit:int=200):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT em.*,p.url FROM event_mappings em JOIN pages p ON p.id=em.page_id ORDER BY em.id DESC LIMIT ?",(limit,))).fetchall()]}
@router.get("/pages")
async def pages(limit:int=100):
 async with db() as c:return {"items":[dict(r) for r in await (await c.execute("SELECT p.*, (SELECT COUNT(*) FROM dl_events d WHERE d.page_id=p.id) dl_count,(SELECT COUNT(*) FROM ga_observations g WHERE g.page_id=p.id) ga_count,(SELECT COUNT(*) FROM issues i WHERE i.page_id=p.id) issue_count FROM pages p ORDER BY p.id DESC LIMIT ?",(limit,))).fetchall()]}
@router.get("/page/{page_id}")
async def page_detail(page_id:int):
 async with db() as c:
  page=await (await c.execute("SELECT * FROM pages WHERE id=?",(page_id,))).fetchone()
  if not page:return {"error":"not_found"}
  async def allq(q):return [dict(r) for r in await (await c.execute(q,(page_id,))).fetchall()]
  dl=await allq("SELECT * FROM dl_events WHERE page_id=? ORDER BY id"); ga=await allq("SELECT * FROM ga_observations WHERE page_id=? ORDER BY id"); maps=await allq("SELECT * FROM event_mappings WHERE page_id=? ORDER BY id"); issues=await allq("SELECT * FROM issues WHERE page_id=? ORDER BY id"); signals=await allq("SELECT * FROM tech_signals WHERE page_id=? ORDER BY id"); timeline=await allq("SELECT * FROM event_timelines WHERE page_id=? ORDER BY timestamp_ms,id")
  return {"page":dict(page),"data_layer":dl,"ga":ga,"mappings":maps,"issues":issues,"signals":signals,"timeline":timeline}

def export_rows(kind):
 return kind
@router.get("/export/{kind}.csv")
async def export_csv(kind:str):
 queries={"pages":"SELECT p.*, (SELECT COUNT(*) FROM dl_events d WHERE d.page_id=p.id) dl_count,(SELECT COUNT(*) FROM ga_observations g WHERE g.page_id=p.id) ga_count,(SELECT COUNT(*) FROM issues i WHERE i.page_id=p.id) issue_count FROM pages p ORDER BY p.id","mappings":"SELECT em.*,p.url FROM event_mappings em JOIN pages p ON p.id=em.page_id ORDER BY em.id","issues":"SELECT i.*,p.url FROM issues i JOIN pages p ON p.id=i.page_id ORDER BY i.id"}
 if kind not in queries:return {"error":"unsupported_export"}
 async with db() as c:
  rows=[dict(r) for r in await (await c.execute(queries[kind])).fetchall()]
 buf=io.StringIO(); w=csv.DictWriter(buf,fieldnames=list(rows[0].keys()) if rows else ["empty"]); w.writeheader(); w.writerows(rows); buf.seek(0)
 return StreamingResponse(iter([buf.getvalue()]),media_type="text/csv",headers={"Content-Disposition":f"attachment; filename={kind}.csv"})
