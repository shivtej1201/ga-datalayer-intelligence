"""Shared API helpers: pagination, whitelisted sorting/filtering, caching (US-22)."""
from __future__ import annotations

import time
from typing import Any, Iterable

from fastapi import HTTPException, Query

from ..writer import writer

MAX_LIMIT = 1000
_cache: dict[tuple, tuple[int, float, Any]] = {}
CACHE_MAX_AGE_S = 2.0


class Page:
    def __init__(self, limit: int = Query(100, ge=1, le=MAX_LIMIT), offset: int = Query(0, ge=0, le=10_000_000)):
        self.limit, self.offset = limit, offset


def order_clause(sort: str | None, allowed: dict[str, str], default: str) -> str:
    """``sort=-health_score`` -> ``ORDER BY p.health_score DESC``. Unknown columns are rejected."""
    if not sort:
        return f"ORDER BY {default}"
    parts = []
    for token in sort.split(","):
        token = token.strip()
        desc = token.startswith("-")
        key = token.lstrip("-+")
        if key not in allowed:
            raise HTTPException(400, f"unsupported sort field '{key}'. Allowed: {', '.join(sorted(allowed))}")
        parts.append(f"{allowed[key]} {'DESC' if desc else 'ASC'}")
    return "ORDER BY " + ", ".join(parts) + f", {default.split()[0]} DESC"


class Where:
    def __init__(self) -> None:
        self.clauses: list[str] = []
        self.params: list[Any] = []

    def add(self, clause: str, *params: Any) -> "Where":
        self.clauses.append(clause)
        self.params.extend(params)
        return self

    def eq(self, col: str, value: Any) -> "Where":
        if value is not None and value != "":
            self.add(f"{col}=?", value)
        return self

    def in_(self, col: str, csv_values: str | None) -> "Where":
        if csv_values:
            vals = [v.strip() for v in csv_values.split(",") if v.strip()]
            if vals:
                self.add(f"{col} IN ({','.join('?' * len(vals))})", *vals)
        return self

    def like(self, cols: Iterable[str], q: str | None) -> "Where":
        if q:
            cols = list(cols)
            self.add("(" + " OR ".join(f"{c} LIKE ?" for c in cols) + ")", *[f"%{q}%"] * len(cols))
        return self

    def sql(self) -> str:
        return ("WHERE " + " AND ".join(self.clauses)) if self.clauses else ""


async def paged(conn, select: str, frm: str, where: Where, order: str, page: Page, count: bool = True) -> dict:
    rows = await (await conn.execute(f"SELECT {select} FROM {frm} {where.sql()} {order} LIMIT ? OFFSET ?",
                                     (*where.params, page.limit, page.offset))).fetchall()
    items = [dict(r) for r in rows]
    out = {"items": items, "limit": page.limit, "offset": page.offset,
           "next_offset": page.offset + len(items) if len(items) == page.limit else None}
    if count:
        out["total"] = (await (await conn.execute(f"SELECT COUNT(*) FROM {frm} {where.sql()}", where.params)).fetchone())[0]
    return out


async def cached(key: tuple, compute) -> Any:
    """Cache stable aggregates until the writer commits new data (max 2 s stale while crawling)."""
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and (hit[0] == writer.generation or now - hit[1] < CACHE_MAX_AGE_S):
        return hit[2]
    val = await compute()
    _cache[key] = (writer.generation, now, val)
    if len(_cache) > 256:
        for k in list(_cache)[:128]:
            _cache.pop(k, None)
    return val


def clear_cache() -> None:
    _cache.clear()
