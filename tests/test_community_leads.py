import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from openpyxl import Workbook

from merchant_store import MerchantStore
from src.community.community_leads import CommunityLeads, import_rows


class CommunityLeadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "research.sqlite3"
        self.store = CommunityLeads(self.path)
        self.master = MerchantStore(Path(directory.name) / "merchants.db")
        self.lead = dict(business_name="Fixture Cafe", branch_address="42 Fixture Avenue", name="Fixture Manager",
                         role="manager", channel="+84 901 000 000", purpose="partnership",
                         source_url="https://fixture.example/contacts", evidence="Published work contact at this branch.",
                         facebook_id="fixture.cafe")

    def seed(self):
        self.master.ingest([{"title": "Fixture Cafe", "address": "42 Fixture Avenue", "place_id": "lead-fixture",
                             "latitude": 10.78, "longitude": 106.7}], source="test", batch="branch")
        self.master.ingest([{"title": "Fixture Cafe", "address": "7 Fixture Avenue", "place_id": "other-branch",
                             "latitude": 10.79, "longitude": 106.7}], source="test", batch="other")

    def test_reopen_retry_match_and_consent_gates(self):
        self.store.add_source("Opt-in fixture", "opt_in", "https://fixture.example/opt-in", "source-permission")
        source = self.store.sources()[0]["id"]
        with self.assertRaisesRegex(ValueError, "Xác nhận"):
            self.store.stage(source, [self.lead], authorized=False)
        self.assertEqual(self.store.stage(source, [self.lead, self.lead], authorized=True), 1)
        self.store.process(self.master)
        self.assertEqual(self.store.jobs()[0]["status"], "failed")
        self.seed()
        reopened = CommunityLeads(self.path)
        self.assertEqual(reopened.process(self.master, retry=True), 1)
        self.assertEqual(reopened.process(self.master, retry=True), 0)
        row = reopened.rows()[0]
        self.assertEqual(row["merchant_id"], str(next(self.master.records(search="42 Fixture Avenue"))["_master_id"]))
        self.assertEqual(row["channel"], "0901000000")
        payload, attempts, _ = reopened.details(reopened.jobs()[0]["id"])
        self.assertEqual((payload["facebook_id"], [event["status"] for event in attempts]),
                         ("fixture.cafe", ["linked", "failed"]))
        ident = row["id"]
        reopened.contacts.review(ident, "A", "granted", "Reviewer", "Work role and purpose checked",
                                 "consent-1", authority="Branch partnerships")
        self.assertEqual(reopened.rows(outreach=True), [])
        reopened.verify_phone(ident, reviewer="Reviewer", evidence="Confirmed with business branch", verified=True)
        self.assertEqual(len(reopened.rows(outreach=True)), 1)
        revision = reopened.rows()[0]["revision"]
        reopened.contacts.review(ident, "A", "revoked", "Reviewer", "Contact request withdrawn",
                                 authority="Branch partnerships", expected_review=revision)
        self.assertEqual(reopened.rows(outreach=True), [])
        self.assertEqual(reopened.metrics()[6], 1)

    def test_csv_xlsx_and_formula_validation(self):
        blob = b"business_name,branch_address,evidence\nA,42 Avenue,Approved evidence\n"
        baseline = import_rows(blob, ".csv")
        book = Workbook()
        book.active.append(("business_name", "branch_address", "evidence"))
        book.active.append(("A", "42 Avenue", "Approved evidence"))
        with io.BytesIO() as out:
            book.save(out)
            self.assertEqual(import_rows(out.getvalue(), ".xlsx"), baseline)
        book.active["C2"] = "=1+1"
        with io.BytesIO() as out:
            book.save(out)
            with self.assertRaisesRegex(ValueError, "công thức"):
                import_rows(out.getvalue(), ".xlsx")
        book.close()

    def test_meta_form_is_paged_without_using_returned_url_or_private_phone(self):
        self.store.add_source("Meta fixture", "meta_form", "https://www.facebook.com/fixture", "form-permission", "123456")
        ident = self.store.sources()[0]["id"]
        payload = {"data": [{"id": "11001", "created_time": "2026-12-12", "field_data": [
            {"name": "company_name", "values": ["Fixture Cafe"]},
            {"name": "branch_address", "values": ["42 Fixture Avenue"]},
            {"name": "phone_number", "values": ["0901111111"]},
        ]}], "paging": {"next": "https://untrusted.example", "cursors": {"after": "fixture-page"}}}

        def transport(request, timeout):
            self.assertTrue(request.full_url.startswith("https://graph.facebook.com/v27.0/123456/leads?"))
            self.assertNotIn("test-token", request.full_url)
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
            self.assertEqual(timeout, 12)
            return io.BytesIO(json.dumps(payload).encode())

        with patch.dict(os.environ, {"SOLASO_META_GRAPH_VERSION": "v27.0", "SOLASO_META_ACCESS_TOKEN": "test-token"}):
            self.assertEqual(self.store.meta(ident, transport=transport), 1)
            self.assertEqual(self.store.sources()[0]["cursor"], "fixture-page")
            with self.assertRaisesRegex(ValueError, "đang trong thời gian chờ"):
                self.store.meta(ident, transport=transport)
        row, _, _ = self.store.details(self.store.jobs()[0]["id"])
        self.assertEqual(row["channel"], "")
        self.assertEqual(row["permission_reference"], "form-permission")

    def test_meta_rate_limit_persists_without_token(self):
        self.store.add_source("Meta fixture", "meta_form", "https://www.facebook.com/fixture", "grant", "123456")
        ident = self.store.sources()[0]["id"]

        def forbidden(request, timeout):
            raise HTTPError(request.full_url, 429, "private transport details", {}, io.BytesIO(b"{}"))

        with patch.dict(os.environ, {"SOLASO_META_GRAPH_VERSION": "v27.0", "SOLASO_META_ACCESS_TOKEN": "test-token"}):
            with self.assertRaisesRegex(ValueError, "HTTP 429"):
                self.store.meta(ident, transport=forbidden)
        source = CommunityLeads(self.path).sources()[0]
        self.assertTrue(source["cooldown"])
        self.assertIn("429", source["error"])
        self.assertNotIn("test-token", source["error"])
