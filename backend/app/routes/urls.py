import csv,io
from fastapi import APIRouter,UploadFile,File
from ..db import db
from ..schemas import URLCreate,URLBulkCreate
router=APIRouter()
@router.post("")
async def add_url(body:URLCreate):
 async with db() as conn: await conn.execute("INSERT OR IGNORE INTO urls(url) VALUES(?)",(str(body.url),)); await conn.commit()
 return {"ok":True}
@router.post("/bulk")
async def add_bulk(body:URLBulkCreate):
 vals=[(str(u),) for u in body.urls]
 async with db() as conn: await conn.executemany("INSERT OR IGNORE INTO urls(url) VALUES(?)",vals); await conn.commit()
 return {"ok":True,"count":len(vals)}
@router.post("/csv")
async def import_csv(file:UploadFile=File(...)):
 text=(await file.read()).decode("utf-8-sig"); reader=csv.DictReader(io.StringIO(text)); vals=[]
 for row in reader:
  u=(row.get("url") or row.get("URL") or "").strip()
  if u: vals.append((u,))
 async with db() as conn: await conn.executemany("INSERT OR IGNORE INTO urls(url) VALUES(?)",vals); await conn.commit()
 return {"ok":True,"count":len(vals)}
@router.get("")
async def list_urls(limit:int=100):
 async with db() as conn:return {"items":[dict(r) for r in await (await conn.execute("SELECT * FROM urls ORDER BY id DESC LIMIT ?",(limit,))).fetchall()]}
