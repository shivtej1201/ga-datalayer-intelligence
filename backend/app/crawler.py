"""Per-URL crawl: navigation, observation, probing, retry (US-06/18/27/28/29).

Observation window: instead of a fixed sleep, the crawler waits until the page
has been *quiet* (no new Data Layer / gtag / interaction records and no new GA
hits) for ``observe_quiet_ms``, bounded by ``observe_min_ms`` and
``observe_max_ms``. Quiet pages finish sooner; pages with late async pushes get
more time. Analytics beacons, ads, long polling and WebSockets never extend the
wait - only Data Layer and GA4 activity count.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Error as PWError
from playwright.async_api import TimeoutError as PWTimeout

from . import ga_config, security
from .analysis import analyze_page
from .browser_pool import BrowserCrashed, BrowserPool
from .config import settings
from .instrumentation import ACTIVITY_JS, PROBE_CANDIDATES_JS, PROBE_ELEMENT_JS, SNAPSHOT_JS
from .metrics import metrics
from .observability import stage

log = logging.getLogger("ga.crawler")

RETRYABLE = {"TIMEOUT", "BROWSER_CRASH", "NETWORK_ERROR", "5XX", "TEMPORARY_NAVIGATION_ERROR", "RATE_LIMITED"}
_NET_RETRY = re.compile(r"net::ERR_(CONNECTION_(RESET|REFUSED|CLOSED|TIMED_OUT|ABORTED|FAILED)|TIMED_OUT|EMPTY_RESPONSE|"
                        r"NETWORK_CHANGED|INTERNET_DISCONNECTED|ADDRESS_UNREACHABLE|NETWORK_IO_SUSPENDED|SOCKET_NOT_CONNECTED|"
                        r"HTTP2_|QUIC_|PROXY_CONNECTION_FAILED|TUNNEL_CONNECTION_FAILED)")
_NET_PERM = {"NAME_NOT_RESOLVED": "DNS_ERROR", "NAME_RESOLUTION_FAILED": "DNS_ERROR", "CERT_": "TLS_ERROR", "SSL_": "TLS_ERROR",
             "TOO_MANY_REDIRECTS": "REDIRECT_LOOP", "INVALID_URL": "INVALID_URL", "UNSAFE_PORT": "UNSAFE_PORT",
             "BLOCKED_BY_CLIENT": "BLOCKED", "BLOCKED_BY_RESPONSE": "BLOCKED", "INVALID_RESPONSE": "INVALID_RESPONSE"}
_CRASH = ("Route is already handled", "Target crashed", "Page crashed", "browser has disconnected", "Browser has been closed", "Browser closed",
          "Target page, context or browser has been closed", "Connection closed", "has been closed", "BrowserCrashed",
          "Execution context was destroyed")
_TEMP_NAV = ("net::ERR_ABORTED", "Navigation interrupted", "frame was detached", "Frame was detached", "interrupted by another navigation")


class HTTPStatusError(Exception):
    def __init__(self, status: int, raw: dict | None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.raw = raw


def classify_error(exc: BaseException) -> tuple[str, bool]:
    """Return (error_code, retryable)."""
    if isinstance(exc, security.TargetBlocked):
        return exc.code, False
    if isinstance(exc, HTTPStatusError):
        if exc.status == 429:
            return "RATE_LIMITED", True
        return ("5XX", True) if exc.status >= 500 else (f"HTTP_{exc.status}", False)
    if isinstance(exc, BrowserCrashed):
        return "BROWSER_CRASH", True
    if isinstance(exc, (PWTimeout, asyncio.TimeoutError, TimeoutError)):
        return "TIMEOUT", True
    msg = str(exc)
    if any(s in msg for s in _CRASH):
        return "BROWSER_CRASH", True
    if any(s in msg for s in _TEMP_NAV):
        return "TEMPORARY_NAVIGATION_ERROR", True
    if _NET_RETRY.search(msg):
        return "NETWORK_ERROR", True
    m = re.search(r"net::ERR_([A-Z0-9_]+)", msg)
    if m:
        for k, code in _NET_PERM.items():
            if m.group(1).startswith(k):
                return code, False
        return f"NET_{m.group(1)}", False
    if "Timeout" in msg:
        return "TIMEOUT", True
    return "UNKNOWN_ERROR", False


def backoff_s(attempt: int, cfg=settings) -> float:
    base = cfg.retry_backoff_base_ms * (2 ** (attempt - 1))
    return min(cfg.retry_backoff_max_ms, base) * (0.5 + random.random() / 2) / 1000


def _strip_hash(u: str) -> str:
    return u.split("#", 1)[0]


async def inspect_url(pool: BrowserPool, url: str, cfg=settings, allowed_domains: list[str] | None = None,
                      cancel: asyncio.Event | None = None) -> dict:
    """Load one URL in a fresh context and return the raw capture."""
    ga_requests: list[dict] = []
    tag_requests: list[dict] = []
    ga_overflow = 0
    timings: dict[str, float] = {}

    async def on_ga(route):
        nonlocal ga_overflow
        req = route.request
        if len(ga_requests) < cfg.max_ga_requests_per_page:
            try:
                body = req.post_data
            except Exception:
                body = None
            ga_requests.append({"url": req.url, "body": body, "method": req.method, "resource_type": req.resource_type,
                                "timestamp_ms": time.time() * 1000, "_req": req})
        else:
            ga_overflow += 1
        try:
            await route.continue_()
        except PWError:
            pass

    async def on_tag(route):
        req = route.request
        tag_requests.append({"url": req.url, "timestamp_ms": time.time() * 1000, "_req": req})
        try:
            await route.fallback()  # let the resource policy / network handle it
        except PWError:
            pass

    async with pool.context(on_ga=on_ga, on_tag=on_tag) as (ctx, page):
        crashed = asyncio.Event()
        page.on("crash", lambda _p: crashed.set())
        page.on("dialog", lambda d: asyncio.ensure_future(_dismiss(d)))
        ctx.on("page", lambda p: asyncio.ensure_future(_close_popup(p, page)))
        nav_state = {"navigated": False, "nav_at": None, "doc_done": False}
        redirect_block: list[security.TargetBlocked] = []

        guard_on = cfg.ssrf_check_redirects and (not cfg.allow_private_targets or bool(allowed_domains))
        if guard_on:
            async def nav_guard(route):
                """Validate the main document *and every redirect hop* before the browser requests it.

                Playwright does not route redirect hops, so the document is fetched here with
                ``max_redirects=0``; a 3xx chain is walked and each Location is checked (SSRF + project
                domains) before the redirect response is handed to the browser to follow."""
                try:
                    req = route.request
                    if req.is_navigation_request() and req.frame == page.main_frame and not nav_state["doc_done"]:
                        try:
                            await security.check_target(req.url, allowed_domains)
                            resp = await route.fetch(max_redirects=0, timeout=cfg.crawl_timeout_ms)
                            hop, cur, hops = resp.headers.get("location"), req.url, 0
                            while hop and 300 <= (resp.status if hops == 0 else r2.status) < 400 and hops < 10:
                                cur = urljoin(cur, hop)
                                await security.check_target(cur, allowed_domains)
                                r2 = await ctx.request.fetch(cur, method="GET", max_redirects=0, timeout=cfg.crawl_timeout_ms)
                                hop, hops = r2.headers.get("location"), hops + 1
                                await r2.dispose()
                        except security.TargetBlocked as exc:
                            redirect_block.append(exc)
                            await route.abort("blockedbyclient")
                            return
                        await route.fulfill(response=resp)
                        return
                    if not req.is_navigation_request() and not nav_state["doc_done"]:
                        # Subresources start once the document is resolved: stop intercepting so
                        # later requests never round-trip to Python.
                        nav_state["doc_done"] = True
                        asyncio.ensure_future(_safe_unroute(page, nav_guard))
                    await route.fallback()
                except PWError:
                    pass  # page closed / crashed mid-request
            await page.route("**/*", nav_guard)

        t0 = time.perf_counter()
        nav_task = asyncio.ensure_future(page.goto(url, wait_until="domcontentloaded", timeout=cfg.crawl_timeout_ms))
        crash_task = asyncio.ensure_future(crashed.wait())
        done, _ = await asyncio.wait({nav_task, crash_task}, return_when=asyncio.FIRST_COMPLETED)
        crash_task.cancel()
        if nav_task not in done:
            nav_task.cancel()
            raise BrowserCrashed("page crashed during navigation")
        try:
            response = nav_task.result()
        except PWError:
            if redirect_block:
                raise redirect_block[0]
            raise
        if guard_on and not nav_state["doc_done"]:
            nav_state["doc_done"] = True
            await _safe_unroute(page, nav_guard)
        if redirect_block:
            raise redirect_block[0]
        timings["navigation_ms"] = (time.perf_counter() - t0) * 1000
        metrics.observe("stage_navigation_ms", timings["navigation_ms"])
        status = response.status if response else None
        main_url = _strip_hash(page.url)

        def on_nav(frame):
            if frame == page.main_frame and _strip_hash(frame.url) != main_url and not nav_state["navigated"]:
                nav_state["navigated"] = True
                nav_state["nav_at"] = time.time() * 1000
        page.on("framenavigated", on_nav)

        # ---- load + adaptive observation window (DL_CAPTURE / GA_CAPTURE) ----
        t1 = time.perf_counter()
        with stage("DL_CAPTURE", log, url=url):
            try:
                await page.wait_for_load_state("load", timeout=cfg.load_timeout_ms)
            except PWTimeout:
                timings["load_timed_out"] = 1
            if cfg.network_idle_timeout_ms > 0:
                try:
                    await page.wait_for_load_state("networkidle", timeout=cfg.network_idle_timeout_ms)
                except PWTimeout:
                    pass
            await _observe(page, ga_requests, cfg, t0, crashed, cancel)
        timings["observe_ms"] = (time.perf_counter() - t1) * 1000
        if crashed.is_set():
            raise BrowserCrashed("page crashed while observing")
        pre_probe = await _snapshot(page, cfg)

        # ---- safe interaction probe ----
        probes: list[dict] = []
        snap = pre_probe
        if cfg.probe_enabled and cfg.max_probes > 0 and pre_probe is not None and not (cancel and cancel.is_set()):
            t2 = time.perf_counter()
            with stage("PROBE", log, url=url):
                probes = await _probe(page, cfg, nav_state, ga_requests, crashed)
                if any(p.get("decision") == "CLICKED" for p in probes) and not nav_state["navigated"]:
                    await _observe(page, ga_requests, cfg, None, crashed, cancel, quiet_only=True,
                                   quiet_ms=cfg.post_probe_quiet_ms, max_ms=cfg.post_probe_quiet_ms * 4)
            timings["probe_ms"] = (time.perf_counter() - t2) * 1000
            if not nav_state["navigated"]:
                snap = await _snapshot(page, cfg) or pre_probe
        t3 = time.perf_counter()
        with stage("GA_CAPTURE", log, url=url):
            if nav_state["navigated"] and nav_state["nav_at"]:
                ga_requests = [r for r in ga_requests if r["timestamp_ms"] <= nav_state["nav_at"]]

            async def status_of(r):
                try:
                    resp = await asyncio.wait_for(r["_req"].response(), cfg.ga_response_timeout_ms / 1000)
                    r["status"] = resp.status if resp else None
                except Exception:
                    r["status"] = None
                r.pop("_req", None)
            await asyncio.gather(*(status_of(r) for r in ga_requests + tag_requests))
        timings["extraction_ms"] = (time.perf_counter() - t3) * 1000
        metrics.observe("stage_extraction_ms", timings["extraction_ms"] + timings["observe_ms"])
        title = (snap or {}).get("title") or ""
        final_url = page.url

    raw = {"url": url, "final_url": final_url, "status_code": status, "title": title, "snapshot": snap or {},
           "ga_requests": ga_requests, "tag_requests": tag_requests, "probes": probes, "ga_overflow": ga_overflow,
           "navigated_during_probe": nav_state["navigated"], "timings": timings}
    if status is not None and (status >= 500 or status == 429):
        raise HTTPStatusError(status, raw)
    return raw


async def _safe_unroute(page, handler) -> None:
    try:
        await page.unroute("**/*", handler)
    except PWError:
        pass


async def _dismiss(dialog) -> None:
    try:
        await dialog.dismiss()
    except PWError:
        pass


async def _close_popup(p, main) -> None:
    if p is not main:
        try:
            await p.close()
        except PWError:
            pass


async def _snapshot(page, cfg) -> dict | None:
    try:
        return await asyncio.wait_for(page.evaluate(SNAPSHOT_JS), cfg.interaction_timeout_ms * 2 / 1000)
    except (PWError, asyncio.TimeoutError):
        return None


async def _observe(page, ga_requests, cfg, t0, crashed, cancel, quiet_only: bool = False,
                   quiet_ms: float | None = None, max_ms: float | None = None, poll_ms: float | None = None) -> None:
    """Return once DL/gtag/interaction records and GA hits have been unchanged for the quiet window."""
    start = time.perf_counter() if (t0 is None or quiet_only) else t0
    min_s = 0 if quiet_only else cfg.effective_observe_min_ms() / 1000
    quiet_s = (quiet_ms if quiet_ms is not None else cfg.observe_quiet_ms) / 1000
    max_s = (max_ms if max_ms is not None else (cfg.observe_quiet_ms * 3 if quiet_only else cfg.observe_max_ms)) / 1000
    poll_s = (poll_ms if poll_ms is not None else cfg.observe_poll_ms) / 1000
    last_sig, last_change = None, time.perf_counter()
    while True:
        now = time.perf_counter()
        if crashed.is_set() or (cancel and cancel.is_set()):
            return
        try:
            act = await asyncio.wait_for(page.evaluate(ACTIVITY_JS), 2)
        except (PWError, asyncio.TimeoutError):
            act = -2
        sig = (act, len(ga_requests))
        if sig != last_sig:
            last_sig, last_change = sig, now
        elapsed = now - start
        if elapsed >= max_s or (elapsed >= min_s and now - last_change >= quiet_s):
            return
        await asyncio.sleep(poll_s)


async def _probe(page, cfg, nav_state, ga_requests, crashed) -> list[dict]:
    try:
        cands = await asyncio.wait_for(page.evaluate(PROBE_CANDIDATES_JS, [cfg.max_probes, cfg.max_recorded_probe_candidates]),
                                       cfg.interaction_timeout_ms / 1000)
    except (PWError, asyncio.TimeoutError) as exc:
        return [{"decision": "FAILED", "reason": f"candidate scan failed: {str(exc)[:120]}"}]
    for d in cands:
        if d.get("decision") != "CANDIDATE":
            continue
        if nav_state["navigated"]:
            d.update(decision="SKIPPED", reason="PAGE_NAVIGATED")
            continue
        pid = f"probe-{d['index']}"
        d["probe_id"] = pid
        try:
            await page.evaluate("id => { window.__DL_PROBE__ = id }", pid)
            handle = await page.evaluate_handle(PROBE_ELEMENT_JS, d["index"])
            el = handle.as_element()
            if el is None:
                d.update(decision="FAILED", reason="ELEMENT_GONE")
                continue
            d["timestamp_ms"] = time.time() * 1000
            await el.click(timeout=cfg.interaction_timeout_ms, no_wait_after=True)
            d["decision"] = "CLICKED"
            # settle: return as soon as the click's pushes/hits have stopped arriving (<= probe_wait_ms)
            await _observe(page, ga_requests, cfg, None, crashed, None, quiet_only=True,
                           quiet_ms=cfg.probe_settle_ms, max_ms=cfg.probe_wait_ms, poll_ms=50)
        except PWTimeout:
            d.update(decision="FAILED", reason="CLICK_TIMEOUT")
        except PWError as exc:
            d.update(decision="FAILED", reason=f"CLICK_ERROR: {str(exc).splitlines()[0][:120]}")
        finally:
            try:
                await page.evaluate("() => { window.__DL_PROBE__ = null }")
            except PWError:
                pass
        if nav_state["navigated"]:
            d["navigated"] = True
    for d in cands:
        if d.get("decision") == "CANDIDATE":
            d.update(decision="SKIPPED", reason="NOT_REACHED")
    return cands


async def crawl_url(pool: BrowserPool, url: str, cfg=settings, *, job_id=None, url_id=None, project_id: int = 1,
                    allowed_domains: list[str] | None = None, cancel: asyncio.Event | None = None,
                    limiter=None) -> dict:
    """Crawl with retries; returns a persistence bundle (never raises for URL-level failures)."""
    t_start = time.perf_counter()
    last_exc: BaseException | None = None
    code, attempt, raw_for_record = None, 0, None
    try:
        await security.check_target(url, allowed_domains)
    except security.TargetBlocked as exc:
        log.info("target skipped", extra={"job_id": job_id, "url": url, "stage": "CRAWL", "status": "skipped", "error_code": exc.code})
        metrics.inc("urls_skipped")
        return {"job_id": job_id, "url_id": url_id, "project_id": project_id, "url": url, "attempts": 0, "state": "SKIPPED",
                "error": str(exc), "error_code": exc.code, "analysis": None, "duration_ms": 0}
    crash_budget = 2  # browser crashes are not the URL's fault: they get their own retry budget (US-28)
    attempt = 0
    retries_used = 0
    while True:
        attempt += 1
        if cancel and cancel.is_set():
            return {"job_id": job_id, "url_id": url_id, "project_id": project_id, "url": url, "attempts": attempt - 1,
                    "state": "CANCELLED", "cancelled": True, "analysis": None}
        try:
            async with asyncio.timeout(cfg.url_deadline_ms / 1000):
                # In-flight pages are allowed to finish normally on cancel (the job runner
                # terminates them after a grace period), so evidence is never cut short.
                raw = await inspect_url(pool, url, cfg, allowed_domains, None)
            code = None
            break
        except BaseException as exc:  # noqa: BLE001 - classified below
            if isinstance(exc, asyncio.CancelledError):
                raise
            last_exc = exc
            code, retry = classify_error(exc)
            if isinstance(exc, HTTPStatusError):
                raw_for_record = exc.raw
            if code == "BROWSER_CRASH":
                await pool.mark_crashed()
            log.warning("attempt failed", extra={"job_id": job_id, "url": url, "stage": "CRAWL", "status": "error",
                                                 "error_code": code, "retry_count": attempt - 1, "reason": str(exc)[:300]})
            if limiter:
                limiter.record(False, None)
            if code == "BROWSER_CRASH" and crash_budget > 0:
                crash_budget -= 1
            elif not retry or retries_used >= cfg.crawl_retries:
                break
            else:
                retries_used += 1
            metrics.inc("retries")
            await asyncio.sleep(backoff_s(min(attempt, 4), cfg))
    duration = (time.perf_counter() - t_start) * 1000
    metrics.observe("url_duration_ms", duration)
    metrics.inc("urls_processed")
    bundle = {"job_id": job_id, "url_id": url_id, "project_id": project_id, "url": url, "attempts": attempt,
              "duration_ms": round(duration, 1)}
    if code is None:
        if limiter:
            limiter.record(True, raw["timings"].get("navigation_ms"))
        raw["expected_measurement_id"] = ga_config.expected_measurement_id()
        with stage("ANALYSIS", log, url=url):
            analysis = await asyncio.to_thread(analyze_page, raw, cfg)
        status = raw.get("status_code") or 0
        bundle.update(analysis=analysis, timings=raw["timings"], state="COMPLETED" if status < 400 else "FAILED",
                      error_code=None if status < 400 else f"HTTP_{status}", status_code=status)
        metrics.inc("urls_completed" if status < 400 else "urls_failed")
        metrics.inc("dl_events", analysis["counts"]["dl_total"])
        metrics.inc("ga_events", analysis["counts"]["ga"])
        metrics.inc("issues", analysis["counts"]["issues"])
        return bundle
    metrics.inc("urls_failed")
    bundle.update(state="FAILED", error=f"{type(last_exc).__name__}: {str(last_exc)[:1500]}", error_code=code,
                  status_code=getattr(last_exc, "status", None))
    if raw_for_record is not None:  # keep evidence of persistent 5xx pages
        bundle["analysis"] = await asyncio.to_thread(analyze_page, raw_for_record, cfg)
        bundle["timings"] = raw_for_record.get("timings", {})
    return bundle
