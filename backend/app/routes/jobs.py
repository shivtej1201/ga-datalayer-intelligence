import asyncio
from fastapi import APIRouter
from ..db import db
from ..schemas import JobCreate
from ..crawler import run_job
from ..config import settings
router=APIRouter()
@router.post("")
async def create_job(body:JobCreate):
 async with db() as conn:
  if body.url_ids: rows=await (await conn.execute(f"SELECT id,url FROM urls WHERE id IN ({','.join('?'*len(body.url_ids))})",body.url_ids)).fetchall()
  else: rows=await (await conn.execute("SELECT id,url FROM urls WHERE status IN ('PENDING','FAILED') ORDER BY id")).fetchall()
  cur=await conn.execute("INSERT INTO crawl_jobs(total_urls) VALUES(?)",(len(rows),)); job_id=cur.lastrowid
  await conn.executemany("UPDATE urls SET status='QUEUED',updated_at=CURRENT_TIMESTAMP WHERE id=?",[(r["id"],) for r in rows]); await conn.commit()
 asyncio.create_task(run_job(job_id,[r["id"] for r in rows],settings.crawl_concurrency)); return {"id":job_id,"status":"QUEUED","total_urls":len(rows)}
@router.get("")
async def jobs(limit:int=20):
 async with db() as conn: return {"items":[dict(r) for r in await (await conn.execute("SELECT * FROM crawl_jobs ORDER BY id DESC LIMIT ?",(limit,))).fetchall()]}
@router.get("/{job_id}")
async def get_job(job_id:int):
 async with db() as conn:
  r=await (await conn.execute("SELECT * FROM crawl_jobs WHERE id=?",(job_id,))).fetchone(); return dict(r) if r else {"error":"job not found"}
