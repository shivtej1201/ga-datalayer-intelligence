"""Shared fixtures: isolated database, local fixture website, shared browser pool."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

_TMP = tempfile.mkdtemp(prefix="gadl-test-")
os.environ["GA_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ.setdefault("LOG_LEVEL", "WARNING")

from app.config import settings  # noqa: E402

# Tests crawl a local fixture website, so private targets must be allowed here (never in production).
settings.allow_private_targets = True
settings.retry_backoff_base_ms = 50
settings.retry_backoff_max_ms = 200
settings.log_level = "WARNING"
settings.secrets_dir = str(Path(_TMP) / "secrets")  # never touch a developer's real GA keys

from app import db as dbmod  # noqa: E402
from fixture_server import FixtureServer  # noqa: E402

dbmod.set_db_path(Path(_TMP) / "test.db")


@pytest.fixture(scope="session")
def site():
    with FixtureServer() as s:
        yield s


@pytest.fixture(scope="session")
async def pool():
    from app.browser_pool import BrowserPool
    p = BrowserPool(settings)
    await p.start()
    yield p
    await p.close()


@pytest.fixture
def tmp_db(tmp_path):
    """A fresh, migrated database file for tests that need isolation."""
    path = tmp_path / "iso.db"
    dbmod.migrate(path)
    return path


FIXTURE_PAGES = [p.stem for p in (Path(__file__).parent / "fixtures" / "site").glob("*.html")]
EXTRA_URLS = {"status_500": "/status/500", "status_404": "/status/404", "flaky": "/flaky/1"}


@pytest.fixture(scope="session")
async def client():
    """The real FastAPI app (lifespan = migrations + writer + browser pool) behind an in-process client."""
    import httpx
    from app.main import app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=120) as c:
            yield c


async def wait_job(client, job_id: int, timeout: float = 240.0) -> dict:
    import asyncio
    import time
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        j = (await client.get(f"/api/jobs/{job_id}")).json()
        if j["status"] in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED") and not j["live"]["in_memory"]:
            return j
        await asyncio.sleep(0.25)
    raise TimeoutError(f"job {job_id} did not finish")


@pytest.fixture(scope="session")
async def audit_run(client, site):
    """One audit job over every fixture page + failure routes. Returns {name: page row}."""
    urls = {n: f"{site.base}/{n}.html" for n in FIXTURE_PAGES}
    urls.update({k: site.base + v for k, v in EXTRA_URLS.items()})
    r = await client.post("/api/urls/bulk", json={"urls": list(urls.values())})
    assert r.status_code == 200, r.text
    job = (await client.post("/api/jobs", json={})).json()
    final = await wait_job(client, job["id"])
    from app import db as dbmod
    import sqlite3
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.row_factory = sqlite3.Row
    by_url = {r["url"]: dict(r) for r in conn.execute("SELECT * FROM pages WHERE job_id=?", (job["id"],))}
    conn.close()
    pages = {}
    for name, u in urls.items():
        from app.urlnorm import normalize_url
        pages[name] = by_url.get(normalize_url(u))
    return {"job": final, "pages": pages, "urls": urls}
