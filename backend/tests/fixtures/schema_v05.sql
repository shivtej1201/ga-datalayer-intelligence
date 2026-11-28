-- Exact schema of v0.5.0 (backend/app/db.py), used to verify in-place migration.

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS urls (
 id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'PENDING', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS crawl_jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT NOT NULL DEFAULT 'QUEUED', total_urls INTEGER DEFAULT 0, processed_urls INTEGER DEFAULT 0, completed_urls INTEGER DEFAULT 0, failed_urls INTEGER DEFAULT 0, started_at TEXT, completed_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, error TEXT
);
CREATE TABLE IF NOT EXISTS pages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, url_id INTEGER, url TEXT NOT NULL, status_code INTEGER, final_url TEXT, title TEXT, attempts INTEGER DEFAULT 0, health_score REAL DEFAULT 0, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(job_id) REFERENCES crawl_jobs(id) ON DELETE SET NULL, FOREIGN KEY(url_id) REFERENCES urls(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS dl_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, event_name TEXT NOT NULL, trigger_type TEXT, payload_json TEXT NOT NULL, timestamp_ms REAL, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ga_observations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, measurement_id TEXT, event_name TEXT, request_url TEXT, params_json TEXT NOT NULL, timestamp_ms REAL, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS interactions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, interaction_type TEXT, selector TEXT, label TEXT, metadata_json TEXT, timestamp_ms REAL, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_parameters (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, source TEXT NOT NULL, event_id INTEGER, event_name TEXT, parameter_name TEXT, parameter_value_json TEXT, value_type TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_timelines (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, event_type TEXT, event_name TEXT, source TEXT, timestamp_ms REAL, payload_json TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS event_mappings (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, dl_event_id INTEGER, ga_observation_id INTEGER, dl_event_name TEXT, ga_event_name TEXT, status TEXT, confidence REAL, reason TEXT, trigger_type TEXT, time_delta_ms REAL, parameter_diff_json TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS issues (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, severity TEXT, issue_code TEXT, title TEXT, description TEXT, evidence_json TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS tech_signals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, signal_type TEXT, signal_value TEXT, evidence TEXT, FOREIGN KEY(page_id) REFERENCES pages(id) ON DELETE CASCADE, UNIQUE(page_id,signal_type,signal_value)
);
CREATE TABLE IF NOT EXISTS ga_inventory (
 id INTEGER PRIMARY KEY AUTOINCREMENT, event_name TEXT NOT NULL, event_count REAL DEFAULT 0, parameter_json TEXT DEFAULT '{}', synced_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(event_name)
);
CREATE INDEX IF NOT EXISTS idx_pages_job ON pages(job_id);
CREATE INDEX IF NOT EXISTS idx_dl_page ON dl_events(page_id);
CREATE INDEX IF NOT EXISTS idx_ga_page ON ga_observations(page_id);
CREATE INDEX IF NOT EXISTS idx_issue_page ON issues(page_id);
CREATE INDEX IF NOT EXISTS idx_mapping_page ON event_mappings(page_id);
CREATE INDEX IF NOT EXISTS idx_timeline_page_ts ON event_timelines(page_id,timestamp_ms);
