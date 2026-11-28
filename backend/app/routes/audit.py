import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from .. import db as dbmod
from .common import Page, Where, cached, order_clause, paged

router = APIRouter()

PAGE_LIST_COLS = ("p.id, p.job_id, p.url_id, p.project_id, p.url, p.status_code, p.final_url, p.title, p.attempts, p.health_score, "
                  "p.error, p.error_code, p.duration_ms, p.gtm_status, p.measurement_ids, p.dl_count, p.ga_count, p.issue_count, "
                  "p.matched_count, p.mismatch_count, p.unmatched_count, p.critical_count, p.ecommerce_count, p.created_at")
PAGE_SORT = {k: f"p.{k}" for k in ("id", "url", "health_score", "dl_count", "ga_count", "issue_count", "critical_count",
                                   "duration_ms", "status_code", "created_at", "matched_count", "unmatched_count")}


def _scope(alias: str, job_id: int | None, project_id: int | None) -> Where:
    return Where().eq(f"{alias}.job_id", job_id).eq(f"{alias}.project_id", project_id)


@router.get("/summary")
async def summary(job_id: int | None = None, project_id: int | None = None):
    async def compute():
        w = _scope("p", job_id, project_id)
        async with dbmod.read_db() as c:
            r = await (await c.execute(
                "SELECT COUNT(*) pages, COALESCE(SUM(p.dl_count),0) dl_events, COALESCE(SUM(p.ga_count),0) ga_observations, "
                "COALESCE(SUM(p.matched_count),0) matched, COALESCE(SUM(p.unmatched_count),0) unmatched, "
                "COALESCE(SUM(p.mismatch_count),0) mismatch, COALESCE(SUM(p.issue_count),0) issues, "
                "COALESCE(SUM(p.critical_count),0) critical_issues, COALESCE(AVG(p.health_score),0) avg_health, "
                "SUM(CASE WHEN p.error_code IS NOT NULL THEN 1 ELSE 0 END) failed_pages "
                f"FROM pages p {w.sql()}", w.params)).fetchone()
            out = dict(r)
            uw = Where().eq("project_id", project_id)
            if job_id:
                out["urls"] = (await (await c.execute("SELECT COUNT(*) FROM job_urls WHERE job_id=?", (job_id,))).fetchone())[0]
            else:
                out["urls"] = (await (await c.execute(f"SELECT COUNT(*) FROM urls {uw.sql()}", uw.params)).fetchone())[0]
            iw = Where().add("i.severity='HIGH'")
            if job_id or project_id:
                iw.add(f"i.page_id IN (SELECT p.id FROM pages p {w.sql()})", *w.params)
            out["high_issues"] = (await (await c.execute(f"SELECT COUNT(*) FROM issues i {iw.sql()}", iw.params)).fetchone())[0]
        out["avg_health"] = round(out["avg_health"] or 0, 1)
        out["failed_pages"] = out["failed_pages"] or 0
        return out
    return await cached(("summary", job_id, project_id), compute)


@router.get("/mappings")
async def mappings(page: Page = Depends(), limit: int = Query(200, ge=1, le=1000), job_id: int | None = None,
                   project_id: int | None = None, page_id: int | None = None, status: str | None = None,
                   direction: str | None = "DL_TO_GA", event_name: str | None = None, q: str | None = None, sort: str | None = None):
    page.limit = limit
    w = _scope("p", job_id, project_id).eq("em.page_id", page_id).in_("em.status", status).in_("em.direction", direction)
    w.like(["em.dl_event_name", "em.ga_event_name"], q)
    if event_name:
        w.add("em.normalized_event_name=?", "".join(ch for ch in event_name.lower() if ch.isalnum()))
    order = order_clause(sort, {"id": "em.id", "status": "em.status", "confidence": "em.confidence", "event": "em.dl_event_name",
                                "time_delta_ms": "em.time_delta_ms"}, "em.id DESC")
    async with dbmod.read_db() as c:
        return await paged(c, "em.*, p.url", "event_mappings em JOIN pages p ON p.id=em.page_id", w, order, page)


