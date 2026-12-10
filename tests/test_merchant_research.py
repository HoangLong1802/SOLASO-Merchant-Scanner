import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import app
from convert import HEADERS
from merchant_research import ResearchQueue, findings
from merchant_research_ui import research_export


MERCHANT = {
    "title": "Fixture Cafe", "address": "25 Fixture Street, HCMC",
    "place_id": "fixture-place", "website": "https://fixture.example/",
}
BODY = """<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p>
<p>Franchise business contact: franchise@fixture.example</p>
<p>Personal phone: 0901234567</p>
<p>Recruitment contact: info@fixture.example</p>
<p>Authorized manager: office@fixture.example</p>
<a href="https://oa.zalo.me/fixture">Our Zalo OA</a>
<a href="https://zalo.me/0901234567">Zalo</a>
<a href="https://facebook.com/fixturecafe">Facebook</a>"""


class MerchantResearchTests(unittest.TestCase):
    def test_evidence_requires_identity_and_keeps_published_roles(self):
        rows = findings(dict(MERCHANT, website="http://fixture.example/"),
                        MERCHANT["website"], BODY, "official")
        values = {row["value"]: row for row in rows}
        self.assertEqual(values["franchise@fixture.example"]["role"], "B1")
        self.assertEqual(values["office@fixture.example"]["branch"], "branch")
        self.assertEqual(values["office@fixture.example"]["role"], "A2")
        self.assertIn("https://oa.zalo.me/fixture", values)
        self.assertNotIn("https://zalo.me/0901234567", values)
        self.assertNotIn("+84901234567", values)
        self.assertNotIn("info@fixture.example", values)
        self.assertEqual(findings(dict(MERCHANT, title="Other Brand"),
                                  MERCHANT["website"], BODY, "official"), [])
        hiring = BODY.replace("<title>Fixture Cafe</title>", "<title>Fixture Cafe Hiring</title>")
        self.assertEqual([row["field"] for row in findings(MERCHANT, MERCHANT["website"], hiring, "official")],
                         ["recruitment"])

    def test_queue_resume_cache_and_export(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = ResearchQueue(Path(temp) / "research.sqlite3")
            self.assertEqual(queue.enqueue([MERCHANT, MERCHANT], 10, "Deep Search"), 1)
            queue.claim()
            calls = []

            class Fetcher:
                def fetch(self, url, *_):
                    calls.append(url)
                    return url, BODY

            stop, progress = threading.Event(), {}
            with patch.dict("os.environ", {"SOLASO_SEARXNG_URL": ""}):
                queue.run(stop, progress, fetcher=Fetcher(), busy=lambda: True)
                self.assertFalse(calls)
                queue.run(stop, progress, fetcher=Fetcher(), busy=lambda: False, resource_check=lambda: True)
                self.assertEqual(queue.dashboard()[0], {"done": 1})
                self.assertEqual(queue.enqueue([MERCHANT], 10, "Deep Search"), 0)
                self.assertEqual(queue.enqueue([MERCHANT], 10, "Maximum Research"), 1)
                queue.run(stop, progress, fetcher=Fetcher(), busy=lambda: False, resource_check=lambda: True)
            self.assertEqual(calls, [MERCHANT["website"]])
            exported = research_export(queue.jobs(), queue.evidence(), app.build_workbook, "Verified Zalo", progress)
            workbook = load_workbook(io.BytesIO(exported), read_only=True)
            self.assertEqual(tuple(next(workbook["Leads"].values)), HEADERS)
            self.assertTrue({"Verification", "Business_Contacts", "Research_Evidence",
                             "Research_Summary", "Benchmark"}.issubset(workbook.sheetnames))
            self.assertEqual(workbook["Leads"].max_row, 2)
            workbook.close()


if __name__ == "__main__":
    unittest.main()
