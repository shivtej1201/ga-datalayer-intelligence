# Optimization epic — implementation & verification record

Status legend: ✅ implemented and verified by automated tests · 🟡 implemented, partially verified or with a
documented limitation. Test paths are relative to `backend/tests/` unless stated.

## Behaviour changes you should know about

These are deliberate accuracy fixes. Each one changes results compared with v0.5.

| Area | v0.5 | v0.6 | Why |
|---|---|---|---|
| GTM lifecycle events (`gtm.js`, `gtm.dom`, `gtm.load`…) | correlated like business events → every GTM page got 3 false `DL_WITHOUT_GA` HIGH issues | stored and shown on the timeline, excluded from correlation | GTM never forwards these to GA4 |
| Timestamps | DL = `performance.now()` (page-relative), GA = wall clock → `time_delta_ms` meaningless | both epoch ms | correlation by time proximity needs one clock |
| Batched GA4 hits | only the URL was parsed; events in POST bodies were lost | every body line is an observation; `pr1…prN` items decoded | gtag batches events by default |
| GA4 endpoint match | only `google-analytics.com` / `analytics.google.com` | any host with `/g/collect?v=2` | first-party / server-side GTM endpoints |
| `ep.value="100"` vs DL `100` | equal (string compare) | `TYPE_MISMATCH` (LOW issue; event stays `MATCHED`) | GA4 needs numeric `value` (`epn.`) |
| `VALUE_WITHOUT_CURRENCY` | issue code | renamed `ECOMMERCE_CURRENCY_MISSING` (spec code list) | US-17 code list |
| Redaction | key regex with substrings (`pan` hit `company`, `card` hit `discard`), value replaced by `[REDACTED]` | token-aware keys + value detection (emails, Luhn-valid cards, JWT, bearer) → `[REDACTED_EMAIL]` etc.; boolean flags kept | US-10 and fewer false positives |
| `trigger_type` | `dataLayer.push` / `initial` | `PAGE_LOAD`, `DATA_LAYER_PUSH`, `CLICK`, `SUBMIT`, `CUSTOM_INTERACTION`, `PROGRAMMATIC`, `UNKNOWN` (raw source kept in `push_source`) | US-15 |
| Probe | first "safe" element; `<button>` inside a form (implicit submit) and same-origin navigation links could be clicked | up to `MAX_PROBES`, implicit submits and navigation links skipped, every decision recorded | US-18 |
| 5xx pages | recorded as successful | retried; still failing → `FAILED / 5XX` with evidence kept | US-27 |
| `GA_WITHOUT_DL` | MEDIUM always | INFO when the only GA events are automatic (`page_view`…) | noise reduction |
| URL uniqueness | raw string | normalized, per project; original kept in `urls.original_url` | US-03 |

## Stories

