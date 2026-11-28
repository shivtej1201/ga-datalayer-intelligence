# GA Data Layer Intelligence — v0.5.0

Standalone runtime implementation intelligence platform for websites using GA4.

## What v0.5 does

- Accepts single URLs, bulk URLs, or CSV URL imports.
- Uses Playwright to instrument the page before application JavaScript runs.
- Captures initial `window.dataLayer` state and later `dataLayer.push()` events.
- Captures safe click/submit interaction telemetry without intentionally activating dangerous actions.
- Observes GA4 `/g/collect` network requests and extracts event/parameter evidence.
- Observes `gtag('config')` and `gtag('event')` calls when the site exposes them in the browser runtime.
- Detects GA4 Measurement IDs and GTM container IDs from inspected source/runtime evidence.
- Correlates Data Layer events with GA4 observations using normalized event names, parameter overlap, and timing.
- Produces parameter-level evidence: common fields, missing-in-GA fields, missing-in-Data-Layer fields, and differing values.
- Validates common ecommerce Data Layer structures, including `ecommerce.items`, item identity, value/currency consistency.
- Generates issue codes and severity with page evidence.
- Provides page health scoring and a runtime timeline.
- Exports Pages, Event Mappings, and Issues as CSV.
- Keeps GA credentials server-side.
- Redacts obvious sensitive parameter names by default before persistence.
- SQLite WAL + async DB access for the local-first deployment.

## Important scope boundary

The browser can observe GTM container presence and runtime/network signals, but it cannot reliably expose every GTM tag, trigger, variable, or server-side GTM configuration. v0.5 therefore reports observable evidence and does not pretend to reconstruct hidden GTM internals.

## Backend

```bash
cd backend
python -m venv .venv
# activate the virtual environment using your platform's normal method
pip install -r requirements.txt
playwright install chromium
uvicorn app.main:app --reload --port 8010
```

## Frontend

```bash
cd frontend
npm install
npm run dev
```

Default UI: `http://127.0.0.1:5173`
Default API: `http://127.0.0.1:8010`

Optional frontend API override:

```text
VITE_API_URL=http://127.0.0.1:8010
```

## GA4 credentials

Copy `.env.example` to `.env` and configure either:

- `GA_CREDENTIALS_JSON` for a service-account JSON object, or
- `GOOGLE_APPLICATION_CREDENTIALS` for a service-account JSON file path,

plus `GA_PROPERTY_ID`.

The browser frontend never receives these credentials.

## API surface

- `POST /api/urls` — add one URL
- `POST /api/urls/bulk` — add URLs
- `POST /api/urls/csv` — import CSV with `url`/`URL` column
- `POST /api/jobs` — start an audit
- `GET /api/jobs/{id}` — job status
- `GET /api/audit/summary` — command-center metrics
- `GET /api/audit/pages` — page results
- `GET /api/audit/page/{id}` — full page evidence
- `GET /api/audit/mappings` — Data Layer ↔ GA mapping
- `GET /api/audit/export/pages.csv` — page CSV
- `GET /api/audit/export/mappings.csv` — mapping CSV
- `GET /api/audit/export/issues.csv` — issue CSV
- `GET /api/events/parameters/{page_id}` — parameter evidence
- `GET /api/ga/status` — GA4 configuration status
- `POST /api/ga/sync` — sync GA4 event inventory
- `GET /api/ga/inventory` — synced GA4 event inventory

## Core evidence flow

`URL → Playwright preload instrumentation → Data Layer timeline → GA4 network observation → gtag signals → normalization → correlation → parameter diff → issue engine → page health → dashboard/export`

## Production notes

This version is intentionally local-first. For production SaaS deployment, add authentication/authorization, encrypted secret storage, job persistence/queueing, browser pooling, retention policies, rate limiting, tenant isolation, and a stronger network/PII policy before exposing the crawler publicly.
