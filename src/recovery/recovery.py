"""Durable per-session Discovery reconciliation and stage-specific recovery."""

import csv
import hashlib
from html import escape
import io
import json
import os
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from convert import HEADERS, SOURCE_FIELDS
from enrichment_queue import _connect
from merchant_store import FIELDS, digest
from scan_resources import eligible_indices

RAW_NAME = re.compile(r"(R\d+C\d+(?:Q[1-4])*)(?:\.attempt(\d+))?\.csv")
REPORTS = {
    "failed_cells": ("scan",),
    "failed_queries": ("query",),
    "failed_records": ("parse", "validate", "database"),
    "failed_exports": ("export",),
    "incomplete_records": ("enrichment",),
}


def raw_rows(path):
    """Yield stable data-row indices and source line ranges, including malformed rows."""
    with Path(path).open(encoding="utf-8-sig", errors="surrogateescape", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader, [])
        except csv.Error as exc:
            yield 0, 1, reader.line_num, None, str(exc)
            return
        good_header = (len(header) == len(set(header)) and set(SOURCE_FIELDS.values()) <= set(header))
        if not good_header and reader.line_num:
            yield None, 1, reader.line_num, None, "Không nhận dạng được tiêu đề CSV."
        index = 0
        while True:
            line = reader.line_num + 1
            try:
                values = next(reader)
            except StopIteration:
                break
            except csv.Error as exc:
                yield None, line, reader.line_num, None, str(exc)
                continue
            if (not good_header or len(values) != len(header)
                    or any(any(0xDC80 <= ord(ch) <= 0xDCFF for ch in value) for value in values)):
                yield None, line, reader.line_num, None, "CSV thiếu cột, sai số trường hoặc UTF-8 lỗi."
                continue
            yield index, line, reader.line_num, dict(zip(header, values)), ""
            index += 1


def atomic_bytes(path, data):
    path = Path(path)
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp_path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def verified_excel(path, data, expected_rows):
    with io.BytesIO(data) as stream:
        try:
            workbook = load_workbook(stream, read_only=True)
        except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
            raise ValueError("Excel không tải lại được để xác minh.") from exc
        try:
            sheet = workbook["Leads"]
            header = tuple(next(sheet.values))
            rows = sum(any(value is not None for value in row) for row in sheet.iter_rows(min_row=2, values_only=True))
            if header != HEADERS or rows != expected_rows:
                raise ValueError(f"Đối soát Excel thất bại: {rows}/{expected_rows} dòng.")
        finally:
            workbook.close()
    atomic_bytes(path, data)


def inspect_raw(path, master, run_id, bounds, shape):
    rows = list(raw_rows(path))
    valid = [(index, row) for index, _, _, row, _ in rows if row is not None]
    allowed = set(eligible_indices([row for _, row in valid], bounds, shape, 1))
    match = RAW_NAME.fullmatch(Path(path).name)
    batch = f"{run_id}:{match[1]}:{int(match[2] or 1)}"
    events = {}
    eligible = {}
    for pos, (index, row) in enumerate(valid):
        if pos in allowed and str(row.get("title") or "").strip():
            eligible[index] = row
            events[digest((batch, index, {key: value for key, value in row.items() if key in FIELDS}))] = index
    observed = master.observed_events(events)
    observed = {events[event]: value for event, value in observed.items()}
    output = []
    for index, line, end, row, error in rows:
        merchant = None
        if row is None:
            outcome = "parse_error"
        elif index in observed:
            merchant, result = observed[index]
            outcome = result if result in {"new", "updated", "duplicate"} else "validation_review"
        elif index in eligible:
            outcome = "database_pending"
        else:
            try:
                latitude, longitude = float(row["latitude"]), float(row["longitude"])
                geographic = -90 <= latitude <= 90 and -180 <= longitude <= 180 and (latitude, longitude) != (0, 0)
            except (TypeError, ValueError, KeyError):
                geographic = False
            outcome = "out_of_target" if geographic and row.get("title", "").strip() else "invalid"
        output.append(dict(index=index, line=line, end=end, merchant=merchant, outcome=outcome,
                           error=error, record=row))
    return batch, output