| # | Story | Status | Implementation | Verification |
|---|---|---|---|---|
| 01 | Platform performance | ✅ | browser pool, adaptive concurrency, group-commit writer, in-memory analysis, adaptive observation window, single-evaluate probe scan, denormalized page counts | `docs/BENCHMARKS.md`: 100 URLs 103.9 s → 24.9 s with identical error rate; regression suite green after each step |
| 02 | URL ingestion | ✅ | `app/ingest.py`: streamed `csv.reader` over the spooled upload, header detection or headerless, batch inserts, counts (total/valid/invalid/duplicates/accepted/blank), malformed rows sampled, async mode with persisted progress | `test_api.py::test_csv_import_*`, e2e "CSV import" |
| 03 | Normalization & dedupe | ✅ | `app/urlnorm.py`: scheme/host case, IDNA, default ports, dot segments, duplicate slashes, `&&`, percent-encoding, fragments dropped, trailing slash policy `strip/keep/add`, optional query sort / tracking strip; dedupe before any browser work | `test_units.py::test_normalize*`, e2e duplicate count |
| 04 | Browser pool | ✅ | `app/browser_pool.py`: N long-lived Chromium processes, fresh context per URL, recycling after `CONTEXTS_PER_BROWSER_LIMIT`, `disconnected` detection, guaranteed close; metrics for launch/context/page/navigation/extraction/RSS | `test_recovery.py::test_browser_reuse_and_cleanup` (0 extra launches for 8 URLs, no orphan processes) |
| 05 | Adaptive concurrency | ✅ | `app/concurrency.py`: AIMD on CPU, memory, browser RSS, failure rate, navigation latency vs baseline; bounded `[min,max]`; state in `/api/system/metrics` and the dashboard | concurrency history recorded in benchmark JSON (ramps 3 → 12); `test_metrics_contract` |
| 06 | Navigation | ✅ | `domcontentloaded` + bounded `load` wait + quiet-window observation (min/quiet/max); never waits for `networkidle` by default; only DL/GA activity extends the window | `hang` fixture (long-poll + WebSocket + beacon spam) completes in ~1.4 s; `delayed` fixture captured |
| 07 | Resource control | ✅ | `app/resource_control.py`: image/font/media/ad patterns matched driver-side; GA/GTM/gtag guarded by a negative lookahead; configurable extra/never patterns | functional suite (GA/GTM still captured with blocking on) |
| 08 | DL instrumentation | ✅ | `app/instrumentation.py`: `window.dataLayer` accessor (late creation, replacement), layered `push` accessor (survives GTM's override without loops or duplicates), sequence numbers, epoch timestamps, dispatch event, readyState, caller script, bounded/cycle-safe clone | `late_dl`, `replaced_dl`, `duplicates`, `gtm` fixtures; manual GTM-chain check during development |
| 09 | Payload optimization | ✅ | iterative single-pass `flatten` with leaf limit, flattened once per event and reused; payload byte/depth/string limits with truncation flag + `DL_PAYLOAD_TRUNCATED` | `test_flatten_single_pass_and_limits` (incl. 500-level nesting) |
| 10 | Redaction | ✅ | `app/redaction.py`; applied at the persistence boundary after comparison (so mismatches are still detected) to payloads, GA params, request URLs, diffs, evidence and timeline | `test_redaction_*`, `sensitive` fixture asserts secrets absent from all 7 evidence tables |
| 11 | GA4 capture | ✅ | `app/ga_capture.py`; route only `/g/collect?` (no per-request Python hop for other traffic); method, transport, response status; true retransmissions (same `_s`) folded | `test_parse_batched_post_and_items`, `batched` fixture |
| 12 | GTM detection | ✅ | `analysis.detect_gtm`: `gtm.js` request + status, script/inline/noscript IDs, `google_tag_manager` runtime keys, `gtm.js` DL event, custom DL name ⇒ `DETECTED / NOT_DETECTED / INCONCLUSIVE` with evidence | `gtm`, `gtag_direct`, `missing_dl` fixtures |
| 13 | GA4 config | ✅ | gtag calls captured via `dataLayer` `Arguments` pushes (works even when `gtag` is a function declaration) plus wrapper fallback; `MEASUREMENT_ID_MISSING`, `CONFIG_NOT_OBSERVED` (INFO when GTM-managed), `GA_EVENT_NOT_OBSERVED` | `gtag_direct`, `no_tracking` fixtures |
| 14 | Correlation | ✅ | `app/correlation.py`: GA bucketed by normalized name (no n×m), score = parameter similarity + time proximity, one match per Measurement ID, `MATCHED / PARAMETER_MISMATCH / UNMATCHED / UNCERTAIN`, GA-only rows | `test_correlation.py` (4000×4000 events < 2 s; duplicates paired in time order; multi-MID) |
| 15 | Trigger classification | ✅ | `app/triggers.py` with stored evidence (source, timestamp, related interaction / push / GA request) | `click`, `dangerous`, `delayed`, `gtag_direct` fixtures |
| 16 | Parameter comparison | ✅ | per-parameter rows `COMMON / MISSING_IN_GA / MISSING_IN_DATA_LAYER / VALUE_MISMATCH / TYPE_MISMATCH` in `parameter_comparisons`; legacy diff shape kept | `test_parameter_statuses`, `param_mismatch`, `type_mismatch` fixtures |
| 17 | Ecommerce | ✅ | `app/ecommerce.py`: all listed events and fields + all listed issue codes, plus price/quantity validity and value vs Σ(price×qty) | `test_ecommerce_*`, `ecommerce`, `malformed_ecommerce` fixtures |
| 18 | Safe probe | ✅ | in-page classifier (destructive words incl. camelCase ids, submit/implicit submit, external/navigation/new-window/download/mailto links, disabled/hidden), prioritises analytics-hinted controls/tabs/accordions; dialogs dismissed, popups closed, navigation guard; every decision stored | `dangerous` fixture: 6 skip reasons, no dangerous event fired |
| 19 | Timeline | ✅ | navigation, DCL, load, GTM/gtag load, DL, state pushes, interactions, gtag, GA4, correlation; ms precision, linked via `ref_kind/ref_id/related_json` | `test_timeline_is_sorted_and_linked`, e2e timeline tab |
| 20 | DB writes | ✅ | `app/writer.py`: one writer connection, group commit, `executemany` everywhere, writer-allocated ids, SAVEPOINT per page, bounded queue, WAL + `synchronous=NORMAL`; read-only connections for the API; write latency metrics | `test_writer_*`; ~2.4 ms/page at 1 000 URLs |
| 21 | Indexes | ✅ | indexes for all listed dimensions (`db.INDEXES_V1`), `ANALYZE` after migration | `test_hot_queries_use_indexes` (16 query shapes, `EXPLAIN QUERY PLAN`) |
| 22 | API | ✅ | denormalized counts instead of correlated sub-queries (no N+1), `limit/offset` + totals, server filters, whitelisted sorting, lean list rows, generation-keyed cache for summary/report | `test_api.py` |
| 23 | Dashboard | ✅ | virtualized tables, server pagination with incremental loading, debounced filters, memoized views, lazy routes, SSE updates | e2e suite |
| 24 | Page detail | ✅ | 8 tabs, each its own endpoint, mounted on first visit and cached | e2e "page detail tabs" |
| 25 | Issue engine | ✅ | fingerprint (event, code, parameter) + `UNIQUE(page_id, fingerprint)`, occurrences counted, CRITICAL…INFO, evidence on every issue | `test_issue_dedupe_*`, `test_no_duplicate_issue_rows`, evidence asserted for every fixture issue |
| 26 | Health score | ✅ | `app/health.py`: 7 weighted dimensions + critical cap, breakdown stored and shown | `test_health_is_deterministic_and_explainable` |
| 27 | Failure recovery | ✅ | classification `TIMEOUT / BROWSER_CRASH / NETWORK_ERROR / 5XX / TEMPORARY_NAVIGATION_ERROR / RATE_LIMITED` retried with jittered backoff; DNS/TLS/4xx/policy not retried | `test_failure_routes` (500 retried, 404 not, flaky recovers) |
| 28 | Crash recovery | ✅ | dead browser detected and replaced; crashes have their own retry budget; completed results already committed | `test_browser_crash_recovery` (kills Chromium mid-job: 12/12 complete) |
| 29 | Timeouts | ✅ | separate startup/context/navigation/load/observation/interaction/GA-response/URL-deadline/DB-busy/API timeouts | `test_navigation_timeout_is_bounded` |
| 30 | Memory | ✅ | contexts closed in `finally`, bounded in-page buffers, payload limits, streamed CSV in and out, bounded write queue, HTML no longer retained | benchmark: RSS flat (≈1.8 GB) from 500 → 1 000 → 5 000 URLs |
| 31 | Monitoring | ✅ | `/api/system/metrics` + dashboard resource monitor (all listed metrics) | `test_metrics_contract` |
| 32 | Job status | ✅ | all 8 states; SSE stream with polling fallback | `test_jobs_contract_and_sse`, e2e live status |
| 33 | Cancellation | ✅ | stop scheduling, grace period, terminate, release, `CANCELLED` | `test_cancel_job` |
| 34 | Resume | ✅ | `job_urls` state committed atomically with results; restart → `PAUSED`; resume runs only incomplete URLs | `test_cancel_job` (resume part), `test_restart_recovery_resumes_only_incomplete` |
| 35 | Exports | ✅ | 9 CSV exports streamed with `fetchmany` | `test_exports_stream_csv`, e2e download |
| 36 | Audit report | ✅ | `/api/audit/report` + Report view | `test_report_contract` |
| 37 | Security | ✅ | secrets server-side only, `.env` ignored, redaction, URL/file validation, generic 500s, security headers, non-secret config endpoint | `test_no_secrets_in_api_responses`, `test_csv_import_rejects_binary` |
| 38 | SSRF | 🟡 | scheme → hostname → DNS (all A/AAAA) → private/loopback/link-local/CGNAT/metadata → project domains, before navigation **and for every redirect hop** | `test_ssrf_*`, `test_redirect_outside_project_domains_is_blocked`. Limitation below |
| 39 | Observability | ✅ | JSON logs with the listed fields, stage timers | used throughout tests |
| 40 | Benchmark | 🟡 | `bench/benchmark.py`, isolated runs, all listed measurements | 100 / 500 / 1 000 / 5 000 recorded; 10 000 supported but not run in this environment |
| 41 | Regression validation | ✅ | v0.5 baseline benchmark → change → regression suite → benchmark, repeated for each optimization | `docs/BENCHMARKS.md` |
| 42 | Functional accuracy | ✅ | 20 deterministic fixture pages + failure routes, golden `expected.json` | `test_functional.py` |
| 43 | API contract | ✅ | v0.5 keys asserted explicitly | `test_api.py` |
| 44 | Frontend regression | ✅ | Playwright e2e against the real stack (import, job, live status, mapping, page detail, issues filter, export, responsive 390/768 px, error state) | `frontend/e2e/app.spec.ts` |
| 45 | Production readiness | 🟡 | tests, migrations, logging, timeouts, retries, backup script, pinned Playwright/Chromium and frontend deps, error boundaries, loading/empty states, production build | Remaining items below |

## Known limitations

* **SSRF via sub-resources.** Navigation targets and redirect chains are validated before the browser requests
  them. Sub-resources a page loads (images, scripts, `fetch`) are not individually validated: doing so means
  routing every request through Python. For a multi-tenant deployment, run Chromium behind an egress proxy that
  refuses private ranges. DNS rebinding between the check and the browser's own resolution is likewise only
  fully closed by such a proxy.
* **Redirect validation cost.** When a target policy is active, the main document is fetched through the route
  so the redirect chain can be validated first. Redirecting navigations fetch each hop twice (validator +
  browser).
* **Observation minimum.** `OBSERVE_MIN_MS` (1.2 s) is the floor that catches delayed pushes. Pushes later than
  `max(observe_min, last activity + observe_quiet)` and before `observe_max` are caught only while activity
  continues. Raise it for sites known to push late.
* **No authentication/tenancy.** Projects scope URLs and domain policy but are not an access-control boundary.
* **Benchmark scope.** Numbers come from a local synthetic site on a 4-CPU container. Real sites are dominated
  by network and third-party JavaScript, so absolute throughput there will be lower. The before/after ratio is
  the meaningful figure.
