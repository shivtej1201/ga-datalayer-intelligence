# GA Data Layer Intelligence — v0.6.0

Runtime implementation intelligence for websites using GA4: what the page pushes to `dataLayer`, what GA4
actually receives, why each event fired, and exactly where the two diverge.

v0.6 is the **full-pipeline optimization release** (epic US-01…US-45). Every v0.5 validation capability is
preserved, the v0.5 API contract is kept (superset responses), and diagnostics are more accurate.
See [`docs/OPTIMIZATION.md`](docs/OPTIMIZATION.md) for the per-story implementation and verification record,
and [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) for measured results.

## Pipeline

```
URL / CSV ─► validate ─► normalize ─► dedupe ─► SSRF + project domain policy ─► job_urls queue
   ─► adaptive limiter ─► browser pool (1 Chromium, fresh context per URL, resource blocking)
   ─► init-script instrumentation (dataLayer accessor, push wrapper, gtag, interactions)
   ─► navigation ─► adaptive observation window ─► safe interaction probe
   ─► GA4 collect capture (batched POST, pr1~ items) + gtm.js/gtag.js capture
   ─► analysis (pure Python, off the event loop): triggers · GTM/GA4 config detection · correlation
      · parameter comparison · ecommerce validation · deduplicated issues · health · timeline · redaction
   ─► batched single-writer persistence (group commit) ─► read-only API connections
   ─► API (paged/filtered/sorted, cached aggregates, SSE job stream, streamed CSV) ─► dashboard
```

## Running

### Backend

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium          # Playwright is pinned (1.63.0) so the Chromium build is controlled
uvicorn app.main:app --port 8010
```

#### Windows (PowerShell)

```powershell
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m uvicorn app.main:app --port 8010   # no --reload on Windows: Playwright needs the Proactor event loop
```

Use `python -m playwright` / `python -m uvicorn` / `python -m pytest`: they work even when pip's `Scripts`
folder is not on `PATH`.

### Frontend

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173  (VITE_API_URL=http://127.0.0.1:8010 by default)
npm run build        # production build -> dist/
```

### Configuration

Copy `.env.example` to `.env` (it is git-ignored). Every setting in `backend/app/config.py` can be set by
environment variable. The important groups: stage timeouts (`CRAWL_TIMEOUT_MS`, `LOAD_TIMEOUT_MS`,
`OBSERVE_MIN/QUIET/MAX_MS`, `INTERACTION_TIMEOUT_MS`, `URL_DEADLINE_MS`, `API_TIMEOUT_MS`), concurrency
(`ADAPTIVE_CONCURRENCY`, `MIN/MAX_CONCURRENCY`), resource blocking (`BLOCK_IMAGES/FONTS/MEDIA/ADS`,
`EXTRA_BLOCK_PATTERNS`, `NEVER_BLOCK_PATTERNS`), payload limits, probe limits, URL normalization policy
(`URL_TRAILING_SLASH=strip|keep|add`, `URL_SORT_QUERY`, `URL_STRIP_TRACKING_PARAMS`) and security
(`REDACT_SENSITIVE_VALUES`, `ALLOW_PRIVATE_TARGETS` — dev only, `ALLOWED_PORTS`).

### GA4 / GA360 keys

Open **GA settings** in the dashboard header (or "GA4 / GA360 settings" in the sidebar):

1. In Google Cloud, enable the **Google Analytics Data API**, create a service account and download a JSON key
   (IAM › Service accounts › Keys).
2. In GA Admin › **Property access management**, add the service account's email as **Viewer**.
3. In the window, enter the numeric **Property ID** (GA Admin › Property settings — not the `G-XXXX` Measurement
   ID; GA360 properties use the same ID), upload the key file, **Save**, then **Test connection**.

The same window also takes the stream's **Measurement ID** (`G-XXXX`, GA Admin › Data streams) and a
**Measurement Protocol API secret** (Data streams › your stream › Measurement Protocol API secrets):

