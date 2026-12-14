import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

import app
from community_research import CommunityContacts, csv_contacts
from community_research_ui import outreach_workbook
from convert import HEADERS
from merchant_research import findings

MERCHANT = {"_master_id": 42, "title": "Fixture Cafe", "address": "25 Fixture Street, HCMC"}
RECORD = dict(business_name="Fixture Cafe", branch_address="25 Fixture Street, HCMC",
              scope="branch", name="Fixture Manager", role="manager", purpose="business",
              channel="office@fixture.example", origin="public_reference",
              source_url="https://fixture.example/contacts", evidence="Published business manager liaison")


class CommunityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = CommunityContacts(Path(directory.name) / "research.sqlite3")

    def test_branch_identity_duplicates_and_recruitment_are_checked(self):
        with self.assertRaisesRegex(ValueError, "Địa chỉ"):
            self.store.submit(MERCHANT, [dict(RECORD, branch_address="50 Fixture Street, HCMC")],
                              business_channels_only=True)
        with self.assertRaisesRegex(ValueError, "tuyển dụng"):
            self.store.submit(MERCHANT, [dict(RECORD, role="recruitment", purpose="recruitment")],
                              business_channels_only=True)
        with self.assertRaisesRegex(ValueError, "mã hồ sơ"):
            self.store.submit(MERCHANT, [dict(RECORD, origin="partner")], business_channels_only=True)
        self.assertEqual(self.store.submit(MERCHANT, [RECORD, RECORD], business_channels_only=True), (1, 1))
        self.assertEqual(self.store.submit(MERCHANT, [dict(RECORD, source_url="https://fixture.example/news")],
                                           business_channels_only=True), (0, 1))
        branch = dict(MERCHANT, _master_id=43, address="50 Fixture Street, HCMC")
        self.assertEqual(self.store.submit(branch, [dict(RECORD, branch_address=branch["address"])],
                                           business_channels_only=True), (1, 1))
        self.assertEqual(len(self.store.rows()), 2)
        self.assertEqual(self.store.rows(outreach=True), [])

    def test_role_and_permission_are_separate_and_revocation_removes_export(self):
        self.store.submit(MERCHANT, [RECORD], business_channels_only=True)
        ident = self.store.rows()[0]["id"]
        with self.assertRaisesRegex(ValueError, "xác nhận trực tiếp"):
            self.store.review(ident, "S", "unknown", "Fixture BD", "Role evidence", authority="Branch inquiries")
        self.store.review(ident, "A", "unknown", "Fixture BD", "Published role checked", authority="Branch inquiries")
        latest = self.store.rows()[0]["revision"]
        self.assertEqual(self.store.rows(outreach=True), [])
        self.store.review(ident, "A", "granted", "Fixture BD", "Published role checked", "Consent record 01",
                          authority="Branch inquiries", expected_review=latest)
        approved = self.store.rows(outreach=True)
        self.assertEqual(len(approved), 1)
        book = load_workbook(io.BytesIO(outreach_workbook(self.store, "42", app.build_workbook)))
        try:
            self.assertEqual(tuple(cell.value for cell in book["Leads"][1]), HEADERS)
            self.assertEqual(book["Decision_Maker_Contacts"].max_row, 2)
            self.assertTrue(all(c.font.name == "Arial" and c.font.sz == 11
                                for name in ("Decision_Maker_Contacts", "Verification") for c in book[name][1]))
        finally:
            book.close()
        with self.assertRaisesRegex(ValueError, "phiên khác"):
            self.store.review(ident, "A", "granted", "Fixture BD", "New note", "Consent record 02",
                              authority="Branch inquiries", expected_review=latest)
        self.store.review(ident, "A", "revoked", "Fixture BD", "Merchant withdrew permission",
                          authority="Branch inquiries", expected_review=approved[0]["revision"])
        self.assertEqual(self.store.rows(outreach=True), [])
        self.assertEqual(len(self.store.history(ident)["reviews"]), 3)

    def test_public_role_assertions_do_not_create_a_business_contact(self):
        record = dict(MERCHANT, tax_code="0123456789")
        url = "https://registry.example/company"
        page = """<title>Fixture Legal Company</title><p>Tax code: 0123456789</p>
            <p>Founder: Alice Example</p><p>Legal representative: Bernard Example</p>
            <p>Store manager: Clara Example</p><p>Personal phone: 0901234567</p>"""
        evidence = findings(record, url, page, "registry")
        self.assertEqual({row["role"] for row in evidence if row["field"] == "business_role"},
                         {"founder", "legal_representative"})
        self.assertFalse(any(row["field"] in {"phone", "emails"} for row in evidence))
        self.assertEqual(findings(record, url, page.replace("0123456789", "0123456788"), "registry"), [])
        with self.assertRaises(ValueError):
            csv_contacts(b"wrong,header\n")
