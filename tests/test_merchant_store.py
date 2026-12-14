import io
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import app
from convert import HEADERS
from merchant_database_ui import imported_records
from merchant_research import ResearchQueue
from merchant_store import MerchantStore


class MerchantStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = MerchantStore(self.root / "data" / "merchants.db")
        self.one = {"title": "Cà phê A", "address": "12 Nguyễn Huệ", "phone": "0900000000",
                    "hotline": "19001234", "place_id": "alpha", "latitude": 10.773, "longitude": 106.704}
        self.two = {**self.one, "address": "99 Nguyễn Huệ", "place_id": "beta", "latitude": 10.776}

    def test_import_branches_merge_and_reopen(self):
        data = ("title,address,phone,hotline,place_id,latitude,longitude\n"
                "Cà phê A,12 Nguyễn Huệ,0900000000,19001234,alpha,10.773,106.704\n"
                "Cà phê A,99 Nguyễn Huệ,0900000000,19001234,beta,10.776,106.704\n").encode("utf-8-sig")
        for batch, outcome in (("a", "new"), ("a", "replayed"), ("b", "duplicate")):
            self.assertEqual(self.store.ingest(imported_records(data, "old.csv"),
                                              source="import", batch=batch)[outcome], 2)
        osm = {**self.one, "osm_id": "node/15", "website": "https://example.test/", "phone": "0911111111"}
        osm.pop("place_id")
        self.assertEqual(self.store.ingest([osm], source="OSM", batch="c")["updated"], 1)
        restored = MerchantStore(self.store.path)
        rows = {r["place_id"]: r for r in restored.records()}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["alpha"]["website"], "https://example.test/")
        self.assertEqual(rows["alpha"]["phone"], self.one["phone"])
        with restored.connect() as db:
            self.assertEqual(db.execute("SELECT field FROM conflicts").fetchone()[0], "phone")
        self.assertEqual(MerchantStore(restored.backup()).summary()["total"], 2)

    def test_interrupted_transaction_and_scan_replay(self):
        scan = dict(run_dir=self.root / "merchant_grid_one", region_bounds=(10, 106, 11, 107),
                    location={"name": "Vùng thử"}, queries=["Cafe"], depth=1,
                    started="2026-12-10T01:00:00+00:00", status="running")
        self.store.save_scan(scan)
        self.store.ingest([self.one], source="Gosom", batch="first", scan_id="merchant_grid_one")

        def broken():
            yield self.two
            raise ValueError("interrupted import")

        with self.assertRaises(ValueError):
            self.store.ingest(broken(), source="import", batch="broken")
        restored = MerchantStore(self.store.path)
        self.assertEqual(restored.summary()["total"], 1)
        self.assertEqual(restored.ingest([self.one, self.two], source="Gosom", batch="first",
                                         scan_id="merchant_grid_one")["replayed"], 1)
        scan.update(status="complete", elapsed_seconds=60)
        restored.save_scan(scan)
        self.assertEqual(next(restored.scan_history())["new_count"], 2)
        self.assertEqual(len(list(restored.records(region="Vùng thử"))), 2)

    def test_research_reuse_verified_contact_and_exports(self):
        self.store.ingest([self.one | {"website": "https://example.test/"}], source="import", batch="a")
        path = self.root / "research.sqlite3"
        queue = ResearchQueue(path, self.store)
        record = next(queue.existing_merchants())
        self.assertEqual(queue.enqueue([record], 1, "Deep Search"), 1)

        class Fetcher:
            def fetch(self, url, *_):
                return url, """<title>Cà phê A</title><p>Cà phê A</p>
                    <p>Franchise business contact: franchise@example.test</p>
                    <a href="https://oa.zalo.me/solaso-test">Zalo OA</a>"""

        with patch.dict("os.environ", {"SOLASO_SEARXNG_URL": ""}):
            queue.run(threading.Event(), {}, fetcher=Fetcher(), busy=lambda: False, resource_check=lambda: True)
        row = next(self.store.records())
        self.assertEqual(row["research_status"], "done")
        self.assertTrue(row["verified_zalo"])
        brand_contact = next(proof for proof in queue.evidence() if proof["value"] == "franchise@example.test")
        self.assertEqual((brand_contact["role"], brand_contact["branch_id"]), ("B1", ""))
        self.assertNotIn("franchise@example.test", row.get("emails") or "")
        self.assertEqual(ResearchQueue(path, MerchantStore(self.store.path)).enqueue([row], 1, "Deep Search", "all"), 0)
        self.store.ingest([self.one | {"zalo_oa": "https://oa.zalo.me/different"}], source="import", batch="b")
        self.assertEqual(next(self.store.records())["zalo_oa"], row["zalo_oa"])
        self.store.sync_research(path)
        self.store.export(path)
        folder = self.store.path.parent
        self.assertIn("solaso-test", (folder / "business_contacts.csv").read_text(encoding="utf-8-sig"))
        self.assertTrue((folder / "merchants_master.csv").read_bytes().startswith(b"\xef\xbb\xbf"))
        workbook = app.build_workbook(list(self.store.records()), "test", None)
        book = load_workbook(io.BytesIO(workbook))
        self.assertEqual(tuple(cell.value for cell in book["Leads"][1]), HEADERS)
        phone = book["Leads"].cell(2, HEADERS.index("Điện thoại") + 1)
        self.assertEqual((phone.value, phone.data_type), ("0900000000", "s"))
        self.assertEqual(next(imported_records(workbook, "test.xlsx"))["phone"], "0900000000")

    def test_legacy_research_is_reused_after_source_id_is_added(self):
        old = {k: v for k, v in self.one.items() if k != "place_id"}
        path = self.root / "research.sqlite3"
        legacy = ResearchQueue(path)
        self.assertEqual(legacy.enqueue([old], 1, "Deep Search"), 1)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE research_jobs SET status='done', finished=?", (time.time(),))
        self.store.ingest([self.one], source="import", batch="new-id")
        self.store.sync_research(path)
        master_queue = ResearchQueue(path, self.store)
        self.assertEqual(master_queue.enqueue(master_queue.existing_merchants(), 1, "Deep Search", "all"), 0)
        self.assertEqual(len(master_queue.jobs()), 1)
