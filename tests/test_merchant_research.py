import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.error import URLError
from unittest.mock import patch

from openpyxl import load_workbook

import app
from convert import HEADERS
from merchant_research import ResearchQueue, business_phone, contact_level, findings, source_failure_kind
from merchant_research_ui import contact_metrics, research_export
from enrichment_queue import EnrichmentError, SourceBlocked
from grid_scan import GridQueue, make_grid
from merchant_store import MerchantStore
from scan_resources import SourceLease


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
    def test_query_diagnostics_distinguish_empty_duplicate_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            merchant = {**MERCHANT, "website": ""}
            limited = EnrichmentError("engine suspended: too many requests")

            def search(*args, **_):
                progress = args[3]
                progress["provider_http_requests"] = progress.get("provider_http_requests", 0) + 1
                if args[1] == "other":
                    raise limited
                return []

            with (patch.dict("os.environ", {"SOLASO_SEARXNG_URL": "http://127.0.0.1:8080"}),
                  patch("merchant_research.research_queries", return_value=["test", " Test ", "other"]),
                  patch.object(queue, "search", side_effect=search) as mocked):
                queue.research_one("fixture", "Maximum Research", merchant, threading.Event(),
                                   object(), set(), {}, {}, lambda: False)
            rows = queue.query_diagnostics("fixture")
            self.assertEqual(mocked.call_count, 2)
            self.assertEqual([row["status"] for row in rows], ["no_result", "duplicate", "rate_limited"])
            self.assertEqual([row["requests"] for row in rows], [1, 0, 1])
            self.assertEqual(source_failure_kind(TimeoutError()), "retrieval_failed")

    def test_cooling_engine_only_serves_existing_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            endpoint, engine, topic = "http://127.0.0.1:8080/search", "fixture", "saved"
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute("INSERT INTO research_engine_health(endpoint,engine,retry_at,reason) VALUES (?,?,?,?)",
                           (endpoint, engine, 4_000_000_000, "CAPTCHA"))
            queue.cached(f"search:v2:{endpoint}:{engine}:{topic}", lambda: ["https://fixture.example/"])
            with (patch.object(queue, "engine_inventory", return_value=[engine]),
                  patch.object(queue, "_request_search", side_effect=AssertionError("engine in cooldown"))):
                progress = {}
                self.assertEqual(queue.search(endpoint, topic, threading.Event(), progress),
                                 ["https://fixture.example/"])
                self.assertEqual(progress["provider_engines"], [])
                self.assertEqual(progress["provider_cache_hits"], 1)
                with self.assertRaisesRegex(EnrichmentError, "CAPTCHA"):
                    queue.search(endpoint, "uncached", threading.Event())

    def test_maximum_research_records_independent_sources_and_excludes_recruitment_contacts(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            franchise = "https://fixture.example/franchise"
            recruiting = "https://jobs.example/fixture"
            social = "https://instagram.com/fixturecafe"
            calls = []
            class Fetcher:
                def fetch(self, url, *_):
                    calls.append(url)
                    page = "<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p>"
                    if url == recruiting:
                        page += '<p>Recruitment hotline: 0907654321</p>'
                    elif url == social:
                        page += '<p>Owner business contact: 0907654321</p>'
                    else:
                        page += ('<p>Owner business contact: 0901234567</p>'
                                 '<p>Franchise business contact: franchise@fixture.example</p>')
                    return url, page

            record = {**MERCHANT, "phone": "0901234567",
                      "_research_sources": ["website", "franchise", "recruitment", "instagram"]}
            with (patch.dict("os.environ", {"SOLASO_SEARXNG_URL": "http://127.0.0.1:8080",
                                          "SOLASO_RECRUITMENT_HOSTS": "jobs.example"}),
                  patch.object(queue, "search", return_value=[franchise, recruiting, social]) as search):
                queue.research_one("fixture", "Maximum Research", record, threading.Event(),
                                   Fetcher(), set(), {}, {}, lambda: False)
            self.assertEqual(calls[0], MERCHANT["website"])
            self.assertEqual(search.call_count, 4)
            self.assertEqual(set(calls), {MERCHANT["website"], franchise, recruiting, social})
            coverage = queue.source_coverage("fixture")
            self.assertEqual({row["platform"] for row in coverage}, {"website", "franchise", "recruitment", "instagram"})
            self.assertTrue(all(row["status"] == "evidence" and row["attempts"] == 1 for row in coverage))
            rows = queue.evidence()
            self.assertFalse(any(row["value"] == "+84907654321" for row in rows))
            jobs = [("fixture", "Maximum Research", "done", record, 0, 0, 0)]
            self.assertEqual(contact_metrics(jobs, rows)["phone"], 0)
            with closing(load_workbook(io.BytesIO(research_export(
                jobs, rows, app.build_workbook, "All", {}, coverage
            )))) as workbook:
                self.assertIn("Business_Activity", workbook.sheetnames)
                self.assertEqual(workbook["Source_Coverage"].max_row, 5)

    def test_official_source_runs_first_and_stops_early_with_cached_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            merchant = {**MERCHANT, "_master_id": 17}
            page = """<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p>
                <p>Owner business contact: +84 901 234 567</p>
                <p>Franchise business contact: franchise@fixture.example</p>"""
            calls = []

            class Fetcher:
                def fetch(self, url, *_):
                    calls.append(url)
                    return url, page

            with (patch.dict("os.environ", {"SOLASO_SEARXNG_URL": "https://example.test/search"}),
                  patch.object(queue, "search", side_effect=AssertionError("search ran before official evidence"))):
                cold = {}
                warm = {}
                for progress in (cold, warm):
                    self.assertEqual(queue.research_one("fixture", "Maximum Research", merchant, threading.Event(),
                                                       Fetcher(), set(), {}, progress, lambda: False), (0, 0, 1))
            self.assertEqual(calls, [MERCHANT["website"]])
            self.assertEqual((cold["cache_misses"], warm["cache_hits"]), (1, 1))
            accepted = [row for row in queue.evidence() if row["field"] in ("phone", "emails")]
            self.assertEqual({row["level"] for row in accepted}, {"A", "B"})
            self.assertTrue(all(row["branch_id"] == "17" and row["retrieved_at"] for row in accepted))

    def test_pause_preserves_pending_work_and_hotline_review_is_general(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            queue.enqueue([{**MERCHANT, "place_id": str(i)} for i in range(3)], 3, "Deep Search")
            progress = {}

            def completed(*_):
                progress["pause_requested"] = True
                return 0, 0, 1

            with patch.object(queue, "research_one", side_effect=completed):
                queue.run(threading.Event(), progress, busy=lambda: False, resource_check=lambda: True)
            self.assertEqual(queue.dashboard()[0], {"done": 1, "pending": 2})
            with patch.object(queue, "research_one", return_value=(0, 0, 1)):
                queue.run(threading.Event(), {}, busy=lambda: False, resource_check=lambda: True)
            self.assertEqual(queue.dashboard()[0], {"done": 3})
            key = queue.jobs()[0][0]
            phone = next(row for row in findings(MERCHANT, MERCHANT["website"],
                "<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p><p>Hotline: 19001234</p>", "official")
                if row["field"] == "phone")
            queue.save_evidence(key, [phone])
            queue.review_contact(key, "phone", "19001234", "Official hotline only", "BD fixture", "Public hotline")
            review = queue.evidence()[0]
            self.assertEqual((review["level"], review["phone_type"], review["purpose"]),
                             ("C", "Hotline / dịch vụ", "Official hotline"))

    def test_only_linked_official_social_is_followed_within_page_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            calls = []
            official = "https://facebook.com/fixturecafe"

            class Fetcher:
                def fetch(self, url, *_):
                    calls.append(url)
                    if url == official:
                        return url, ("<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p>"
                                     "<p>Authorized manager: office@fixture.example</p>")
                    return url, (f'<title>Fixture Cafe</title><a href="{official}">Official Facebook</a>'
                                 '<a href="https://facebook.com/people/unrelated/123">Personal</a>')

            with patch.dict("os.environ", {"SOLASO_SEARXNG_URL": ""}):
                queue.research_one("fixture", "Deep Search", MERCHANT, threading.Event(),
                                   Fetcher(), set(), {}, {}, lambda: False)
            self.assertEqual(calls, [MERCHANT["website"], official])
            owner = next(row for row in queue.evidence() if row["field"] == "emails")
            self.assertEqual((owner["role"], owner["level"], owner["source_type"]), ("A2", "A", "official social"))

    def test_public_roles_require_explicit_context_and_branch(self):
        page = """<title>Fixture Cafe</title><p>25 Fixture Street, HCMC</p>
            <p>Owner business contact: +84 901 234 567</p>
            <p>Franchise business contact: franchise@fixture.example</p>
            <p>Hotline: 19001234</p>
            <p>Recruitment business contact: +84 903 456 789</p>
            <a href="https://zalo.me/0901234567">Zalo</a>
            <a href="https://facebook.com/otherbrand">Follow our partner</a>"""
        rows = {row["value"]: row for row in findings(MERCHANT, MERCHANT["website"], page, "official")}
        self.assertEqual((rows["0901234567"]["level"], rows["0901234567"]["role"]), ("A", "A1"))
        self.assertEqual(rows["franchise@fixture.example"]["level"], "B")
        self.assertEqual(rows["19001234"]["phone_type"], "Hotline / dịch vụ")
        self.assertEqual(business_phone("+84 28 1234 5678"), ("02812345678", "Cố định"))
        self.assertNotIn("0903456789", rows)
        self.assertNotIn("https://zalo.me/0901234567", rows)
        self.assertNotIn("https://facebook.com/otherbrand", rows)
        other = page.replace("25 Fixture Street, HCMC", "77 Fixture Street, HCMC")
        self.assertFalse(any(row["level"] == "A" for row in findings(MERCHANT, MERCHANT["website"], other, "official")))
        ambiguous = page.replace("25 Fixture Street, HCMC", "25 Fixture Street, HCMC and 77 Fixture Street, HCMC")
        self.assertFalse(any(row["level"] == "A" for row in findings(MERCHANT, MERCHANT["website"], ambiguous, "official")))
        wrong_city = page.replace("25 Fixture Street, HCMC", "25 Fixture Street, Hanoi")
        self.assertFalse(any(row["level"] == "A" for row in findings(MERCHANT, MERCHANT["website"], wrong_city, "official")))

    def test_bd_review_keeps_audit_and_suppresses_wrong_contact(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = ResearchQueue(Path(directory) / "research.sqlite3")
            merchant = {**MERCHANT, "phone": "0901234567"}
            queue.enqueue([merchant], 1, "Deep Search")
            key = queue.jobs()[0][0]
            row = dict(field="phone", value="+84901234567", source_url=MERCHANT["website"],
                       source_type="official", branch="branch", status="verified", level="A",
                       role="A1", purpose="Owner contact", verified_at="2026-01-01",
                       evidence="Published owner business contact")
            queue.save_evidence(key, [row])
            queue.save_evidence(key, [{**row, "level": "C", "role": "D"}])
            self.assertEqual(contact_level(queue.evidence()[0]), "A")
            queue.review_contact(key, "phone", "0901234567", "Confirm owner contact", "BD fixture", "Merchant confirmation")
            self.assertEqual(contact_level(queue.evidence()[0]), "S")
            queue.review_contact(key, "phone", "0901234567", "Wrong contact", "BD fixture", "Merchant correction")
            evidence = queue.evidence()
            self.assertEqual(evidence[0]["status"], "review_required")
            data = research_export(queue.jobs(), evidence, app.build_workbook, "All", {})
            workbook = load_workbook(io.BytesIO(data))
            self.assertEqual(workbook["Decision_Maker_Contacts"].max_row, 1)
            self.assertIsNone(workbook["Leads"].cell(2, HEADERS.index("Điện thoại") + 1).value)
            self.assertTrue(all(cell.font.name == "Arial" and cell.font.sz == 11
                                for sheet in workbook for cell in sheet[1]))
            workbook.close()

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

    def test_discovery_and_research_stop_and_resume_independently(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"SOLASO_SEARXNG_URL": ""}):
            root = Path(temp)
            path = root / "research.sqlite3"
            store = MerchantStore(root / "catalog.sqlite3")
            queue = ResearchQueue(path, store)
            grid = GridQueue(root)
            grid.initialize(make_grid((10.0, 106.0, 10.01, 106.01), 1500))
            cell = grid.next_pending()
            cell["status"] = "running"
            grid.save(cell)
            store.ingest([MERCHANT], source="Discovery", batch="mock-cell")
            self.assertEqual(queue.enqueue([MERCHANT, MERCHANT], 10, "Deep Search"), 1)

            entered, release, stop = (threading.Event() for _ in range(3))
            errors = []

            class Fetcher:
                def fetch(self, url, *_):
                    entered.set()
                    if not release.wait(5):
                        raise RuntimeError("Mock research gate timed out")
                    if stop.is_set():
                        raise EnrichmentError("Mock request cancelled")
                    return url, BODY

            def research():
                try:
                    queue.run(stop, {}, fetcher=Fetcher(), resource_check=lambda: True)
                except Exception as exc:
                    errors.append(exc)

            discovery = SourceLease(root / "source_worker.lock")
            first = threading.Thread(target=research)
            try:
                first.start()
                self.assertTrue(entered.wait(5))
                self.assertEqual(queue.dashboard()[0], {"running": 1})
                store.ingest([MERCHANT], source="Discovery", batch="mock-cell-retry")
                with self.assertRaises(RuntimeError):
                    queue.run(threading.Event(), {})
                stop.set()
                release.set()
                first.join(5)
                self.assertFalse(first.is_alive())
                self.assertEqual(queue.dashboard()[0], {"pending": 1})
                self.assertEqual(grid.counts(), {"running": 1})

                entered.clear()
                release.clear()
                stop.clear()
                second = threading.Thread(target=research)
                second.start()
                self.assertTrue(entered.wait(5))
                cell["status"] = "stopped"
                grid.save(cell)
                discovery.close()
                self.assertEqual(queue.dashboard()[0], {"running": 1})
                release.set()
                second.join(5)
                self.assertFalse(second.is_alive())
                self.assertEqual(queue.dashboard()[0], {"done": 1})
                self.assertEqual(grid.counts(), {"stopped": 1})
            finally:
                release.set()
                discovery.close()
            self.assertEqual(errors, [])
            reopened_grid = GridQueue(root)
            reopened_grid.retry_incomplete()
            resumed = reopened_grid.next_pending()
            resumed["status"] = "done"
            reopened_grid.save(resumed)
            reopened_research = ResearchQueue(path, store)
            self.assertEqual(reopened_research.dashboard()[0], {"done": 1})
            self.assertEqual(reopened_grid.counts(), {"done": 1})
            self.assertEqual(len(list(store.records())), 1)
            for database in (path, reopened_grid.path, store.path):
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_provider_health_discovery_cache_and_persistent_rate_limit(self):
        discovered = "https://fixturecafe.example/contact"
        calls = []

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                path = urlsplit(self.path)
                if path.path == "/config":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"engines": [
                        {"name": "fixture", "enabled": True, "categories": ["general", "web"]},
                    ]}).encode())
                    return
                query = parse_qs(path.query)["q"][0]
                calls.append((path.path, query))
                if query == "limited":
                    self.send_response(429)
                    self.send_header("Retry-After", "120")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                url = discovered + ("/branch-2" if "50 Fixture Street" in query else "")
                self.wfile.write(json.dumps({"results": [{"url": url}]}).encode())

        class Fetcher:
            def fetch(self, url, *_):
                return url, BODY

        with tempfile.TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            path = Path(temp) / "research.sqlite3"
            queue = ResearchQueue(path)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict("os.environ", {"SOLASO_SEARXNG_URL": endpoint}):
                    queue.provider_health(endpoint)
                    merchant = {**MERCHANT, "website": ""}
                    second = {**merchant, "place_id": "fixture-branch-2", "address": "50 Fixture Street, HCMC"}
                    queue.enqueue([merchant, second], 2, "Quick Search")
                    def fetch_branch(url, *_):
                        street = "50 Fixture Street" if url.endswith("/branch-2") else "25 Fixture Street"
                        schema = json.dumps({"@type": "Restaurant", "name": "Fixture Cafe", "url": url,
                                             "address": {"streetAddress": street}})
                        return url, BODY.replace("25 Fixture Street", street) + (
                            f'<script type="application/ld+json">{schema}</script>'
                        )

                    with patch.object(Fetcher, "fetch", side_effect=fetch_branch):
                        metrics = {}
                        queue.run(threading.Event(), metrics, fetcher=Fetcher(), resource_check=lambda: True)
                    self.assertEqual(queue.dashboard()[0], {"done": 2})
                    self.assertEqual({row["source_url"] for row in queue.evidence()},
                                     {discovered, discovered + "/branch-2"})
                    branch_one_query = next(query for _, query in calls if "25 Fixture Street" in query)
                    self.assertEqual(queue.search(endpoint, branch_one_query, threading.Event(), metrics), [discovered])
                    self.assertEqual(metrics["provider_cache_hits"], 1)
                    self.assertEqual(metrics["provider_completed"], 2)
                    self.assertEqual(len(metrics["provider_discovered"]), 2)
                    self.assertEqual(queue.engine_health(endpoint + "/search")[0]["useful"], 2)
                    self.assertEqual(len(calls), 3)
                    with self.assertRaisesRegex(SourceBlocked, "429"):
                        queue.search(endpoint, "limited", threading.Event())
                    with self.assertRaisesRegex(EnrichmentError, "429"):
                        ResearchQueue(path).provider_health(endpoint)
                    self.assertEqual(len(calls), 4)
                    self.assertTrue(all(route == "/search" for route, _ in calls))
            finally:
                server.shutdown()
                worker.join(5)

    def test_engine_cooldown_preserves_healthy_engines_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = ResearchQueue(Path(temp) / "research.sqlite3")
            endpoint = "http://127.0.0.1:8080/search"
            engines = ["blocked", "healthy one", "healthy two"]
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.executemany("INSERT INTO research_engine_health(endpoint,engine) VALUES (?,?)",
                               [(endpoint, engine) for engine in engines])
            calls = []

            def request(*_, engine):
                calls.append(engine)
                if engine == "blocked":
                    raise EnrichmentError("CAPTCHA")
                return [f"https://fixture.example/contact?utm_source={engine.replace(' ', '')}"]

            with (patch.object(queue, "engine_inventory", return_value=engines),
                  patch.object(queue, "_request_search", side_effect=request)):
                self.assertEqual(len(queue.search(endpoint, "first", threading.Event())), 1)
                self.assertEqual(len(queue.search(endpoint, "first", threading.Event())), 1)
                self.assertEqual(len(queue.search(endpoint, "second", threading.Event())), 1)
            self.assertEqual(calls, ["blocked", "healthy one", "healthy two", "healthy one", "healthy two"])
            health = {row["engine"]: row for row in ResearchQueue(queue.path).engine_health(endpoint)}
            self.assertGreater(health["blocked"]["retry_at"], 0)
            self.assertEqual(health["blocked"]["failed"], 1)
            self.assertEqual(health["healthy two"]["hits"], 1)

    def test_provider_retries_timeout_once(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = ResearchQueue(Path(temp) / "research.sqlite3")
            stop = threading.Event()
            endpoint = "http://127.0.0.1:8080/search"
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute("INSERT INTO research_engine_health(endpoint,engine) VALUES (?,?)", (endpoint, "fixture"))
            with (patch.object(queue, "engine_inventory", return_value=["fixture"]),
                  patch.object(queue.enrichment, "wait_for_host") as throttle,
                  patch.object(stop, "wait", return_value=False),
                  patch("merchant_research.build_opener") as opener):
                opener.return_value.open.side_effect = URLError(TimeoutError("mock timeout"))
                metrics = {}
                with self.assertRaisesRegex(EnrichmentError, "mock timeout"):
                    queue.search(endpoint, "test timeout", stop, metrics)
                self.assertEqual(opener.return_value.open.call_count, 2)
                self.assertEqual(throttle.call_count, 2)
                self.assertEqual(metrics["provider_failures"], 1)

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
