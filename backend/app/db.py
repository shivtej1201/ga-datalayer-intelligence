"""SQLite storage: schema, migrations, tuned connections (US-20 / US-21).

* WAL, ``synchronous=NORMAL``, busy timeout, in-memory temp store, larger cache.
* Ingestion (crawler) writes go through one dedicated writer connection
  (:mod:`app.writer`); API/reporting reads use separate read-only connections,
  so reporting queries never block crawl throughput.
* ``PRAGMA user_version`` tracks the schema version; v0.5 databases (version 0
  with tables) are migrated in place without data loss.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from .config import settings

SCHEMA_VERSION = 1


def _resolve_path() -> Path:
    p = Path(os.getenv("GA_DB_PATH", settings.ga_db_path))
    if not p.is_absolute():
        p = Path(__file__).resolve().parents[2] / p
    return p


DB_PATH = _resolve_path()

PRAGMAS = [
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-32000",
    "PRAGMA mmap_size=134217728",
]

TABLES_V1 = """
CREATE TABLE IF NOT EXISTS projects (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, allowed_domains_json TEXT NOT NULL DEFAULT '[]',
 settings_json TEXT NOT NULL DEFAULT '{}', created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS urls (
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL DEFAULT 1, url TEXT NOT NULL, original_url TEXT,
 status TEXT NOT NULL DEFAULT 'PENDING', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(project_id, url), FOREIGN KEY(project_id) REFERENCES projects(id)
);
CREATE TABLE IF NOT EXISTS url_imports (
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL DEFAULT 1, filename TEXT, status TEXT NOT NULL DEFAULT 'RUNNING',
 total_rows INTEGER DEFAULT 0, valid_urls INTEGER DEFAULT 0, invalid_urls INTEGER DEFAULT 0, duplicates INTEGER DEFAULT 0,
 accepted_urls INTEGER DEFAULT 0, blank_rows INTEGER DEFAULT 0, bytes_read INTEGER DEFAULT 0, bytes_total INTEGER DEFAULT 0,
 errors_json TEXT DEFAULT '[]', error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS crawl_jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'QUEUED',
 total_urls INTEGER DEFAULT 0, processed_urls INTEGER DEFAULT 0, completed_urls INTEGER DEFAULT 0, failed_urls INTEGER DEFAULT 0,
 skipped_urls INTEGER DEFAULT 0, cancelled_urls INTEGER DEFAULT 0, config_json TEXT DEFAULT '{}',
 started_at TEXT, completed_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP, error TEXT
);
CREATE TABLE IF NOT EXISTS job_urls (
 job_id INTEGER NOT NULL, url_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING', attempts INTEGER DEFAULT 0,
 error_code TEXT, error TEXT, page_id INTEGER, started_at TEXT, finished_at TEXT,
 PRIMARY KEY(job_id, url_id), FOREIGN KEY(job_id) REFERENCES crawl_jobs(id) ON DELETE CASCADE,
 FOREIGN KEY(url_id) REFERENCES urls(id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, url_id INTEGER, project_id INTEGER NOT NULL DEFAULT 1, url TEXT NOT NULL,
 status_code INTEGER, final_url TEXT, title TEXT, attempts INTEGER DEFAULT 0, health_score REAL DEFAULT 0, error TEXT,
 error_code TEXT, duration_ms REAL, gtm_status TEXT, measurement_ids TEXT, dl_count INTEGER DEFAULT 0, ga_count INTEGER DEFAULT 0,
 issue_count INTEGER DEFAULT 0, matched_count INTEGER DEFAULT 0, mismatch_count INTEGER DEFAULT 0, unmatched_count INTEGER DEFAULT 0,
 critical_count INTEGER DEFAULT 0, ecommerce_count INTEGER DEFAULT 0, health_breakdown_json TEXT, timings_json TEXT,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(job_id) REFERENCES crawl_jobs(id) ON DELETE SET NULL, FOREIGN KEY(url_id) REFERENCES urls(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS dl_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, event_name TEXT NOT NULL, trigger_type TEXT, payload_json TEXT NOT NULL,
 timestamp_ms REAL, normalized_event_name TEXT, seq INTEGER, push_source TEXT, trigger_evidence_json TEXT,
 payload_truncated INTEGER DEFAULT 0, is_lifecycle INTEGER DEFAULT 0,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ga_observations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, measurement_id TEXT, event_name TEXT, request_url TEXT,
 params_json TEXT NOT NULL, timestamp_ms REAL, normalized_event_name TEXT, request_method TEXT, request_type TEXT,
 response_status INTEGER, duplicate_count INTEGER DEFAULT 0, trigger_type TEXT, trigger_evidence_json TEXT,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS interactions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, interaction_type TEXT, selector TEXT, label TEXT,
 metadata_json TEXT, timestamp_ms REAL, probe_status TEXT, probe_reason TEXT, category TEXT, seq INTEGER,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_parameters (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, source TEXT NOT NULL, event_id INTEGER, event_name TEXT,
 parameter_name TEXT, parameter_value_json TEXT, value_type TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_timelines (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, event_type TEXT, event_name TEXT, source TEXT, timestamp_ms REAL,
 payload_json TEXT, ref_kind TEXT, ref_id INTEGER, related_json TEXT, seq INTEGER,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_mappings (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, dl_event_id INTEGER, ga_observation_id INTEGER, dl_event_name TEXT,
 ga_event_name TEXT, status TEXT, confidence REAL, reason TEXT, trigger_type TEXT, time_delta_ms REAL, parameter_diff_json TEXT,
 direction TEXT DEFAULT 'DL_TO_GA', measurement_id TEXT, normalized_event_name TEXT,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS parameter_comparisons (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, mapping_id INTEGER NOT NULL, event_name TEXT, parameter_name TEXT,
 dl_path TEXT, ga_path TEXT, dl_value_json TEXT, ga_value_json TEXT, dl_type TEXT, ga_type TEXT, status TEXT,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ecommerce_checks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, dl_event_id INTEGER, event_name TEXT, status TEXT,
 finding_count INTEGER DEFAULT 0, findings_json TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS issues (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, severity TEXT, issue_code TEXT, title TEXT, description TEXT,
 evidence_json TEXT, project_id INTEGER DEFAULT 1, event_name TEXT, parameter TEXT, fingerprint TEXT, occurrences INTEGER DEFAULT 1,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS tech_signals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, signal_type TEXT, signal_value TEXT, evidence TEXT,
 FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE, UNIQUE(page_id,signal_type,signal_value)
);
CREATE TABLE IF NOT EXISTS ga_inventory (
 id INTEGER PRIMARY KEY AUTOINCREMENT, event_name TEXT NOT NULL, event_count REAL DEFAULT 0, parameter_json TEXT DEFAULT '{}',
 synced_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(event_name)
);
"""

INDEXES_V1 = """
CREATE INDEX IF NOT EXISTS idx_urls_project_status ON urls(project_id, status);
CREATE INDEX IF NOT EXISTS idx_jobs_project ON crawl_jobs(project_id, id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON crawl_jobs(status);
CREATE INDEX IF NOT EXISTS idx_job_urls_state ON job_urls(job_id, state);
CREATE INDEX IF NOT EXISTS idx_pages_job ON pages(job_id);
CREATE INDEX IF NOT EXISTS idx_pages_project ON pages(project_id, id);
CREATE INDEX IF NOT EXISTS idx_pages_url ON pages(url_id);
CREATE INDEX IF NOT EXISTS idx_pages_health ON pages(health_score);
CREATE INDEX IF NOT EXISTS idx_pages_gtm ON pages(gtm_status);
CREATE INDEX IF NOT EXISTS idx_dl_page ON dl_events(page_id);
CREATE INDEX IF NOT EXISTS idx_dl_norm ON dl_events(normalized_event_name);
CREATE INDEX IF NOT EXISTS idx_dl_event_name ON dl_events(event_name);
CREATE INDEX IF NOT EXISTS idx_dl_ts ON dl_events(timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_ga_page ON ga_observations(page_id);
CREATE INDEX IF NOT EXISTS idx_ga_norm ON ga_observations(normalized_event_name);
CREATE INDEX IF NOT EXISTS idx_ga_mid ON ga_observations(measurement_id);
CREATE INDEX IF NOT EXISTS idx_issue_page ON issues(page_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_issue_fingerprint ON issues(page_id, fingerprint);
CREATE INDEX IF NOT EXISTS idx_issue_sev_code ON issues(severity, issue_code);
CREATE INDEX IF NOT EXISTS idx_issue_code ON issues(issue_code);
CREATE INDEX IF NOT EXISTS idx_issue_project ON issues(project_id, severity);
CREATE INDEX IF NOT EXISTS idx_mapping_page ON event_mappings(page_id);
CREATE INDEX IF NOT EXISTS idx_mapping_status ON event_mappings(status, direction);
CREATE INDEX IF NOT EXISTS idx_mapping_norm ON event_mappings(normalized_event_name);
CREATE INDEX IF NOT EXISTS idx_timeline_page_ts ON event_timelines(page_id,timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_params_page ON event_parameters(page_id, source);
CREATE INDEX IF NOT EXISTS idx_pc_page ON parameter_comparisons(page_id, status);
CREATE INDEX IF NOT EXISTS idx_pc_mapping ON parameter_comparisons(mapping_id);
CREATE INDEX IF NOT EXISTS idx_interactions_page ON interactions(page_id);
CREATE INDEX IF NOT EXISTS idx_ecom_page ON ecommerce_checks(page_id);
CREATE INDEX IF NOT EXISTS idx_signals_type ON tech_signals(signal_type, signal_value);
"""

# Columns added in v1 to tables that already existed in v0.5.
V1_ADDED_COLUMNS = {
    "crawl_jobs": ["project_id INTEGER NOT NULL DEFAULT 1", "skipped_urls INTEGER DEFAULT 0", "cancelled_urls INTEGER DEFAULT 0",
                   "config_json TEXT DEFAULT '{}'", "updated_at TEXT"],
    "pages": ["project_id INTEGER NOT NULL DEFAULT 1", "error_code TEXT", "duration_ms REAL", "gtm_status TEXT", "measurement_ids TEXT",
              "dl_count INTEGER DEFAULT 0", "ga_count INTEGER DEFAULT 0", "issue_count INTEGER DEFAULT 0", "matched_count INTEGER DEFAULT 0",
              "mismatch_count INTEGER DEFAULT 0", "unmatched_count INTEGER DEFAULT 0", "critical_count INTEGER DEFAULT 0",
              "ecommerce_count INTEGER DEFAULT 0", "health_breakdown_json TEXT", "timings_json TEXT"],
    "dl_events": ["normalized_event_name TEXT", "seq INTEGER", "push_source TEXT", "trigger_evidence_json TEXT",
                  "payload_truncated INTEGER DEFAULT 0", "is_lifecycle INTEGER DEFAULT 0"],
    "ga_observations": ["normalized_event_name TEXT", "request_method TEXT", "request_type TEXT", "response_status INTEGER",
                        "duplicate_count INTEGER DEFAULT 0", "trigger_type TEXT", "trigger_evidence_json TEXT"],
    "interactions": ["probe_status TEXT", "probe_reason TEXT", "category TEXT", "seq INTEGER"],
    "event_timelines": ["ref_kind TEXT", "ref_id INTEGER", "related_json TEXT", "seq INTEGER"],
    "event_mappings": ["direction TEXT DEFAULT 'DL_TO_GA'", "measurement_id TEXT", "normalized_event_name TEXT"],
    "issues": ["project_id INTEGER DEFAULT 1", "event_name TEXT", "parameter TEXT", "fingerprint TEXT", "occurrences INTEGER DEFAULT 1"],
}


def _ro_uri(path: Path) -> str:
    """Read-only SQLite URI. ``Path.as_uri()`` yields ``file:///F:/dir/db`` on Windows (a raw
    ``file:F:\\dir`` is not a valid URI) and percent-encodes spaces/special characters."""
    return Path(path).resolve().as_uri() + "?mode=ro"


def connect_sync(path: Path | None = None, readonly: bool = False) -> sqlite3.Connection:
    path = path or DB_PATH
    if readonly:
        conn = sqlite3.connect(_ro_uri(path), uri=True, check_same_thread=False,
                               timeout=settings.db_busy_timeout_ms / 1000)
    else:
        conn = sqlite3.connect(path, check_same_thread=False, timeout=settings.db_busy_timeout_ms / 1000,
                               isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={settings.db_busy_timeout_ms}")
    for p in PRAGMAS[1:] if readonly else PRAGMAS:
        conn.execute(p)
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _migrate_v0_to_v1(conn: sqlite3.Connection) -> None:
    """v0.5 -> v1. Adds columns, rebuilds ``urls`` (project-scoped uniqueness) and backfills."""
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS projects (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
                     "allowed_domains_json TEXT NOT NULL DEFAULT '[]', settings_json TEXT NOT NULL DEFAULT '{}', "
                     "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("INSERT OR IGNORE INTO projects(id,name) VALUES(1,'default')")
        if "project_id" not in _columns(conn, "urls"):
            # SQLite's documented table-rebuild procedure: build the new table under a temporary
            # name and rename it into place. (Renaming the *old* table instead would make SQLite
            # rewrite pages.url_id's foreign key to point at the soon-dropped copy.)
            conn.execute("""CREATE TABLE urls_v1 (
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL DEFAULT 1, url TEXT NOT NULL, original_url TEXT,
 status TEXT NOT NULL DEFAULT 'PENDING', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(project_id, url), FOREIGN KEY(project_id) REFERENCES projects(id))""")
            conn.execute("INSERT INTO urls_v1(id,project_id,url,original_url,status,created_at,updated_at) "
                         "SELECT id,1,url,url,status,created_at,updated_at FROM urls")
            conn.execute("DROP TABLE urls")
            conn.execute("ALTER TABLE urls_v1 RENAME TO urls")
        for table, cols in V1_ADDED_COLUMNS.items():
            if table not in _tables(conn):
                continue
            existing = _columns(conn, table)
            for col in cols:
                if col.split()[0] not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        for stmt in [s for s in TABLES_V1.split(";") if s.strip()]:
            conn.execute(stmt)
        # backfill denormalized counts and normalized names
        conn.execute("UPDATE pages SET dl_count=(SELECT COUNT(*) FROM dl_events d WHERE d.page_id=pages.id), "
                     "ga_count=(SELECT COUNT(*) FROM ga_observations g WHERE g.page_id=pages.id), "
                     "issue_count=(SELECT COUNT(*) FROM issues i WHERE i.page_id=pages.id), "
                     "matched_count=(SELECT COUNT(*) FROM event_mappings m WHERE m.page_id=pages.id AND m.status='MATCHED')")
        conn.create_function("ek", 1, lambda v: "".join(ch for ch in (v or "").lower() if ch.isalnum()))
        conn.execute("UPDATE dl_events SET normalized_event_name=ek(event_name) WHERE normalized_event_name IS NULL")
        conn.execute("UPDATE ga_observations SET normalized_event_name=ek(event_name) WHERE normalized_event_name IS NULL")
        conn.execute("UPDATE event_mappings SET normalized_event_name=ek(dl_event_name), direction='DL_TO_GA' WHERE normalized_event_name IS NULL")
        conn.execute("UPDATE issues SET fingerprint='legacy-'||id WHERE fingerprint IS NULL")
        conn.execute("INSERT INTO job_urls(job_id,url_id,state,attempts,page_id) "
                     "SELECT p.job_id,p.url_id,CASE WHEN p.error IS NULL THEN 'COMPLETED' ELSE 'FAILED' END,p.attempts,MAX(p.id) "
                     "FROM pages p WHERE p.job_id IS NOT NULL AND p.url_id IS NOT NULL GROUP BY p.job_id,p.url_id")
        conn.execute("UPDATE crawl_jobs SET status='COMPLETED' WHERE status IN ('RUNNING','QUEUED','STARTING')")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"migration would leave {len(bad)} dangling foreign keys")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def migrate(path: Path | None = None) -> int:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect_sync(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = _tables(conn)
        if version == 0 and "urls" in tables:
            _migrate_v0_to_v1(conn)
        elif version == 0:
            conn.executescript(TABLES_V1)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.executescript(INDEXES_V1)
        conn.execute("INSERT OR IGNORE INTO projects(id,name) VALUES(1,'default')")
        conn.execute("ANALYZE")
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


async def init_db() -> None:
    migrate()


@asynccontextmanager
async def db():
    """Read connection for API/reporting. Writes from the API are small and use
    their own short transaction; crawl results go through :mod:`app.writer`."""
    conn = await aiosqlite.connect(DB_PATH, timeout=settings.db_busy_timeout_ms / 1000)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute(f"PRAGMA busy_timeout={settings.db_busy_timeout_ms}")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA temp_store=MEMORY")
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def read_db():
    """Read-only connection (cannot take write locks)."""
    conn = await aiosqlite.connect(_ro_uri(DB_PATH), uri=True, timeout=settings.db_busy_timeout_ms / 1000)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute(f"PRAGMA busy_timeout={settings.db_busy_timeout_ms}")
        await conn.execute("PRAGMA temp_store=MEMORY")
        yield conn
    finally:
        await conn.close()


def set_db_path(path: str | Path) -> None:
    """Used by tests/benchmarks to point the app at an isolated database."""
    global DB_PATH
    DB_PATH = Path(path)


def backup(dest: str | Path) -> Path:
    """Online, consistent backup using SQLite's backup API (safe while crawling)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = connect_sync(readonly=True)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dest
