"""Exact completed-query reuse and stable merchant IDs for grid scans."""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


MAX_CACHE_AGE = 24 * 60 * 60


class ScanHistory:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS completed_queries (
                    signature TEXT PRIMARY KEY, path TEXT NOT NULL, completed REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS merchant_ids (
                    id TEXT PRIMARY KEY, first_run TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS query_signals (
                    signature TEXT PRIMARY KEY, max_places INTEGER NOT NULL
                );
            """)

    @staticmethod
    def signature(scan, cell, scanner):
        scanner = Path(str(scanner))
        stat = scanner.stat()
        return json.dumps([
            scanner.name, stat.st_size, stat.st_mtime_ns, "vi", 1, "explicit-cell-center-v1",
            tuple(dict.fromkeys(scan["queries"])), cell.get("search_depth", scan["depth"]),
            scan["cell_size_m"], scan["idle_timeout_seconds"],
            scan.get("cell_timeout_seconds"), scan["region_bounds"], cell["bounds"],
        ], separators=(",", ":"))

    def completed_output(self, signature):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            row = db.execute(
                "SELECT path FROM completed_queries WHERE signature = ? AND completed >= ?",
                (signature, time.time() - MAX_CACHE_AGE),
            ).fetchone()
        return row[0] if row else None

    def max_places(self, signature):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            row = db.execute("SELECT max_places FROM query_signals WHERE signature=?", (signature,)).fetchone()
            return row[0] if row else 0

    def record(self, run, groups, completed=None):
        """Return which ID groups belong to this run's newly observed merchants."""
        new = []
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for keys, cached in groups:
                first_runs = {
                    row[0]
                    for key in keys
                    for row in db.execute("SELECT first_run FROM merchant_ids WHERE id = ?", (key,))
                }
                first_run = min(first_runs - {run}, default=run if run in first_runs or not cached else "")
                db.executemany(
                    "INSERT INTO merchant_ids VALUES (?, ?) ON CONFLICT(id) "
                    "DO UPDATE SET first_run = excluded.first_run",
                    ((key, first_run) for key in keys),
                )
                new.append(first_run == run)
            if completed:
                signature, path, *signals = completed
                db.execute(
                    "INSERT OR REPLACE INTO completed_queries VALUES (?, ?, ?)",
                    (signature, str(path), time.time()),
                )
                if signals:
                    db.execute("INSERT OR REPLACE INTO query_signals VALUES (?,?)", (signature, signals[0]))
        return new
