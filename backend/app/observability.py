"""Structured logging (US-39).

Every crawl log line carries ``job_id, page_id, url, stage, duration_ms, status,
error_code, retry_count`` when known. Stages: CRAWL, NAVIGATE, DL_CAPTURE,
GA_CAPTURE, PROBE, ANALYSIS, CORRELATION, DB_WRITE.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from contextlib import contextmanager

from .metrics import metrics

FIELDS = ("job_id", "page_id", "url", "stage", "duration_ms", "status", "error_code", "retry_count", "attempt", "batch_size",
          "concurrency", "reason")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": round(record.created, 3), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for f in FIELDS:
            v = getattr(record, f, None)
            if v is not None:
                out[f] = v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)[-2000:]
        return json.dumps(out, default=str)


def setup_logging(level: str = "INFO", as_json: bool = True) -> None:
    root = logging.getLogger("ga")
    if getattr(root, "_configured", False):
        return
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(h)
    root.setLevel(level)
    root.propagate = False
    root._configured = True


@contextmanager
def stage(name: str, log: logging.Logger | None = None, **ctx):
    """Time a pipeline stage, record ``stage_<name>_ms`` and emit a debug log line."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        yield
    except BaseException:
        status = "error"
        raise
    finally:
        dt = (time.perf_counter() - t0) * 1000
        metrics.observe(f"stage_{name.lower()}_ms", dt)
        if log is not None and log.isEnabledFor(logging.DEBUG):
            log.debug(f"stage {name}", extra={**ctx, "stage": name, "duration_ms": round(dt, 2), "status": status})
