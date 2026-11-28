"""URL ingestion (US-02 / US-03 / US-37).

* CSV is parsed as a stream (``csv.reader`` over a text wrapper of the spooled
  upload) and inserted in batches - the file is never loaded whole.
* Every row is validated and normalized *before* deduplication, so
  ``https://Example.com/page/`` and ``https://example.com/page#top`` collapse.
* Blank rows are ignored; malformed rows are counted and sampled but never stop
  the import.
* Duplicates are counted both inside the file and against URLs already stored.
* Progress is persisted in ``url_imports`` and exposed via the API.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from typing import BinaryIO, Iterable, Iterator

from .config import settings
from .security import TargetBlocked, check_static
from .urlnorm import InvalidURL, NormalizationPolicy, normalize_url

URL_HEADERS = {"url", "urls", "link", "address", "page", "page_url", "loc", "href"}
BATCH = 1000
MAX_ERROR_SAMPLES = 50


class ImportRejected(ValueError):
    pass


class CountingReader(io.RawIOBase):
    """Wrap a binary file to count bytes read (progress) and enforce a size limit."""

    def __init__(self, raw: BinaryIO, limit: int):
        self.raw, self.limit, self.count = raw, limit, 0

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        data = self.raw.read(len(b))
        n = len(data)
        self.count += n
        if self.count > self.limit:
            raise ImportRejected(f"file exceeds the {self.limit // 2**20} MB import limit")
        if n and b"\x00" in data:
            raise ImportRejected("file looks binary (NUL bytes); expected a UTF-8 CSV")
        b[:n] = data
        return n


def validate_upload(filename: str | None, content_type: str | None, head: bytes) -> None:
    name = (filename or "").lower()
    if name and not name.endswith((".csv", ".txt", ".tsv")):
        raise ImportRejected("only .csv, .tsv or .txt files are accepted")
    if content_type and not any(t in content_type for t in ("csv", "text", "excel", "octet-stream")):
        raise ImportRejected(f"unsupported content type {content_type}")
    if b"\x00" in head[:4096]:
        raise ImportRejected("file looks binary; expected a UTF-8 CSV")
    if head.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"%PDF")):
        raise ImportRejected("spreadsheets/PDFs are not supported; export as CSV")


class ImportStats:
    def __init__(self) -> None:
        self.total_rows = self.valid = self.invalid = self.duplicates = self.accepted = self.blank = 0
        self.errors: list[dict] = []
        self._seen: set[bytes] = set()

    def error(self, row: int, value: str, reason: str) -> None:
        self.invalid += 1
        if len(self.errors) < MAX_ERROR_SAMPLES:
            self.errors.append({"row": row, "value": value[:200], "reason": reason})

    def as_dict(self) -> dict:
        return {"total_rows": self.total_rows, "valid_urls": self.valid, "invalid_urls": self.invalid,
                "duplicates": self.duplicates, "accepted_urls": self.accepted, "blank_rows": self.blank,
                "errors": self.errors}


def iter_csv_urls(text: Iterable[str], stats: ImportStats) -> Iterator[tuple[int, str]]:
    """Yield (row_number, raw_url) from a CSV stream, detecting the URL column."""
    reader = csv.reader(text)
    col: int | None = None
    row_no = 0
    while True:
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            row_no += 1
            stats.total_rows += 1
            stats.error(row_no, "", f"malformed CSV row: {exc}")
            continue
        row_no += 1
        if col is None:
            lowered = [c.strip().lower().lstrip("﻿") for c in row]
            hdr = next((i for i, c in enumerate(lowered) if c in URL_HEADERS), None)
            if hdr is not None:
                col = hdr
                continue  # header row
            col = next((i for i, c in enumerate(row) if "." in c or "://" in c), 0)  # headerless file
        stats.total_rows += 1
        if not row or all(not c.strip() for c in row):
            stats.blank += 1
            stats.total_rows -= 1
            continue
        if col >= len(row) or not row[col].strip():
            stats.error(row_no, ",".join(row), "URL column is empty")
            continue
        yield row_no, row[col]


def prepare(rows: Iterable[tuple[int, str]], stats: ImportStats, allowed_domains: list[str] | None) -> Iterator[tuple[str, str]]:
    """Validate + normalize + in-file dedupe. Yields (normalized, original)."""
    policy = NormalizationPolicy.from_settings(settings)
    for row_no, raw in rows:
        try:
            norm = normalize_url(raw, policy)
            check_static(norm, allowed_domains)
        except (InvalidURL, TargetBlocked) as exc:
            stats.error(row_no, raw, getattr(exc, "reason", None) or getattr(exc, "code", "") or str(exc))
            continue
        stats.valid += 1
        h = hashlib.blake2b(norm.encode(), digest_size=12).digest()  # 12 bytes/url instead of the whole string
        if h in stats._seen:
            stats.duplicates += 1
            continue
        stats._seen.add(h)
        yield norm, raw.strip()


def insert_batch(conn, project_id: int, batch: list[tuple[str, str]], stats: ImportStats) -> None:
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO urls(project_id,url,original_url) VALUES(?,?,?)",
                     [(project_id, n, o) for n, o in batch])
    added = conn.total_changes - before
    stats.accepted += added
    stats.duplicates += len(batch) - added  # already present from an earlier import


def run_import(conn, project_id: int, rows: Iterable[tuple[str, str]], stats: ImportStats, import_id: int | None = None,
               progress=None) -> ImportStats:
    """Synchronous import loop executed on the writer thread / a worker thread."""
    batch: list[tuple[str, str]] = []
    for item in rows:
        batch.append(item)
        if len(batch) >= BATCH:
            conn.execute("BEGIN IMMEDIATE")
            insert_batch(conn, project_id, batch, stats)
            if import_id is not None:
                _progress(conn, import_id, stats, progress() if progress else None)
            conn.execute("COMMIT")
            batch.clear()
        if stats.total_rows > settings.max_csv_rows:
            raise ImportRejected(f"more than {settings.max_csv_rows} rows")
    conn.execute("BEGIN IMMEDIATE")
    if batch:
        insert_batch(conn, project_id, batch, stats)
    if import_id is not None:
        _progress(conn, import_id, stats, progress() if progress else None, done=True)
    conn.execute("COMMIT")
    return stats


def _progress(conn, import_id: int, s: ImportStats, bytes_read: int | None, done: bool = False) -> None:
    conn.execute("UPDATE url_imports SET total_rows=?,valid_urls=?,invalid_urls=?,duplicates=?,accepted_urls=?,blank_rows=?,"
                 "errors_json=?,bytes_read=COALESCE(?,bytes_read),status=?,finished_at=CASE WHEN ? THEN CURRENT_TIMESTAMP END WHERE id=?",
                 (s.total_rows, s.valid, s.invalid, s.duplicates, s.accepted, s.blank, json.dumps(s.errors), bytes_read,
                  "COMPLETED" if done else "RUNNING", 1 if done else 0, import_id))