@router.get("/pages")
async def pages(page: Page = Depends(), job_id: int | None = None, project_id: int | None = None, q: str | None = None,
                min_health: float | None = None, max_health: float | None = None, gtm_status: str | None = None,
                has_issues: bool | None = None, failed: bool | None = None, sort: str | None = None):
    w = _scope("p", job_id, project_id).like(["p.url", "p.title"], q).in_("p.gtm_status", gtm_status)
    if min_health is not None:
        w.add("p.health_score>=?", min_health)
    if max_health is not None:
        w.add("p.health_score<=?", max_health)
    if has_issues is not None:
        w.add("p.issue_count>0" if has_issues else "p.issue_count=0")
    if failed is not None:
        w.add("p.error_code IS NOT NULL" if failed else "p.error_code IS NULL")
    async with dbmod.read_db() as c:
        return await paged(c, PAGE_LIST_COLS, "pages p", w, order_clause(sort, PAGE_SORT, "p.id DESC"), page)


@router.get("/issues")
async def issues(page: Page = Depends(), job_id: int | None = None, project_id: int | None = None, page_id: int | None = None,
                 severity: str | None = None, issue_code: str | None = None, event_name: str | None = None, q: str | None = None,
                 sort: str | None = None, include_evidence: bool = False):
    w = Where().eq("i.page_id", page_id).in_("i.severity", severity).in_("i.issue_code", issue_code).eq("i.event_name", event_name)
    w.like(["i.title", "i.description", "p.url"], q)
    if job_id is not None:
        w.add("p.job_id=?", job_id)
    if project_id is not None:
        w.add("i.project_id=?", project_id)
    sev_order = "CASE i.severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 WHEN 'LOW' THEN 3 ELSE 4 END"
    order = order_clause(sort, {"id": "i.id", "severity": sev_order, "issue_code": "i.issue_code", "event": "i.event_name",
                                "occurrences": "i.occurrences"}, "i.id DESC")
    cols = "i.id, i.page_id, i.severity, i.issue_code, i.title, i.description, i.event_name, i.parameter, i.occurrences, p.url" + \
           (", i.evidence_json" if include_evidence else "")
    async with dbmod.read_db() as c:
        return await paged(c, cols, "issues i JOIN pages p ON p.id=i.page_id", w, order, page)


@router.get("/issues/summary")
async def issues_summary(job_id: int | None = None, project_id: int | None = None):
    async def compute():
        w = _scope("p", job_id, project_id)
        async with dbmod.read_db() as c:
            rows = await (await c.execute(
                f"SELECT i.issue_code, i.severity, COUNT(*) n, COUNT(DISTINCT i.page_id) pages FROM issues i JOIN pages p ON p.id=i.page_id "
                f"{w.sql()} GROUP BY i.issue_code, i.severity ORDER BY n DESC", w.params)).fetchall()
        items = [dict(r) for r in rows]
        by_sev: dict[str, int] = {}
        for r in items:
            by_sev[r["severity"]] = by_sev.get(r["severity"], 0) + r["n"]
        return {"items": items, "by_severity": by_sev}
    return await cached(("issues_summary", job_id, project_id), compute)


@router.get("/page/{page_id}")
async def page_detail(page_id: int):
    """Full page evidence in one response (v0.5 contract). The dashboard uses /api/pages/{id}/<section>."""
    async with dbmod.read_db() as c:
        page = await (await c.execute("SELECT * FROM pages WHERE id=?", (page_id,))).fetchone()
        if not page:
            return {"error": "not_found"}

        async def allq(q):
            return [dict(r) for r in await (await c.execute(q, (page_id,))).fetchall()]
        return {"page": dict(page),
                "data_layer": await allq("SELECT * FROM dl_events WHERE page_id=? ORDER BY id"),
                "ga": await allq("SELECT * FROM ga_observations WHERE page_id=? ORDER BY id"),
                "mappings": await allq("SELECT * FROM event_mappings WHERE page_id=? ORDER BY id"),
                "issues": await allq("SELECT * FROM issues WHERE page_id=? ORDER BY id"),
                "signals": await allq("SELECT * FROM tech_signals WHERE page_id=? ORDER BY id"),
                "timeline": await allq("SELECT * FROM event_timelines WHERE page_id=? ORDER BY timestamp_ms,id")}


