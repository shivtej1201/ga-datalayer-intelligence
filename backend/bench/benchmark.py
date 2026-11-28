"""Repeatable performance benchmark (US-40) and before/after comparison (US-41).

Every run executes in a fresh subprocess (clean interpreter, fresh database,
fresh browser) against the local synthetic fixture site, so results are
comparable across machines and commits.

    # new engine, several sizes
    python bench/benchmark.py --sizes 100,500,1000
    # also run the original v0.5 engine from an untouched checkout for comparison
    python bench/benchmark.py --sizes 100 --legacy-path /path/to/v0.5/backend

Outputs ``bench/results/<timestamp>.json`` and ``.md``. Targets are deliberately
*not* hard-coded: agree them separately and compare against the recorded runs.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent


def pct(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 1)


class Sampler:
    """Samples CPU% and RSS of this process tree (incl. Playwright driver + Chromium)."""

    def __init__(self, interval=0.5):
        import psutil
        self.psutil, self.interval = psutil, interval
        self.me = psutil.Process()
        self.cpu, self.rss, self.browsers = [], [], []
        self._task = None

    def _tree(self):
        procs = [self.me]
        try:
            procs += self.me.children(recursive=True)
        except self.psutil.Error:
            pass
        return procs

    async def _run(self):
        for p in self._tree():
            try:
                p.cpu_percent(None)
            except self.psutil.Error:
                pass
        while True:
            await asyncio.sleep(self.interval)
            cpu = rss = br = 0
            for p in self._tree():
                try:
                    cpu += p.cpu_percent(None)
                    rss += p.memory_info().rss
                    br += "chrom" in p.name().lower() or "headless" in p.name().lower()
                except self.psutil.Error:
                    pass
            self.cpu.append(cpu)
            self.rss.append(rss / 2**20)
            self.browsers.append(br)

    def start(self):
        self._task = asyncio.ensure_future(self._run())

    async def stop(self):
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        return {"cpu_avg_percent": round(statistics.mean(self.cpu), 1) if self.cpu else None,
                "cpu_peak_percent": round(max(self.cpu), 1) if self.cpu else None,
                "rss_peak_mb": round(max(self.rss), 1) if self.rss else None,
                "rss_avg_mb": round(statistics.mean(self.rss), 1) if self.rss else None,
                "chromium_processes_peak": max(self.browsers) if self.browsers else None,
                "cpu_count": self.psutil.cpu_count()}


def urls_for(base: str, n: int, tag: str) -> list[str]:
    return [f"{base}/gen/{i}.html?b={tag}" for i in range(n)]


# ----------------------------------------------------------------------------- new engine
async def run_new(n: int, base: str, workdir: Path, opts: dict) -> dict:
    sys.path.insert(0, str(BACKEND))
    os.environ["GA_DB_PATH"] = str(workdir / "bench.db")
    from app import db as dbmod
    from app.config import settings
    settings.allow_private_targets = True
    settings.log_level = "ERROR"
    for k, v in opts.items():
        setattr(settings, k, v)
    dbmod.set_db_path(workdir / "bench.db")
    dbmod.migrate()
    from app.ingest import ImportStats, prepare, run_import
    from app.jobs_runtime import manager
    from app.metrics import metrics
    from app.observability import setup_logging
    setup_logging("ERROR")
    conn = dbmod.connect_sync()
    st = ImportStats()
    run_import(conn, 1, prepare(enumerate(urls_for(base, n, "new"), 1), st, None), st)
    conn.close()
    sampler = Sampler()
    sampler.start()
    t0 = time.perf_counter()
    await manager.start()
    job = await manager.create(1)
    await manager.wait(job["id"])
    total = time.perf_counter() - t0
    res = await sampler.stop()
    snap = metrics.snapshot()
    conc = manager.limiter.state()
    await manager.stop()
    c = dbmod.connect_sync(readonly=True)
    durs = [r[0] for r in c.execute("SELECT duration_ms FROM pages WHERE job_id=? AND duration_ms IS NOT NULL", (job["id"],))]
    failed = c.execute("SELECT COUNT(*) FROM job_urls WHERE job_id=? AND state!='COMPLETED'", (job["id"],)).fetchone()[0]
    dl = c.execute("SELECT COALESCE(SUM(dl_count),0), COALESCE(SUM(ga_count),0), COALESCE(SUM(issue_count),0) FROM pages WHERE job_id=?",
                   (job["id"],)).fetchone()
    c.close()
    return {"engine": "v0.6", "urls": n, "total_s": round(total, 2), "urls_per_sec": round(n / total, 3),
            "url_ms": {"avg": round(statistics.mean(durs), 1) if durs else None, "p50": pct(durs, 50), "p95": pct(durs, 95),
                       "p99": pct(durs, 99)},
            "error_rate": round(failed / n, 4), "browser_crashes": snap["browser"]["crashes"],
            "browser_launches": snap["browser"]["launches"], "db_write_per_page_ms": snap["db"]["write_per_page_ms"],
            "db_write_batch_ms": snap["db"]["write_batch_ms"], "stages": {k: v.get("p50") for k, v in snap["stages"].items()},
            "concurrency_final": conc["limit"], "concurrency_history": conc["history"][-5:],
            "evidence": {"dl_events": dl[0], "ga_events": dl[1], "issues": dl[2]}, "resources": res}


# ----------------------------------------------------------------------------- legacy engine (v0.5)
async def run_legacy(n: int, base: str, workdir: Path, legacy: Path, concurrency: int) -> dict:
    sys.path.insert(0, str(legacy))
    os.environ["GA_DB_PATH"] = str(workdir / "legacy.db")
    from app import db as ldb  # the v0.5 package
    from app.crawler import run_job
    ldb.DB_PATH = workdir / "legacy.db"
    await ldb.init_db()
    import sqlite3
    c = sqlite3.connect(ldb.DB_PATH)
    c.executemany("INSERT OR IGNORE INTO urls(url) VALUES(?)", [(u,) for u in urls_for(base, n, "legacy")])
    ids = [r[0] for r in c.execute("SELECT id FROM urls ORDER BY id")]
    c.execute("INSERT INTO crawl_jobs(total_urls) VALUES(?)", (len(ids),))
    c.commit()
    sampler = Sampler()
    sampler.start()
    t0 = time.perf_counter()
    await run_job(1, ids, concurrency)
    total = time.perf_counter() - t0
    res = await sampler.stop()
    failed = c.execute("SELECT COUNT(*) FROM urls WHERE status!='COMPLETED'").fetchone()[0]
    dl = c.execute("SELECT (SELECT COUNT(*) FROM dl_events), (SELECT COUNT(*) FROM ga_observations), (SELECT COUNT(*) FROM issues)").fetchone()
    c.close()
    return {"engine": "v0.5", "urls": n, "total_s": round(total, 2), "urls_per_sec": round(n / total, 3),
            "url_ms": {"avg": round(total * 1000 * concurrency / n, 1), "p50": None, "p95": None, "p99": None},
            "error_rate": round(failed / n, 4), "concurrency_final": concurrency,
            "evidence": {"dl_events": dl[0], "ga_events": dl[1], "issues": dl[2]}, "resources": res,
            "note": "v0.5 records no per-URL timings; avg is derived from total time x concurrency."}


# ----------------------------------------------------------------------------- driver
def child(args) -> None:
    sys.path.insert(0, str(BACKEND / "tests"))
    from fixture_server import FixtureServer
    with tempfile.TemporaryDirectory(prefix="gadl-bench-") as d, FixtureServer() as srv:
        if args.engine == "legacy":
            out = asyncio.run(run_legacy(args.n, srv.base, Path(d), Path(args.legacy_path), args.legacy_concurrency))
        else:
            out = asyncio.run(run_new(args.n, srv.base, Path(d), json.loads(args.opts or "{}")))
    print("RESULT " + json.dumps(out), flush=True)


def run_child(engine: str, n: int, args) -> dict:
    cmd = [sys.executable, __file__, "--child", "--engine", engine, "--n", str(n), "--opts", args.opts or "{}",
           "--legacy-concurrency", str(args.legacy_concurrency)]
    if args.legacy_path:
        cmd += ["--legacy-path", args.legacy_path]
    env = {**os.environ, "LOG_LEVEL": "ERROR", "PYTHONWARNINGS": "ignore"}
    cwd = args.legacy_path if engine == "legacy" else str(BACKEND)
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, env=env, timeout=args.timeout)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("RESULT ")), None)
    if not line:
        raise RuntimeError(f"{engine} n={n} failed:\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}")
    return json.loads(line[7:])


def to_markdown(runs: list[dict], meta: dict) -> str:
    lines = [f"# Benchmark {meta['started']}", "", f"Host: {meta['host']}", "",
             "| engine | URLs | total s | URLs/s | avg ms | p50 | p95 | p99 | CPU avg % | RSS peak MB | errors | crashes | DB ms/page p50 | final conc. |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in runs:
        u, res = r["url_ms"], r["resources"]
        db = (r.get("db_write_per_page_ms") or {}).get("p50")
        lines.append(f"| {r['engine']} | {r['urls']} | {r['total_s']} | {r['urls_per_sec']} | {u['avg']} | {u['p50'] or '–'} | "
                     f"{u['p95'] or '–'} | {u['p99'] or '–'} | {res['cpu_avg_percent']} | {res['rss_peak_mb']} | "
                     f"{r['error_rate']:.1%} | {r.get('browser_crashes', '–')} | {db if db is not None else '–'} | {r['concurrency_final']} |")
    lines += ["", "CPU % is the sum over the process tree (100 % = one core). Targets are intentionally not encoded here."]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="100")
    ap.add_argument("--legacy-path", default="")
    ap.add_argument("--legacy-concurrency", type=int, default=3)
    ap.add_argument("--opts", default="", help='JSON settings overrides for the new engine, e.g. \'{"max_concurrency":4}\'')
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--timeout", type=int, default=7200)
    ap.add_argument("--child", action="store_true")
    ap.add_argument("--engine", default="new")
    ap.add_argument("--n", type=int, default=100)
    args = ap.parse_args()
    if args.child:
        return child(args)
    import platform
    import psutil
    meta = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "host": f"{platform.platform()} · {psutil.cpu_count()} CPU · "
            f"{round(psutil.virtual_memory().total / 2**30, 1)} GB RAM · Python {platform.python_version()}", "opts": args.opts}
    runs = []
    for n in [int(x) for x in args.sizes.split(",") if x.strip()]:
        if args.legacy_path:
            print(f"v0.5  n={n} ...", flush=True)
            runs.append(run_child("legacy", n, args))
            print("   ", json.dumps({k: runs[-1][k] for k in ("total_s", "urls_per_sec", "error_rate")}), flush=True)
        print(f"v0.6  n={n} ...", flush=True)
        runs.append(run_child("new", n, args))
        print("   ", json.dumps({k: runs[-1][k] for k in ("total_s", "urls_per_sec", "error_rate")}), flush=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"{stamp}.json").write_text(json.dumps({"meta": meta, "runs": runs}, indent=2))
    (out / f"{stamp}.md").write_text(to_markdown(runs, meta))
    print(to_markdown(runs, meta))


if __name__ == "__main__":
    main()
