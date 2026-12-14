import csv
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/maintenance"))
import cutover
import reconcile_inventory
from project_paths import ProjectPaths

from convert import SOURCE_FIELDS
from merchant_store import MerchantStore


class MigrationPreparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = ProjectPaths(self.root)
        self.folder = self.root / "merchant_grid_fixture"
        self.folder.mkdir()
        self.bounds = (10, 106, 10.01, 106.01)
        (self.folder / "checkpoint.json").write_text(json.dumps(
            {"status": "running", "region_bounds": self.bounds, "active_cell_id": "R001C001"}))
        self.store = MerchantStore(self.root / "data/merchants.db")

    def test_path_resolution_never_creates_empty_database(self):
        self.assertEqual(self.paths.resolve_database("merchants"), self.store.path)
        with self.assertRaises(FileNotFoundError):
            self.paths.resolve_database("enrichment")
        self.assertFalse((self.root / "enrichment.sqlite3").exists())
        with self.assertRaises(ValueError):
            self.paths.inside("..")
        x = self.paths.new_session_path(datetime(2026, 12, 11), "TP.HCM", "Quận 1", "Cafe", "AB123456")
        self.assertTrue(x.is_relative_to(self.root / "data/sessions/2026-12"))
        self.assertFalse(x.exists())

    def test_dry_run_and_active_gate_leave_files_untouched(self):
        result = cutover.stage_pilot(self.paths, self.folder.name, "fixture")
        self.assertEqual(result["status"], "dry_run")
        self.assertFalse((self.root / "backups").exists())
        with patch.object(cutover, "runtime", return_value=([{"pid": 9408}], set())):
            with self.assertRaisesRegex(RuntimeError, "workers"):
                cutover.stage_pilot(self.paths, self.folder.name, "fixture", execute=True)
        self.assertFalse((self.root / "backups").exists())

    def test_wal_backup_and_idempotent_stage_preserve_original(self):
        source = self.folder / "cells.sqlite3"
        with closing(sqlite3.connect(source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE cells(id PRIMARY KEY)")
            db.execute("INSERT INTO cells VALUES (42)")
            db.commit()
            self.assertTrue(source.with_name(source.name + "-wal").is_file())
            (self.folder / "R001C001.csv").write_bytes(b"original")
            with patch.object(cutover, "assert_idle", return_value=[]):
                one = cutover.stage_pilot(self.paths, self.folder.name, "fixture", execute=True)
                two = cutover.stage_pilot(self.paths, self.folder.name, "fixture", execute=True)
            self.assertEqual(one, two)
            self.assertTrue(self.folder.exists())
            out = Path(one["staging"]) / source.name
            with closing(sqlite3.connect(out)) as copy:
                self.assertEqual(copy.execute("SELECT id FROM cells").fetchall(), [(42,)])
            self.assertEqual((Path(one["staging"]) / "R001C001.csv").read_bytes(), b"original")

    def test_rollback_refuses_divergent_databases(self):
        staged = self.root / "data/database/merchants.db"
        cutover.backup_sqlite(self.store.path, staged)
        marker = self.root / "data/migration/active_paths.json"
        marker.parent.mkdir()
        initial = {"activated": True, "databases": {"merchants": "data/database/merchants.db"}}
        marker.write_text(json.dumps(initial))
        with closing(sqlite3.connect(staged)) as db, db:
            db.execute("CREATE TABLE divergent(id INTEGER)")
        with patch.object(cutover, "assert_idle", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "differ"):
                cutover.rollback(self.paths, "fixture", execute=True)
        self.assertEqual(json.loads(marker.read_text()), initial)

    def test_readonly_reconciliation_distinguishes_events_and_existing_merchants(self):
        fields = sorted(set(SOURCE_FIELDS.values()) | {"place_id"})
        def record(place, title):
            values = dict(place_id=place, title=title, address="25 Test Street", latitude="10.005", longitude="106.005")
            return {field: values.get(field, "") for field in fields}
        recorded, matched, novel = record("a", "Cafe A"), record("b", "Cafe B"), record("c", "Cafe C")
        raw = self.folder / "R001C001.csv"
        with raw.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows([recorded, matched, novel])
        self.store.ingest([recorded], source="Gosom", batch=f"{self.folder.name}:R001C001:1",
                          scan_id=self.folder.name)
        self.store.ingest([matched], source="Earlier", batch="other")
        manifest = {"sessions": [{"id": self.folder.name, "raw_file_names": [raw.name], "queue": {},
                                  "classification": "unknown"}]}
        with patch.object(reconcile_inventory, "ROOT", self.root), patch.object(
            reconcile_inventory, "runtime", return_value=([], set())
        ):
            report = reconcile_inventory.audit(manifest, self.root / "data/migration/preserved")
        self.assertEqual(report["sessions"][0]["dispositions"], {"new": 1, "database_pending": 2})
        self.assertEqual([item["identity_status"] for item in report["recovery_candidates"]],
                         ["matched_existing_merchant", "no_existing_match"])
        self.assertEqual(len(list(self.store.records())), 2)
