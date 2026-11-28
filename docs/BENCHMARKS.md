# Benchmarks (US-40 / US-41)

Environment: Linux container, 4 CPU, 15.7 GB RAM, Python 3.13, Chromium 158 (Playwright 1.63.0). The target is
the local synthetic fixture site (`/gen/<i>.html`): GTM-style container, 2–3 Data Layer pushes per page,
ecommerce lists/purchases, a delayed push, a parameter mismatch variant, an image and a clickable button.
Every run uses a fresh subprocess, database and browser. Raw JSON and Markdown are in `backend/bench/results/`.

Reproduce:

```bash
cd backend
python bench/benchmark.py --sizes 100,1000,5000
python bench/benchmark.py --sizes 100 --legacy-path /path/to/v0.5/backend
```

## Before → after (100 URLs, same harness, same site)

| Engine | Total | URLs/s | Avg per URL | Errors | Browser launches | Peak RSS (tree) |
|---|---|---|---|---|---|---|
| v0.5 (fixed concurrency 3) | 103.9 s | 0.96 | ~3.1 s | 0 % | 100+ (one per URL and attempt) | 1.72 GB |
| v0.6 after step 1 (pool, adaptive concurrency, batched writer, quiet-window observation) | 42.9 s | 2.33 | 2.43 s | 0 % | 1 | 1.44 GB |
| v0.6 after step 2 (probe settles on quiet, CPU-scaled concurrency cap) | 34.3 s | 2.91 | 1.91 s | 0 % | 1 | 1.45 GB |
| **v0.6 final** (group-commit writer, non-blocking dispatch writes) | **24.9 s** | **4.02** | 1.99 s | 0 % | 1 | 2.22 GB |

The functional regression suite (133 backend tests) was green after every step before the step's benchmark
was recorded.

## Scale (final v0.6)

| URLs | Total | URLs/s | p50 | p95 | p99 | CPU avg (tree) | Peak RSS | Errors | Crashes | DB write ms/page p50 / p95 | Final concurrency | Browser launches |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 100 | 24.9 s | 4.02 | 1 961 ms | 2 247 ms | 2 303 ms | 15.6 % | 2.22 GB | 0 % | 0 | 3.1 / 18.7 | 15 | 1 |
| 1 000 | 134.5 s | 7.43 | 1 966 ms | 2 088 ms | 2 153 ms | 27.0 % | 2.83 GB | 0 % | 0 | 5.0 / 21.8 | 16 | 4 |
| 5 000 | 628.3 s | 7.96 | 1 954 ms | 2 109 ms | 2 219 ms | 28.9 % | 2.98 GB | 0 % | 0 | 5.0 / 22.7 | 16 | 20 |

CPU % is summed over the process tree (100 % = one core, 400 % = this whole machine).

## Reading the numbers

* **Throughput** rises with run length because adaptive concurrency ramps from 3 to its ceiling (16 here =
  4 × CPU) within the first ~10 s. On this machine it then plateaus at ~8 URLs/s, set by the concurrency
  ceiling rather than by resources: the process tree averages ~29 % of one core (about 7 % of this 4-core
  machine) and memory is far from its limits.
  `MAX_CONCURRENCY` can be raised on larger hosts and the AIMD controller will back off under pressure.
* **Per-URL time (~2 s)** is now mostly intentional observation: the 1.2 s minimum window that catches delayed
  pushes, plus one probe click with its settle window. Navigation is ~65 ms, context creation ~7 ms,
  analysis ~2 ms and the DB write ~3–5 ms on the fixture site.
* **Memory is bounded.** Peak RSS is essentially flat from 1 000 to 5 000 URLs (2.83 → 2.98 GB). Browsers recycle
  every 250 contexts (20 launches for 5 000 URLs), which keeps renderer memory from creeping.
* **10 000 URLs** is supported by the harness (`--sizes 10000`) but was not run here. At the measured
  steady-state rate it would take about 21 minutes on this machine.
* Real websites are dominated by network latency and third-party JavaScript. Expect lower absolute throughput;
  the before/after ratio is the meaningful number. Targets should be agreed separately (US-40).
