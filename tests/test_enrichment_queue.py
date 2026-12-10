import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from enrichment_queue import (
    EnrichmentError,
    EnrichmentQueue,
    SourceBlocked,
    _extract_website_findings,
    _normalize_phone,
)


class FakeFetcher:
    def __init__(self, page_html):
        self.page_html = page_html
        self.calls = []

    def fetch(self, website, queue, stop_event):
        self.calls.append(website)
        return website, self.page_html


class EnrichmentQueueTests(unittest.TestCase):
    def test_phone_classification_and_potential_zalo_are_deterministic(self):
        self.assertEqual(
            _normalize_phone("+84 90 123 4567"),
            ("+84901234567", "Di động", "0901234567"),
        )
        self.assertEqual(
            _normalize_phone("028 3822 1234"),
            ("+842838221234", "Cố định", "02838221234"),
        )
        self.assertIsNone(_normalize_phone("12345"))

    def test_page_extraction_only_returns_public_page_evidence(self):
        values, evidence = _extract_website_findings(
            "https://merchant.example/",
            """
            <html><body>
              <a href="tel:0901234567">Call</a>
              <a href="mailto:hello@merchant.example">Email</a>
              <a href="https://www.facebook.com/merchant">Facebook</a>
              <a href="https://www.instagram.com/merchant">Instagram</a>
              <a href="https://zalo.me/0901234567">Zalo</a>
              <a href="https://t.me/merchant">Telegram</a>
              <script>fake@hidden.example</script>
            </body></html>
            """,
        )
        self.assertEqual(values["phone"], "+84901234567")
        self.assertEqual(values["phone_type"], "Di động")
        self.assertEqual(values["hotline"], "+84901234567")
        self.assertEqual(values["emails"], "hello@merchant.example")
        self.assertEqual(
            values["facebook"], "https://www.facebook.com/merchant"
        )
        self.assertEqual(
            values["instagram"], "https://www.instagram.com/merchant"
        )
        self.assertEqual(values["zalo"], "https://zalo.me/0901234567")
        self.assertEqual(values["other_social"], "https://t.me/merchant")
        self.assertNotIn("hidden.example", values["emails"])
        self.assertEqual(evidence["email"], "https://merchant.example/")

    def test_queue_and_website_cache_avoid_reprocessing_same_source(self):
        page = """
        <a href="mailto:owner@shop.example">Email</a>
        <a href="https://www.facebook.com/shop">Facebook</a>
        """
        with tempfile.TemporaryDirectory() as directory:
            queue = EnrichmentQueue(Path(directory) / "enrichment.sqlite3")
            records = [
                {
                    "place_id": "branch-1",
                    "title": "Shop One",
                    "website": "https://shop.example/",
                    "phone": "0901234567",
                },
                {
                    "place_id": "branch-2",
                    "title": "Shop Two",
                    "website": "https://shop.example/",
                    "phone": "0907654321",
                },
            ]
            self.assertEqual(queue.enqueue(records), 2)
            self.assertEqual(queue.enqueue(records), 0)

            fetcher = FakeFetcher(page)
            queue.run(fetcher, threading.Event())
            self.assertEqual(fetcher.calls, ["https://shop.example/"])
            self.assertEqual(queue.counts(), {"done": 2})

            queue.apply_results(records)
            self.assertEqual(records[0]["phone_type"], "Di động")
            self.assertEqual(
                records[0]["zalo"], "https://zalo.me/0901234567"
            )
            self.assertEqual(records[0]["emails"], "owner@shop.example")
            self.assertIn("potential link, unverified", records[0]["_enrichment_evidence"])
            self.assertEqual(records[0]["place_id"], "branch-1")

    def test_existing_fields_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = EnrichmentQueue(Path(directory) / "queue.sqlite3")
            record = {
                "place_id": "place-1",
                "website": "https://shop.example/",
                "phone": "0901234567",
                "emails": "known@shop.example",
                "facebook": "https://www.facebook.com/known",
            }
            queue.enqueue([record])
            fetcher = FakeFetcher("""
                <a href="mailto:other@shop.example">Email</a>
                <a href="https://www.facebook.com/other">Facebook</a>
            """)
            queue.run(fetcher, threading.Event())
            queue.apply_results([record])
            self.assertEqual(record["emails"], "known@shop.example")
            self.assertEqual(
                record["facebook"], "https://www.facebook.com/known"
            )

    def test_user_stop_returns_claimed_task_to_pending(self):
        class StoppingFetcher:
            def fetch(self, website, queue, stop_event):
                stop_event.set()
                raise EnrichmentError("Stopped by user.")

        with tempfile.TemporaryDirectory() as directory:
            queue = EnrichmentQueue(Path(directory) / "queue.sqlite3")
            queue.enqueue([{
                "place_id": "place-1",
                "website": "https://shop.example/",
            }])
            event = threading.Event()
            self.assertEqual(
                queue.run_one(StoppingFetcher(), event), "stopped"
            )
            self.assertEqual(queue.counts(), {"pending": 1})

    def test_interrupted_running_task_can_be_resumed(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = EnrichmentQueue(Path(directory) / "queue.sqlite3")
            queue.enqueue([{"place_id": "place-1", "phone": "0901234567"}])
            self.assertIsNotNone(queue._claim())
            self.assertEqual(queue.counts(), {"running": 1})
            queue.resume_interrupted()
            self.assertEqual(queue.counts(), {"pending": 1})

    def test_access_denial_blocks_queue_without_touching_pending_tasks(self):
        class BlockingFetcher:
            def fetch(self, website, queue, stop_event):
                raise SourceBlocked("HTTP 429")

        with tempfile.TemporaryDirectory() as directory:
            queue = EnrichmentQueue(Path(directory) / "queue.sqlite3")
            queue.enqueue([
                {"place_id": "place-1", "website": "https://shop.example/"},
                {"place_id": "place-2", "website": "https://shop.example/"},
            ])
            self.assertEqual(
                queue.run_one(BlockingFetcher(), threading.Event()),
                "blocked",
            )
            self.assertEqual(queue.counts(), {"blocked": 1, "pending": 1})

    def test_public_url_validation_rejects_non_https_and_private_addresses(self):
        from enrichment_queue import _validate_public_https_url

        with self.assertRaises(EnrichmentError):
            _validate_public_https_url("http://merchant.example/")
        with patch(
            "enrichment_queue.socket.getaddrinfo",
            return_value=[(None, None, None, None, ("127.0.0.1", 443))],
        ):
            with self.assertRaises(EnrichmentError):
                _validate_public_https_url("https://merchant.example/")


if __name__ == "__main__":
    unittest.main()
