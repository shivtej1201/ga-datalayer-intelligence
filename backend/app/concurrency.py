"""Adaptive concurrency (US-05).

An AIMD controller (additive increase, multiplicative decrease - the same idea
TCP congestion control uses) adjusts a resizable limiter:

* **pressure** (decrease to 70%): CPU > ``adapt_cpu_high``, system memory >
  ``adapt_mem_high``, browser RSS > ``max_browser_rss_mb``, recent failure rate
  > ``adapt_failure_rate_high`` or median navigation latency > ``adapt_latency_factor``
  x the baseline measured at low concurrency.
* **stable and saturated** (increase by max(1, 25%)): CPU < ``adapt_cpu_low``, memory
  comfortable, failures low, and all current slots in use (there is demand).

The limit always stays within ``[min_concurrency, max_concurrency]`` so
parallelism can never run away.
"""
from __future__ import annotations

import asyncio
import time

from .metrics import metrics, percentile


class AdaptiveLimiter:
    def __init__(self, initial: int, minimum: int, maximum: int, adaptive: bool, cfg):
        self.min = max(1, minimum)
        self.max = max(self.min, maximum)
        self.limit = max(self.min, min(initial, self.max)) if adaptive else max(1, initial)
        self.adaptive = adaptive
        self.cfg = cfg
        self.active = 0
        self._cond = asyncio.Condition()
        self._outcomes: list[tuple[float, bool, float]] = []  # (ts, ok, nav_ms)
        self._baseline_nav: float | None = None
        self.last_reason = "initial"
        self.last_change = time.monotonic()
        self.history: list[dict] = []

    async def acquire(self) -> None:
        async with self._cond:
            await self._cond.wait_for(lambda: self.active < self.limit)
            self.active += 1
            metrics.gauge("concurrency_active", self.active)

    async def release(self) -> None:
        async with self._cond:
            self.active -= 1
            metrics.gauge("concurrency_active", self.active)
            self._cond.notify_all()

    def record(self, ok: bool, nav_ms: float | None) -> None:
        self._outcomes.append((time.monotonic(), ok, nav_ms or 0.0))
        if len(self._outcomes) > 200:
            del self._outcomes[:100]

    async def _set(self, new: int, reason: str) -> None:
        new = max(self.min, min(self.max, new))
        if new != self.limit:
            self.history.append({"ts": time.time(), "from": self.limit, "to": new, "reason": reason})
            self.history = self.history[-50:]
            self.limit = new
            self.last_change = time.monotonic()
            async with self._cond:
                self._cond.notify_all()
        self.last_reason = reason
        metrics.gauge("concurrency_limit", self.limit)

    async def adjust(self, sample: dict | None = None) -> None:
        if not self.adaptive:
            metrics.gauge("concurrency_limit", self.limit)
            return
        cfg = self.cfg
        res = sample if sample is not None else metrics.process_tree()
        recent = self._outcomes[-20:]
        fail_rate = (sum(1 for _, ok, _ in recent if not ok) / len(recent)) if len(recent) >= 5 else 0.0
        navs = [n for _, ok, n in recent if ok and n]
        nav_p50 = percentile(navs, 50) if navs else None
        if nav_p50 and self.limit <= 2 and len(navs) >= 3:
            self._baseline_nav = nav_p50 if self._baseline_nav is None else min(self._baseline_nav, nav_p50)
        cpu = res.get("cpu_percent", 0) or 0
        mem = res.get("system_memory_percent", 0) or 0
        brss = res.get("browser_rss_mb", 0) or 0
        reasons = []
        if cpu > cfg.adapt_cpu_high:
            reasons.append(f"cpu {cpu:.0f}%")
        if mem > cfg.adapt_mem_high:
            reasons.append(f"memory {mem:.0f}%")
        if brss > cfg.max_browser_rss_mb:
            reasons.append(f"browser rss {brss:.0f}MB")
        if fail_rate > cfg.adapt_failure_rate_high:
            reasons.append(f"failure rate {fail_rate:.0%}")
        if nav_p50 and self._baseline_nav and nav_p50 > cfg.adapt_latency_factor * self._baseline_nav:
            reasons.append(f"nav p50 {nav_p50:.0f}ms vs baseline {self._baseline_nav:.0f}ms")
        cooldown = time.monotonic() - self.last_change
        if reasons:
            if cooldown > 1.0:
                await self._set(int(self.limit * 0.7) if self.limit > 1 else 1, "decrease: " + ", ".join(reasons))
        elif (cpu < cfg.adapt_cpu_low and mem < cfg.adapt_mem_high - 10 and fail_rate <= cfg.adapt_failure_rate_high / 2
              and self.active >= self.limit and cooldown > 1.5):
            step = max(1, self.limit // 4)  # ~25% growth: reaches capacity quickly, AIMD decrease still guards
            await self._set(self.limit + step, f"increase: stable (cpu {cpu:.0f}%, mem {mem:.0f}%)")
        else:
            self.last_reason = "hold" + (f" (cpu {cpu:.0f}%)" if cpu else "")
            metrics.gauge("concurrency_limit", self.limit)

    def state(self) -> dict:
        return {"limit": self.limit, "active": self.active, "min": self.min, "max": self.max, "adaptive": self.adaptive,
                "reason": self.last_reason, "baseline_nav_ms": self._baseline_nav, "history": self.history[-10:]}