@router.get("/report")
async def report(job_id: int | None = None, project_id: int | None = None):
    """Audit summary report (US-36)."""
    async def compute():
        w = _scope("p", job_id, project_id)
        ok = Where()
        ok.clauses, ok.params = list(w.clauses) + ["p.error_code IS NULL"], list(w.params)
        async with dbmod.read_db() as c:
            agg = dict(await (await c.execute(
                "SELECT COUNT(*) processed, SUM(CASE WHEN p.error_code IS NOT NULL THEN 1 ELSE 0 END) failed, "
                "SUM(CASE WHEN p.error_code IS NULL AND p.dl_count>0 THEN 1 ELSE 0 END) dl_pages, "
                "SUM(CASE WHEN p.error_code IS NULL AND p.ga_count>0 THEN 1 ELSE 0 END) ga_pages, "
                "SUM(CASE WHEN p.error_code IS NULL AND p.gtm_status='DETECTED' THEN 1 ELSE 0 END) gtm_pages, "
                "SUM(CASE WHEN p.error_code IS NULL AND COALESCE(p.measurement_ids,'')!='' THEN 1 ELSE 0 END) mid_pages, "
                "SUM(CASE WHEN p.error_code IS NULL THEN 1 ELSE 0 END) ok_pages, "
                "COALESCE(SUM(p.matched_count),0) matched, COALESCE(SUM(p.unmatched_count),0) unmatched, "
                "COALESCE(SUM(p.mismatch_count),0) mismatched, COALESCE(SUM(p.critical_count),0) critical, "
                "COALESCE(SUM(p.dl_count),0) dl_events, COALESCE(SUM(p.ga_count),0) ga_events, "
                "AVG(CASE WHEN p.error_code IS NULL THEN p.health_score END) avg_health FROM pages p " + w.sql(), w.params)).fetchone())
            if job_id:
                total = (await (await c.execute("SELECT COUNT(*) FROM job_urls WHERE job_id=?", (job_id,))).fetchone())[0]
                job = await (await c.execute("SELECT * FROM crawl_jobs WHERE id=?", (job_id,))).fetchone()
            else:
                uw = Where().eq("project_id", project_id)
                total = (await (await c.execute(f"SELECT COUNT(*) FROM urls {uw.sql()}", uw.params)).fetchone())[0]
                job = None
            pw = f"WHERE i.page_id IN (SELECT p.id FROM pages p {w.sql()})" if w.clauses else ""
            ecommerce = (await (await c.execute(
                f"SELECT COUNT(*) FROM issues i {pw} {'AND' if pw else 'WHERE'} (i.issue_code LIKE 'ECOMMERCE_%' OR "
                f"i.issue_code IN ('TRANSACTION_ID_MISSING','VALUE_CURRENCY_MISMATCH'))", w.params)).fetchone())[0]
            pmis = (await (await c.execute(
                "SELECT COUNT(*) FROM parameter_comparisons pc " +
                (f"WHERE pc.page_id IN (SELECT p.id FROM pages p {w.sql()}) AND " if w.clauses else "WHERE ") +
                "pc.status IN ('VALUE_MISMATCH','TYPE_MISMATCH','MISSING_IN_GA')", w.params)).fetchone())[0]
            top = [dict(r) for r in await (await c.execute(
                f"SELECT i.issue_code, i.severity, COUNT(*) n FROM issues i {pw} GROUP BY i.issue_code, i.severity "
                "ORDER BY CASE i.severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END, n DESC LIMIT 15",
                w.params)).fetchall()]
            worst = [dict(r) for r in await (await c.execute(
                f"SELECT p.id, p.url, p.health_score, p.issue_count, p.critical_count FROM pages p {ok.sql()} "
                "ORDER BY p.health_score ASC, p.critical_count DESC LIMIT 10", ok.params)).fetchall()]
        okp = agg["ok_pages"] or 0
        pct = lambda n: round(100 * (n or 0) / okp, 1) if okp else 0.0
        return {
            "scope": {"job_id": job_id, "project_id": project_id, "job_status": dict(job)["status"] if job else None},
            "total_urls": total, "processed": agg["processed"], "failed": agg["failed"] or 0,
            "data_layer_coverage": pct(agg["dl_pages"]), "ga4_coverage": pct(agg["ga_pages"]),
            "matched_events": agg["matched"], "unmatched_events": agg["unmatched"], "parameter_mismatches": pmis,
            "events_with_parameter_mismatch": agg["mismatched"], "critical_issues": agg["critical"], "ecommerce_issues": ecommerce,
            "gtm_coverage": pct(agg["gtm_pages"]), "measurement_id_coverage": pct(agg["mid_pages"]),
            "average_health_score": round(agg["avg_health"] or 0, 1), "data_layer_events": agg["dl_events"],
            "ga4_events": agg["ga_events"], "top_issues": top, "lowest_health_pages": worst,
        }
    return await cached(("report", job_id, project_id), compute)


