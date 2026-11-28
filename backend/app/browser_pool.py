"""Playwright browser pool (US-04 / US-28 / US-30).

v0.5 started a Playwright driver *and* a Chromium process for every URL and
every retry. The pool keeps ``browser_count`` Chromium processes alive and gives
each URL a fresh, isolated ``BrowserContext`` (cookies/storage never leak
between URLs; context creation costs milliseconds, a launch costs hundreds).

* Browsers are recycled after ``contexts_per_browser_limit`` contexts to bound
  renderer memory growth; a retiring browser closes once its last context ends.
* A crashed/disconnected browser is detected (``disconnected`` event or a
  failed health check), dropped, and transparently replaced on next acquire.
* ``close()`` closes every context and browser and stops the driver, so no
  Chromium process outlives the pool.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from .config import settings
from .ga_capture import GA_ROUTE_PATTERN, TAG_SCRIPT_PATTERN
from .instrumentation import build_init_script
from .metrics import metrics
from .resource_control import ResourcePolicy

log = logging.getLogger("ga.browser")


class BrowserCrashed(Exception):
    pass


@dataclass
class _Slot:
    browser: Browser
    launched_at: float
    contexts_served: int = 0
    active: int = 0
    retiring: bool = False
    dead: bool = False
    gen: int = 0
    contexts: set = field(default_factory=set)


class BrowserPool:
    def __init__(self, cfg=settings):
        self.cfg = cfg
        self._pw: Playwright | None = None
        self._slots: list[_Slot] = []
        self._lock = asyncio.Lock()
        self._rr = 0
        self._gen = 0
        self._closed = False
        self._init_script = build_init_script(cfg)
        self.policy = ResourcePolicy.from_settings(cfg)

    # ------------------------------------------------------------------ launch
    async def start(self) -> None:
        if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
            raise RuntimeError("Playwright needs the Proactor event loop on Windows. Start the API without --reload "
                               "(uvicorn --reload/--workers switch Windows to the selector loop).")
        async with self._lock:
            if self._pw is None:
                self._closed = False
                self._pw = await asyncio.wait_for(async_playwright().start(), self.cfg.browser_startup_timeout_ms / 1000)
            while len([s for s in self._slots if not s.retiring and not s.dead]) < max(1, self.cfg.browser_count):
                self._slots.append(await self._launch())
            self._gauges()

    async def _launch(self) -> _Slot:
        t0 = time.perf_counter()
        kwargs = {"headless": True, "args": [a for a in self.cfg.browser_args.split(",") if a.strip()]}
        if self.cfg.browser_executable_path:
            kwargs["executable_path"] = self.cfg.browser_executable_path
        browser = await asyncio.wait_for(self._pw.chromium.launch(**kwargs), self.cfg.browser_startup_timeout_ms / 1000)
        self._gen += 1
        slot = _Slot(browser=browser, launched_at=time.time(), gen=self._gen)

        def on_disconnect(_b=None, s=slot):
            if not s.dead and not self._closed and not s.retiring:
                metrics.inc("browser_crashes")
                log.warning("browser disconnected", extra={"stage": "CRAWL", "status": "crash", "reason": f"gen {s.gen}"})
            s.dead = True
        browser.on("disconnected", on_disconnect)
        dt = (time.perf_counter() - t0) * 1000
        metrics.observe("browser_launch_ms", dt)
        metrics.inc("browser_launches")
        log.info("browser launched", extra={"stage": "CRAWL", "duration_ms": round(dt, 1), "status": "ok", "reason": browser.version})
        return slot

    async def _pick(self) -> _Slot:
        async with self._lock:
            if self._closed:
                raise RuntimeError("browser pool is closed")
            if self._pw is None:
                self._pw = await async_playwright().start()
            self._slots = [s for s in self._slots if not (s.dead and s.active == 0)]
            for s in self._slots:
                if not s.dead and s.browser.is_connected() is False:
                    s.dead = True
                if not s.retiring and not s.dead and s.contexts_served >= self.cfg.contexts_per_browser_limit:
                    s.retiring = True
                    if s.active == 0:
                        asyncio.create_task(self._close_slot(s))
            live = [s for s in self._slots if not s.retiring and not s.dead]
            while len(live) < max(1, self.cfg.browser_count):
                ns = await self._launch()
                self._slots.append(ns)
                live.append(ns)
            self._rr = (self._rr + 1) % len(live)
            slot = min(live, key=lambda s: (s.active, (live.index(s) - self._rr) % len(live)))
            slot.contexts_served += 1
            slot.active += 1
            self._gauges()
            return slot

    async def _close_slot(self, s: _Slot) -> None:
        s.dead = True
        try:
            await asyncio.wait_for(s.browser.close(), 10)
        except Exception:
            pass
        async with self._lock:
            if s in self._slots and s.active == 0:
                self._slots.remove(s)
            self._gauges()

    def _gauges(self) -> None:
        metrics.gauge("active_browsers", len([s for s in self._slots if not s.dead]))
        metrics.gauge("active_contexts", sum(s.active for s in self._slots))

    # ------------------------------------------------------------------ context
    @asynccontextmanager
    async def context(self, on_ga=None, on_tag=None):
        """Yield ``(context, page)``; always closed afterwards (US-30)."""
        slot = await self._pick()
        ctx: BrowserContext | None = None
        try:
            t0 = time.perf_counter()
            opts = {"service_workers": "block" if self.cfg.block_service_workers else "allow",
                    "viewport": {"width": 1366, "height": 900}, "java_script_enabled": True}
            if self.cfg.user_agent:
                opts["user_agent"] = self.cfg.user_agent
            try:
                ctx = await asyncio.wait_for(slot.browser.new_context(**opts), self.cfg.context_timeout_ms / 1000)
            except Exception as exc:
                if not slot.browser.is_connected():
                    slot.dead = True
                    raise BrowserCrashed(f"browser unavailable: {exc}") from exc
                raise
            slot.contexts.add(ctx)
            ctx.set_default_timeout(self.cfg.interaction_timeout_ms)
            ctx.set_default_navigation_timeout(self.cfg.crawl_timeout_ms)
            await ctx.add_init_script(self._init_script)
            await self.policy.install(ctx)
            if on_ga is not None:
                await ctx.route(GA_ROUTE_PATTERN, on_ga)
            if on_tag is not None:
                await ctx.route(TAG_SCRIPT_PATTERN, on_tag)
            metrics.observe("stage_context_ms", (time.perf_counter() - t0) * 1000)
            t1 = time.perf_counter()
            page = await asyncio.wait_for(ctx.new_page(), self.cfg.context_timeout_ms / 1000)
            metrics.observe("stage_page_ms", (time.perf_counter() - t1) * 1000)
            metrics.gauge("active_pages", metrics.gauges.get("active_pages", 0) + 1)
            try:
                yield ctx, page
            finally:
                metrics.gauge("active_pages", max(0, metrics.gauges.get("active_pages", 1) - 1))
        finally:
            if ctx is not None:
                slot.contexts.discard(ctx)
                try:
                    await asyncio.wait_for(ctx.close(), 5)
                except Exception:
                    pass
            async with self._lock:
                slot.active -= 1
                retire = (slot.retiring or slot.dead) and slot.active == 0
                self._gauges()
            if retire:
                await self._close_slot(slot)

    def is_dead(self, gen_hint: int | None = None) -> bool:
        return any(s.dead for s in self._slots)

    async def mark_crashed(self) -> None:
        """Force every connected-but-unhealthy browser to be replaced."""
        async with self._lock:
            for s in self._slots:
                if not s.browser.is_connected():
                    s.dead = True

    # ------------------------------------------------------------------ shutdown
    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            slots, self._slots = self._slots, []
        for s in slots:
            for ctx in list(s.contexts):
                try:
                    await asyncio.wait_for(ctx.close(), 5)
                except Exception:
                    pass
            try:
                await asyncio.wait_for(s.browser.close(), 10)
            except Exception:
                pass
        if self._pw is not None:
            try:
                await asyncio.wait_for(self._pw.stop(), 10)
            except Exception:
                pass
            self._pw = None
        self._gauges()
        metrics.gauge("active_pages", 0)

    def status(self) -> dict:
        return {"browsers": [{"generation": s.gen, "active_contexts": s.active, "contexts_served": s.contexts_served,
                              "retiring": s.retiring, "dead": s.dead, "uptime_s": round(time.time() - s.launched_at, 1)}
                             for s in self._slots]}