class RecoverySession:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.path = self.folder / "recovery.sqlite3"
        with _connect(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS raw_sources (
                    path TEXT PRIMARY KEY, cell_id TEXT, checksum TEXT, row_count INTEGER,
                    parsed_count INTEGER, metadata TEXT, checked_at REAL
                );
                CREATE TABLE IF NOT EXISTS raw_dispositions (
                    path TEXT, line INTEGER, end_line INTEGER, outcome TEXT, merchant_id INTEGER,
                    PRIMARY KEY(path,line)
                );
                CREATE TABLE IF NOT EXISTS recovery_items (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, cell_id TEXT, query_id TEXT,
                    merchant_id INTEGER, raw_path TEXT, source_line INTEGER, stage TEXT, error_type TEXT,
                    error TEXT, status TEXT, attempts INTEGER DEFAULT 0, created REAL, last_attempt REAL,
                    next_attempt REAL, recovered REAL
                );
                CREATE INDEX IF NOT EXISTS recovery_status ON recovery_items(status,next_attempt);
                CREATE TABLE IF NOT EXISTS recovery_history (
                    id INTEGER PRIMARY KEY, item_id TEXT, state TEXT, at REAL, note TEXT
                );
                CREATE TABLE IF NOT EXISTS recovery_meta (key TEXT PRIMARY KEY, value TEXT);
            """)

    def _issue(self, db, stage, error_type, error, *, cell="", path="", line=None, merchant=None, query=""):
        ident = digest((self.folder.name, cell, stage)) if stage in {"scan", "query"} else digest(
            (self.folder.name, cell, path, line, stage, query))
        result = db.execute("""INSERT OR IGNORE INTO recovery_items
            (id,session_id,cell_id,query_id,merchant_id,raw_path,source_line,stage,error_type,error,status,created)
            VALUES (?,?,?,?,?,?,?,?,?,?,'pending',?)""",
            (ident, self.folder.name, cell, query, merchant, path, line, stage, error_type, error, time.time()))
        if result.rowcount:
            db.execute("INSERT INTO recovery_history(item_id,state,at,note) VALUES (?,?,?,?)",
                       (ident, "pending", time.time(), error))
        elif stage in {"scan", "query"}:
            reopened = db.execute("""UPDATE recovery_items SET
                status=CASE WHEN attempts>=5 THEN 'exhausted' ELSE 'pending' END,
                raw_path=?,query_id=?,error_type=?,error=?
                WHERE id=? AND status IN ('scheduled','recovering')""", (path, query, error_type, error, ident))
            if reopened.rowcount:
                db.execute("""INSERT INTO recovery_history(item_id,state,at,note)
                    SELECT id,status,?,? FROM recovery_items WHERE id=?""", (time.time(), error, ident))
        elif stage == "export":
            reopened = db.execute("""UPDATE recovery_items SET status='pending',attempts=0,error=?,
                recovered=NULL,next_attempt=NULL WHERE id=? AND status='recovered'""", (error, ident))
            if reopened.rowcount:
                db.execute("INSERT INTO recovery_history(item_id,state,at,note) VALUES (?,?,?,?)",
                           (ident, "pending", time.time(), error))
        return ident

    def issue(self, stage, error_type, error, **references):
        with _connect(self.path) as db:
            return self._issue(db, stage, error_type, error, **references)

    def reconcile(self, path, master, bounds, shape, *, metadata=None, retry=False, retry_line=None):
        path = Path(path).resolve()
        match = RAW_NAME.fullmatch(path.name)
        if path.parent != self.folder or not match:
            raise ValueError("Tệp nguồn không thuộc phiên khôi phục.")
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        raw_path = str(path)
        with _connect(self.path) as db:
            old = db.execute("SELECT checksum FROM raw_sources WHERE path=?", (raw_path,)).fetchone()
        if old and old[0] != checksum:
            raise ValueError("Checksum nguồn đã thay đổi. Cần đối chiếu bản gốc thủ công.")
        batch, rows = inspect_raw(path, master, self.folder.name, bounds, shape)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                raise ValueError("Nguồn thay đổi trong khi đối soát. Chờ Gosom ghi xong.")
        if retry:
            pending = [(row["index"], row["record"]) for row in rows
                       if row["outcome"] == "database_pending" and (retry_line is None or row["line"] == retry_line)]
            if pending:
                master.ingest([], source="Gosom recovery", batch=batch, scan_id=self.folder.name, indexed=pending)
                _, rows = inspect_raw(path, master, self.folder.name, bounds, shape)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                raise ValueError("Nguồn thay đổi trong khi đối soát. Chờ Gosom ghi xong.")
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT checksum FROM raw_sources WHERE path=?", (raw_path,)).fetchone()
            if old and old[0] != checksum:
                raise ValueError("Checksum nguồn đã thay đổi. Cần đối chiếu bản gốc thủ công.")
            previous = dict(db.execute("SELECT line,outcome FROM raw_dispositions WHERE path=?", (raw_path,)))
            if previous != {row["line"]: row["outcome"] for row in rows}:
                self.invalidate_export(db)
            if metadata is None:
                old_metadata = db.execute("SELECT metadata FROM raw_sources WHERE path=?", (raw_path,)).fetchone()
                metadata = json.loads(old_metadata[0]) if old_metadata else {}
            db.execute("INSERT OR REPLACE INTO raw_sources VALUES (?,?,?,?,?,?,?)",
                       (raw_path, match[1], checksum, len(rows), sum(x["record"] is not None for x in rows),
                        json.dumps(metadata, ensure_ascii=False), time.time()))
            for row in rows:
                db.execute("INSERT OR REPLACE INTO raw_dispositions VALUES (?,?,?,?,?)",
                           (raw_path, row["line"], row["end"], row["outcome"], row["merchant"]))
                stage = {"parse_error": "parse", "invalid": "validate", "validation_review": "validate",
                         "database_pending": "database"}.get(row["outcome"])
                if not stage and row["outcome"] in {"new", "updated", "duplicate"}:
                    data = row["record"]
                    if not (data.get("phone") or data.get("website")):
                        self._issue(db, "enrichment", "missing_contact", "Thiếu điện thoại và website.",
                                    cell=match[1], path=raw_path, line=row["line"], merchant=row["merchant"])
                    self._mark_recovered(db, "database", raw_path, row["line"])
                if stage:
                    self._issue(db, stage, row["outcome"], row["error"] or row["outcome"],
                                cell=match[1], path=raw_path, line=row["line"], merchant=row["merchant"])
        return Counter(row["outcome"] for row in rows)

    def _mark_recovered(self, db, stage, path, line):
        for (ident,) in db.execute("""SELECT id FROM recovery_items
            WHERE stage=? AND raw_path=? AND source_line=? AND status!='recovered'""", (stage, path, line)):
            self.transition(ident, "recovered", db=db)

    def mark_cell_recovered(self, cell_id):
        with _connect(self.path) as db:
            for (ident,) in db.execute("""SELECT id FROM recovery_items
                WHERE cell_id=? AND stage IN ('scan','query') AND status!='recovered'""", (cell_id,)):
                self.transition(ident, "recovered", db=db)

    def invalidate_export(self, db=None):
        if db is None:
            with _connect(self.path) as conn:
                return self.invalidate_export(conn)
        db.execute("DELETE FROM recovery_meta WHERE key IN ('exported','export_hash')")

    def transition(self, ident, state, note="", *, db=None):
        if db is None:
            with _connect(self.path) as conn:
                return self.transition(ident, state, note, db=conn)
        stamp = time.time()
        db.execute("""UPDATE recovery_items SET status=?, recovered=CASE WHEN ?='recovered' THEN ? ELSE recovered END
            WHERE id=?""", (state, state, stamp, ident))
        db.execute("INSERT INTO recovery_history(item_id,state,at,note) VALUES (?,?,?,?)",
                   (ident, state, stamp, note))

    def retry(self, item, action, *, complete=True):
        stamp = time.time()
        with _connect(self.path) as db:
            claim = db.execute("""UPDATE recovery_items SET attempts=attempts+1,last_attempt=?,
                next_attempt=?+min(3600,30*(1<<attempts)),status='recovering'
                WHERE id=? AND status IN ('pending','recovering') AND attempts<5
                AND coalesce(next_attempt,0)<=? AND NOT EXISTS (
                    SELECT 1 FROM recovery_meta WHERE key='paused' AND value='1')""",
                (stamp, stamp, item["id"], stamp))
            if not claim.rowcount:
                return False
        try:
            action(item)
        except (OSError, sqlite3.Error, ValueError, RuntimeError, csv.Error) as exc:
            self.transition(item["id"], "exhausted" if item["attempts"] >= 4 else "pending", str(exc))
            return False
        if self.items_state(item["id"]) != "recovered":
            self.transition(item["id"], "recovered" if complete else "scheduled")
        return True

    def items_state(self, ident):
        with _connect(self.path) as db:
            return db.execute("SELECT status FROM recovery_items WHERE id=?", (ident,)).fetchone()[0]

    def pause(self, paused):
        with _connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO recovery_meta VALUES ('paused',?)", (str(int(paused)),))

    def paused(self):
        with _connect(self.path) as db:
            return db.execute("SELECT 1 FROM recovery_meta WHERE key='paused' AND value='1'").fetchone() is not None

    def items(self):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM recovery_items ORDER BY created,id")]

    def history(self, ident):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT state,at,note FROM recovery_history WHERE item_id=? ORDER BY id", (ident,))]

    def manifest(self, queue, status):
        items = self.items()
        counts = queue.counts()
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            sources = [dict(row) for row in db.execute("SELECT * FROM raw_sources ORDER BY path")]
            for row in sources:
                row["metadata"] = json.loads(row["metadata"])
            outcomes = dict(db.execute("SELECT outcome,count(*) FROM raw_dispositions GROUP BY outcome"))
            exported = db.execute("SELECT value FROM recovery_meta WHERE key='exported'").fetchone()
            unknown_spans = db.execute("""SELECT count(*) FROM raw_dispositions
                WHERE outcome='parse_error' AND end_line>line""").fetchone()[0]
            saved_hash = db.execute("SELECT value FROM recovery_meta WHERE key='export_hash'").fetchone()
        if exported:
            try:
                with (self.folder / "verified_merchants.xlsx").open("rb") as stream:
                    if not saved_hash or hashlib.file_digest(stream, "sha256").hexdigest() != saved_hash[0]:
                        exported = None
            except OSError:
                exported = None
        unresolved = sum(row["status"] != "recovered" and row["stage"] != "enrichment" for row in items)
        raw_count = sum(row["row_count"] for row in sources)
        unaccounted = raw_count - sum(outcomes.values()) + unknown_spans
        required = sum(counts.get(key, 0) for key in ("pending", "running", "failed", "timeout", "stopped", "blocked"))
        reconciled = queue.existing_ids({row["cell_id"] for row in sources}, statuses=("done", "subdivided"))
        ledger_missing = counts.get("done", 0) + counts.get("subdivided", 0) > len(reconciled)
        if status in {"running", "paused", "interrupted"}:
            state = status.upper()
        elif any(row["stage"] == "export" and row["status"] != "recovered" for row in items):
            state = "EXPORT_FAILED"
        elif any(row["status"] == "recovering" for row in items):
            state = "RECOVERING"
        elif unresolved or required or unaccounted or ledger_missing or not exported:
            state = "RECOVERY_PENDING" if unresolved or not exported else "COMPLETED_WITH_ERRORS"
        else:
            state = "COMPLETED_VERIFIED"
        return dict(session=self.folder.name, status=state, cells=counts, planned_cells=queue.total(),
                    attempted_cells=queue.attempted_count(), raw_rows=raw_count,
                    parsed_rows=sum(row["parsed_count"] for row in sources),
                    dispositions=outcomes, recovery_pending=unresolved, unaccounted_rows=unaccounted,
                    exported_rows=int(exported[0]) if exported else None, unknown_row_spans=unknown_spans,
                    sources=sources, recovery_paused=self.paused(), coverage_verified=False)

    def record_export(self, count):
        with (self.folder / "verified_merchants.xlsx").open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        with _connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO recovery_meta VALUES ('exported',?)", (str(count),))
            db.execute("INSERT OR REPLACE INTO recovery_meta VALUES ('export_hash',?)", (checksum,))
            for (ident,) in db.execute("""SELECT id FROM recovery_items
                WHERE stage='export' AND error_type!='master_export' AND status!='recovered'"""):
                self.transition(ident, "recovered", db=db)

    def snapshots(self, queue, status, *, context=None):
        items = self.items()
        fields = ("id", "session_id", "cell_id", "query_id", "merchant_id", "raw_path", "source_line",
                  "stage", "error_type", "error", "status", "attempts", "created", "last_attempt", "recovered")
        selected = {name: [row for row in items if row["stage"] in stages] for name, stages in REPORTS.items()}
        selected["retry_queue"] = [row for row in items if row["status"] != "recovered"]
        selected["recovered_records"] = [row for row in items if row["status"] == "recovered"
                                         and row["stage"] in {"parse", "validate", "database", "enrichment"}]
        for name, rows in selected.items():
            buffer = io.StringIO(newline="")
            writer = csv.DictWriter(buffer, fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            atomic_bytes(self.folder / f"{name}.csv", buffer.getvalue().encode("utf-8-sig"))
        report = self.manifest(queue, status)
        checkpoint = self.folder / "checkpoint.json"
        try:
            metadata = json.loads(checkpoint.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
        if context:
            metadata.update(context)
        report.update({key: metadata.get(key) for key in ("started", "ended", "location", "region_bounds", "queries")})
        report["scan_status"] = status
        report["errors"] = [dict(stage=row["stage"], cell_id=row["cell_id"], message=row["error"],
                                 status=row["status"]) for row in items]
        if metadata.get("error"):
            report["scan_error"] = metadata["error"]
        report["files"] = {path.name: str(path) for path in sorted(self.folder.iterdir()) if path.is_file()
                           and not path.name.endswith(("-wal", "-shm", ".part", ".lock"))}
        for name in ("recovery_manifest.json", "bao_cao_phien.html"):
            report["files"][name] = str(self.folder / name)
        report["action"] = ("Mở Trung tâm khôi phục, chọn phiên và thử lại đúng giai đoạn lỗi."
                            if report["recovery_pending"] else
                            "Kiểm tra trạng thái xuất Excel và các ô còn lại trong Quản lý dữ liệu.")
        outcomes = report["dispositions"]
        rows = {
            "Phiên": report["session"], "Bắt đầu": report["started"], "Kết thúc": report["ended"],
            "Khu vực": report["location"], "Tọa độ vùng": report["region_bounds"], "Từ khóa": report["queries"],
            "Trạng thái": report["status"], "Dòng thô": report["raw_rows"],
            "Merchant mới": outcomes.get("new", 0), "Đã cập nhật": outcomes.get("updated", 0),
            "Trùng": outcomes.get("duplicate", 0), "Ngoài vùng": outcomes.get("out_of_target", 0),
            "Không hợp lệ": outcomes.get("invalid", 0), "Chờ khôi phục": report["recovery_pending"],
            "Ô lỗi": sum(report["cells"].get(key, 0) for key in ("failed", "timeout", "blocked")),
            "Dòng chưa đối soát": report["unaccounted_rows"], "Dòng Excel đã xác minh": report["exported_rows"],
            "Lỗi phiên": report.get("scan_error", ""), "Xử lý tiếp": report["action"],
        }
        table = "".join(f"<tr><th scope='row'>{escape(key)}</th><td>{escape(str(value)) if value is not None else '—'}</td></tr>"
                        for key, value in rows.items())
        files = "".join(f"<li>{escape(value)}</li>" for value in report["files"].values())
        errors = "".join(f"<li>{escape(str(row))}</li>" for row in report["errors"])
        page = ("<!doctype html><html lang='vi'><meta charset='utf-8'><title>Báo cáo phiên SOLASO</title>"
                "<h1>Báo cáo phiên SOLASO</h1>"
                f"<table>{table}</table><h2>Đường dẫn</h2><ul>{files}</ul><h2>Lỗi</h2><ul>{errors}</ul></html>")
        atomic_bytes(self.folder / "bao_cao_phien.html", page.encode("utf-8"))
        atomic_bytes(self.folder / "recovery_manifest.json",
                     json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
