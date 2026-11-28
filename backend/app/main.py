from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from .db import init_db
from .config import settings
from .routes import urls,jobs,events,audit,ga
@asynccontextmanager
async def lifespan(app:FastAPI): await init_db(); yield
app=FastAPI(title="GA Data Layer Intelligence",version="0.5.0",lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=[x.strip() for x in settings.cors_origins.split(',') if x.strip()],allow_credentials=True,allow_methods=["*"],allow_headers=["*"])
app.include_router(urls.router,prefix="/api/urls",tags=["urls"]); app.include_router(jobs.router,prefix="/api/jobs",tags=["jobs"]); app.include_router(events.router,prefix="/api/events",tags=["events"]); app.include_router(audit.router,prefix="/api/audit",tags=["audit"]); app.include_router(ga.router,prefix="/api/ga",tags=["ga"])
@app.get("/health")
async def health(): return {"status":"ok","service":"ga-datalayer-intelligence","version":"0.5.0"}
