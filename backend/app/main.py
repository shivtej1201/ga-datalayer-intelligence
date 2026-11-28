import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import settings
from .db import init_db
from .jobs_runtime import manager
from .observability import setup_logging
from .routes import audit, events, ga, jobs, pages, system, urls

VERSION = "0.6.0"
log = logging.getLogger("ga.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging(settings.log_level, settings.log_json)
    await init_db()
    await manager.start()
    try:
        yield
    finally:
        await manager.stop()  # closes every context/browser and the Playwright driver


app = FastAPI(title="GA Data Layer Intelligence", version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in settings.cors_origins.split(",") if x.strip()],
                   allow_credentials=True, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["*"])


@app.middleware("http")
async def timeout_and_headers(request: Request, call_next):
    """Per-request API timeout (US-29) + conservative security headers."""
    try:
        response = await asyncio.wait_for(call_next(request), settings.api_timeout_ms / 1000)
    except asyncio.TimeoutError:
        return JSONResponse({"error": "timeout", "detail": f"request exceeded {settings.api_timeout_ms} ms"}, status_code=504)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    # Never leak stack traces, paths or configuration to API clients.
    log.exception("unhandled API error", extra={"stage": "API", "status": "error"})
    return JSONResponse({"error": "internal_error"}, status_code=500)


app.include_router(urls.router, prefix="/api/urls", tags=["urls"])
app.include_router(jobs.router, prefix="/api/jobs", tags=["jobs"])
app.include_router(events.router, prefix="/api/events", tags=["events"])
app.include_router(audit.router, prefix="/api/audit", tags=["audit"])
app.include_router(pages.router, prefix="/api/pages", tags=["pages"])
app.include_router(ga.router, prefix="/api/ga", tags=["ga"])
app.include_router(system.router, prefix="/api/system", tags=["system"])


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ga-datalayer-intelligence", "version": VERSION}
