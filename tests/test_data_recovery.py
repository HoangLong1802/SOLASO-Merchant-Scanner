import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from convert import SOURCE_FIELDS
from grid_scan import GridQueue, make_grid
from merchant_store import MerchantStore
from recovery import RecoverySession, atomic_bytes, verified_excel
from recovery_ui import execute_recovery

BOUNDS = (10.0, 106.0, 10.01, 106.01)


class DataRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.folder = root / "merchant_grid_fixture"
        self.folder.mkdir()
        self.master = MerchantStore(root / "merchant.sqlite3")
        self.queue = GridQueue(self.folder)
        self.queue.initialize(make_grid(BOUNDS, 500))
        self.cell = self.queue.next_pending()
        self.cell.update(status="failed", attempt=1)
        self.queue.save(self.cell)
        self.raw = self.folder / f"{self.cell['id']}.csv"
        self.ledger = RecoverySession(self.folder)

    def write_raw(self, malformed=False):
        headers = sorted(set(SOURCE_FIELDS.values()) | {"place_id"})
        merchant = {"place_id": "sample", "title": "Cafe A", "address": "25 Test Street",
                    "latitude": "10.005", "longitude": "106.005"}
        with self.raw.open("w", encoding="utf-8-sig", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(headers)
            writer.writerow([merchant.get(h, "") for h in headers])
            if malformed:
                writer.writerow(["malformed"])
                writer.writerow([dict(merchant, place_id="branch-b", address="50 Test Street").get(h, "") for h in headers])
            writer.writerow([dict(merchant, latitude="10.5").get(h, "") for h in headers])

    def test_partial_csv_recovery_preserves_original_and_is_idempotent(self):
        self.write_raw(malformed=True)
        original = self.raw.read_bytes()
        counts = self.ledger.reconcile(self.raw, self.master, BOUNDS, None)
        self.assertEqual(dict(counts), {"database_pending": 2, "parse_error": 1, "out_of_target": 1})
        reopened = RecoverySession(self.folder)
        self.assertEqual(len([row for row in reopened.items() if row["stage"] == "database"]), 2)
        for _ in range(2):
            counts = reopened.reconcile(self.raw, self.master, BOUNDS, None, retry=True)
        self.assertEqual(dict(counts), {"new": 2, "parse_error": 1, "out_of_target": 1})
        self.assertEqual(len(list(self.master.session_records(self.folder.name))), 2)
        self.assertEqual(self.raw.read_bytes(), original)
        manifest = reopened.manifest(self.queue, "complete")
        self.assertEqual((manifest["raw_rows"], manifest["unaccounted_rows"]), (4, 0))
        self.assertNotEqual(manifest["status"], "COMPLETED_VERIFIED")
        reopened.snapshots(self.queue, "complete")
        self.assertTrue((self.folder / "failed_records.csv").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_db_failure_pause_and_backoff_survive_restart(self):
        self.write_raw()
        self.ledger.reconcile(self.raw, self.master, BOUNDS, None)
        item = self.ledger.items()[0]
        action = lambda row: self.ledger.reconcile(self.raw, self.master, BOUNDS, None,
                                                  retry=True, retry_line=row["source_line"])
        ledger = RecoverySession(self.folder)
        ledger.pause(True)
        self.assertFalse(ledger.retry(item, action))
        ledger.pause(False)
        with patch.object(self.master, "ingest", side_effect=sqlite3.OperationalError("disk busy")):
            self.assertFalse(ledger.retry(item, action))
        self.assertFalse(RecoverySession(self.folder).retry(item, action))
        self.assertEqual(ledger.items()[0]["attempts"], 1)
        self.assertEqual(list(self.master.session_records(self.folder.name)), [])

    def test_locked_or_interrupted_export_preserves_previous_file(self):
        self.write_raw()
        self.ledger.reconcile(self.raw, self.master, BOUNDS, None, retry=True)
        data = app.build_workbook(list(self.master.session_records(self.folder.name)), self.folder.name, None)
        output = self.folder / "verified_merchants.xlsx"
        atomic_bytes(output, b"old")
        with patch("recovery.os.replace", side_effect=PermissionError("Excel locked")):
            with self.assertRaises(PermissionError):
                verified_excel(output, data, 1)
        self.assertEqual(output.read_bytes(), b"old")
        with self.assertRaises(ValueError):
            verified_excel(output, data, 2)
        verified_excel(output, data, 1)
        self.ledger.record_export(1)
        for cell in self.queue.page(100):
            cell["status"] = "done" if cell["id"] == self.cell["id"] else "subdivided"
            self.queue.save(cell)
        self.assertEqual(self.ledger.manifest(self.queue, "complete")["exported_rows"], 1)
        output.write_bytes(b"corrupt")
        self.assertIsNone(self.ledger.manifest(self.queue, "complete")["exported_rows"])

    def test_scheduling_retries_only_selected_cell(self):
        other = self.queue.next_pending()
        other.update(status="failed", attempt=1)
        self.queue.save(other)
        checkpoint = self.folder / "checkpoint.json"
        checkpoint.write_text(json.dumps({"region_bounds": BOUNDS, "status": "interrupted"}), encoding="utf-8")
        selected = self.ledger.issue("scan", "failed", "First", cell=self.cell["id"])
        self.ledger.issue("scan", "failed", "Second", cell=other["id"])
        count = execute_recovery(self.folder, self.master, {selected}, "selected", print, lambda *_: {})
        self.assertEqual(count, 1)
        self.assertEqual(json.loads(checkpoint.read_text())["recovery_only_cells"], [self.cell["id"]])
        self.assertEqual(self.queue.get(other["id"])["status"], "failed")
        self.assertEqual(self.ledger.items_state(selected), "scheduled")

    def test_verified_requires_complete_ledger_and_matching_export(self):
        folder = self.folder.parent / "merchant_grid_single"
        folder.mkdir()
        queue = GridQueue(folder)
        queue.initialize(make_grid(BOUNDS, 5000))
        cell = queue.next_pending()
        cell.update(status="done", attempt=1)
        queue.save(cell)
        path = folder / f"{cell['id']}.csv"
        self.write_raw()
        path.write_bytes(self.raw.read_bytes())
        ledger = RecoverySession(folder)
        ledger.reconcile(path, self.master, BOUNDS, None, retry=True)
        self.assertEqual(ledger.manifest(queue, "complete")["status"], "RECOVERY_PENDING")
        app._export_recovery_session(ledger, self.master)
        self.assertEqual(ledger.manifest(queue, "complete")["status"], "COMPLETED_VERIFIED")
        (folder / "verified_merchants.xlsx").write_bytes(b"tampered")
        self.assertEqual(ledger.manifest(queue, "complete")["status"], "RECOVERY_PENDING")