# --------------------------------------------------------------------------- exports (US-35)
EXPORTS = {
    "pages": (PAGE_LIST_COLS + ", p.health_breakdown_json", "pages p", "p"),
    "datalayer": ("d.id, d.page_id, p.url, d.seq, d.event_name, d.normalized_event_name, d.trigger_type, d.push_source, "
                  "d.timestamp_ms, d.is_lifecycle, d.payload_truncated, d.payload_json", "dl_events d JOIN pages p ON p.id=d.page_id", "d"),
    "ga4": ("g.id, g.page_id, p.url, g.measurement_id, g.event_name, g.trigger_type, g.request_method, g.request_type, "
            "g.response_status, g.duplicate_count, g.timestamp_ms, g.params_json", "ga_observations g JOIN pages p ON p.id=g.page_id", "g"),
    "mappings": ("em.*, p.url", "event_mappings em JOIN pages p ON p.id=em.page_id", "em"),
    "parameters": ("pc.id, pc.page_id, p.url, pc.mapping_id, pc.event_name, pc.parameter_name, pc.status, pc.dl_path, pc.ga_path, "
                   "pc.dl_value_json, pc.ga_value_json, pc.dl_type, pc.ga_type", "parameter_comparisons pc JOIN pages p ON p.id=pc.page_id", "pc"),
    "issues": ("i.*, p.url", "issues i JOIN pages p ON p.id=i.page_id", "i"),
    "ecommerce": ("e.id, e.page_id, p.url, e.dl_event_id, e.event_name, e.status, e.finding_count, e.findings_json",
                  "ecommerce_checks e JOIN pages p ON p.id=e.page_id", "e"),
    "interactions": ("x.id, x.page_id, p.url, x.interaction_type, x.probe_status, x.probe_reason, x.category, x.selector, x.label, "
                     "x.timestamp_ms, x.metadata_json", "interactions x JOIN pages p ON p.id=x.page_id", "x"),
    "timeline": ("t.id, t.page_id, p.url, t.timestamp_ms, t.seq, t.event_type, t.event_name, t.source, t.ref_kind, t.ref_id, "
                 "t.related_json, t.payload_json", "event_timelines t JOIN pages p ON p.id=t.page_id", "t"),
}
ALIASES = {"data_layer": "datalayer", "dl_events": "datalayer", "ga": "ga4", "ga_observations": "ga4", "event_mapping": "mappings",
           "event_mappings": "mappings", "parameter_comparisons": "parameters"}


@router.get("/export/{kind}.csv")
async def export_csv(kind: str, job_id: int | None = None, project_id: int | None = None, page_id: int | None = None):
    kind = ALIASES.get(kind, kind)
    if kind not in EXPORTS:
        return {"error": "unsupported_export", "supported": sorted(EXPORTS)}
    cols, frm, alias = EXPORTS[kind]
    w = Where().eq("p.job_id", job_id).eq("p.project_id", project_id).eq("p.id", page_id)
    order = "ORDER BY p.id" if alias == "p" else f"ORDER BY {alias}.page_id, {alias}.id"

    async def stream():
        async with dbmod.read_db() as c:
            cur = await c.execute(f"SELECT {cols} FROM {frm} {w.sql()} {order}", w.params)
            names = [d[0] for d in cur.description]
            buf = io.StringIO()
            wr = csv.writer(buf)
            wr.writerow(names)
            while True:
                rows = await cur.fetchmany(500)
                if not rows:
                    break
                wr.writerows(tuple(r) for r in rows)
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
            if buf.tell():
                yield buf.getvalue()
            else:
                yield ""  # header-only exports still yield the header written above
    return StreamingResponse(stream(), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={kind}.csv"})


@router.get("/exports")
async def export_list():
    return {"items": [{"kind": k, "url": f"/api/audit/export/{k}.csv"} for k in EXPORTS]}
