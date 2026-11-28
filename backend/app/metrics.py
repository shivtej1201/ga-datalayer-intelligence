"""In-process metrics (US-31) - counters, gauges and bounded latency windows."""
from __future__ import annotations

import os
import threading
import time
from collections import deque

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is in requirements
    psutil = None


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


class Metrics:
    def __init__(self, window: int = 2000):
        self._lock = threading.Lock()
        self.counters: dict[str, float] = {}
        self.gauges: dict[str, float] = {}
        self.windows: dict[str, deque] = {}
        self._window = window
        self.started = time.time()
        self._proc = psutil.Process(os.getpid()) if psutil else None
        if psutil:
            psutil.cpu_percent(None)
            self._proc.cpu_percent(None)

    def inc(self, name: str, n: float = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + n

    def gauge(self, name: str, v: float) -> None:
        self.gauges[name] = v

    def observe(self, name: str, v: float) -> None:
        with self._lock:
            w = self.windows.get(name)
            if w is None:
                w = self.windows[name] = deque(maxlen=self._window)
            w.append(v)

    def stats(self, name: str) -> dict:
        vals = list(self.windows.get(name, ()))
        if not vals:
            return {"count": 0}
        return {"count": len(vals), "avg": round(sum(vals) / len(vals), 2), "p50": percentile(vals, 50),
                "p95": percentile(vals, 95), "p99": percentile(vals, 99), "max": round(max(vals), 2)}

    def recent(self, name: str, n: int) -> list[float]:
        w = self.windows.get(name)
        return list(w)[-n:] if w else []

    def reset(self) -> None:
        with self._lock:
            self.counters.clear(); self.gauges.clear(); self.windows.clear()
        self.started = time.time()

    # ------------------------------------------------------------- resources
    def process_tree(self) -> dict:
        if not self._proc:
            return {}
        rss_self = self._proc.memory_info().rss
        browser_rss, browser_procs = 0, 0
        try:
            for ch in self._proc.children(recursive=True):
                try:
                    name = ch.name().lower()
                    rss = ch.memory_info().rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                browser_rss += rss
                if "chrom" in name or "headless" in name:
                    browser_procs += 1
        except psutil.Error:
            pass
        vm = psutil.virtual_memory()
        return {"cpu_percent": psutil.cpu_percent(None), "process_cpu_percent": self._proc.cpu_percent(None),
                "cpu_count": psutil.cpu_count(), "rss_mb": round(rss_self / 2**20, 1),
                "browser_rss_mb": round(browser_rss / 2**20, 1), "browser_processes": browser_procs,
                "system_memory_percent": vm.percent, "system_available_mb": round(vm.available / 2**20)}

    def snapshot(self) -> dict:
        c = dict(self.counters)
        processed = c.get("urls_processed", 0)
        elapsed = max(1e-6, time.time() - self.started)
        failed = c.get("urls_failed", 0)
        return {
            "uptime_s": round(elapsed, 1),
            "resources": self.process_tree(),
            "counters": c,
            "gauges": dict(self.gauges),
            "urls_processed": processed,
            "urls_per_sec": round(processed / elapsed, 3),
            "error_rate": round(failed / processed, 4) if processed else 0.0,
            "url_duration_ms": self.stats("url_duration_ms"),
            "stages": {k: self.stats(k) for k in sorted(self.windows) if k.startswith("stage_")},
            "db": {"write_batch_ms": self.stats("db_write_batch_ms"), "write_per_page_ms": self.stats("db_write_per_page_ms"),
                   "queue_depth": self.gauges.get("db_queue_depth", 0)},
            "browser": {"launch_ms": self.stats("browser_launch_ms"), "context_ms": self.stats("stage_context_ms"),
                        "page_ms": self.stats("stage_page_ms"), "navigation_ms": self.stats("stage_navigation_ms"),
                        "extraction_ms": self.stats("stage_extraction_ms"),
                        "active_browsers": self.gauges.get("active_browsers", 0), "active_contexts": self.gauges.get("active_contexts", 0),
                        "active_pages": self.gauges.get("active_pages", 0), "crashes": c.get("browser_crashes", 0),
                        "launches": c.get("browser_launches", 0)},
        }


metrics = Metrics()