* The Measurement ID becomes the *expected* property for audits: pages tagged only with other G- IDs get
  `MEASUREMENT_ID_MISMATCH` (HIGH), pages that also send hits to an extra property get `UNEXPECTED_MEASUREMENT_ID` (LOW).
* The API secret is stored for Measurement Protocol use. No current feature sends data to GA, so it is not used yet.

Keys are stored only on the API server in `backend/secrets/` (git-ignored, owner-only permissions; override with
`SECRETS_DIR`). They are never returned to the browser: the API exposes a masked summary only. Because the app has
no login yet, keys can be saved/removed only from the machine running the API (`ALLOW_REMOTE_CONFIG=true` to
override behind an authenticated proxy). Without a dashboard-saved key, `.env` values (`GA_PROPERTY_ID` +
`GA_CREDENTIALS_JSON` or `GOOGLE_APPLICATION_CREDENTIALS`, `GA_MEASUREMENT_ID`, `GA_API_SECRET`) are used.

## Tests

```bash
cd backend && pytest                        # 133 tests: unit, correlation, DB/migration, functional fixtures,
                                            # recovery (crash/timeout/cancel/resume), API contract, security
cd frontend && npm run build && npm run test:e2e   # 10 browser regression tests against the real stack
```

`backend/tests/fixtures/site/` is a deterministic fixture website (fake gtag.js / gtm.js that behave like the
real libraries) and `tests/fixtures/expected.json` holds the golden expected result for each scenario.

## Benchmarks

```bash
cd backend
python bench/benchmark.py --sizes 100,500,1000,5000,10000
python bench/benchmark.py --sizes 100 --legacy-path /path/to/v0.5/backend   # before/after comparison
```

Each run is isolated in its own subprocess; results land in `bench/results/` as JSON + Markdown. Targets are
intentionally not encoded — agree them separately and compare against the recorded runs.

## API surface

v0.5 endpoints are unchanged in path and response keys (new keys were only added). New endpoints:

| Area | Endpoints |
|---|---|
| URLs | `GET /api/urls` (paged, `status`, `q`, `sort`) · `POST /api/urls/csv?async=true` · `GET /api/urls/imports/{id}` |
| Jobs | `POST /api/jobs/{id}/pause` · `/resume[?include_failed=true]` · `/cancel` · `GET /api/jobs/{id}/urls` · `GET /api/jobs/{id}/events` (SSE) |
| Audit | `GET /api/audit/issues` · `/issues/summary` · `/report` · `/exports` · `/export/{pages,datalayer,ga4,mappings,parameters,issues,ecommerce,interactions,timeline}.csv` |
| Page detail | `GET /api/pages/{id}/{overview,datalayer,ga,mappings,parameters,raw-parameters,timeline,interactions,issues,ecommerce}` |
| System | `GET /api/system/metrics` · `/config` (non-secret) · `GET/POST /api/system/projects` · `PATCH /api/system/projects/{id}` |

All list endpoints accept `limit`/`offset` and return `items, total, limit, offset, next_offset`; most accept
`job_id`/`project_id` filters and a whitelisted `sort` (`-field` for descending).

## Scope boundary

The browser can observe GTM container presence and runtime/network signals, but not GTM tag/trigger/variable
configuration or server-side GTM internals. GTM status is therefore reported as `DETECTED`,
`NOT_DETECTED` or `INCONCLUSIVE`, with the evidence behind it, and nothing beyond that is claimed.

## Operations

* **Backup:** `python backend/scripts/backup_db.py backups/ga.db` (SQLite online backup API; safe while crawling).
* **Migrations:** applied automatically on start-up (`PRAGMA user_version`); v0.5 databases migrate in place.
* **Restart safety:** interrupted jobs come back as `PAUSED`; `POST /api/jobs/{id}/resume` re-runs only incomplete URLs.
* **Logs:** JSON lines on stderr with `job_id, page_id, url, stage, duration_ms, status, error_code, retry_count`.
* For a public SaaS deployment still add: authentication/authorization, per-tenant isolation, rate limiting,
  encrypted secret storage, retention policies, and an egress proxy for complete subresource SSRF control
  (see "Known limitations" in `docs/OPTIMIZATION.md`).
