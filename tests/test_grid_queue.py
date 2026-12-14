import csv
import json
import math
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from grid_scan import AutoPerformanceManager, GridQueue, make_grid


def grid_for_size(rows, columns):
    cell_size_m = 200
    center_latitude = 10
    center_longitude = 106
    latitude_step = cell_size_m / 111_320
    longitude_step = cell_size_m / (
        111_320 * math.cos(math.radians(center_latitude))
    )
    bounds = (
        center_latitude - rows * latitude_step / 2,
        center_longitude - columns * longitude_step / 2,
        center_latitude + rows * latitude_step / 2,
        center_longitude + columns * longitude_step / 2,
    )
    return make_grid(bounds, cell_size_m), bounds


class FakeScanner:
    def is_file(self):
        return True

    def __str__(self):
        return "scanner.exe"


class FakeProcess:
    pid = 2_147_483_000
    returncode = None

    def poll(self):
        return self.returncode


class GridQueueScaleTests(unittest.TestCase):
    def test_fast_cache_batches_do_not_resample_cpu_before_one_second(self):
        with (patch.object(app.time, "monotonic", side_effect=[1.0, 1.2, 2.1]),
              patch.object(app, "snapshot", side_effect=[{"cpu": 5.0}, {"cpu": 30.0}]) as sample):
            scan = {}
            self.assertEqual([app._grid_resources(scan)["cpu"] for _ in range(3)], [5.0, 5.0, 30.0])
            self.assertEqual(sample.call_count, 2)

    def test_parallel_cached_cells_commit_independently_without_source_launch(self):
        layout, region = grid_for_size(2, 2)
        from convert import SOURCE_FIELDS
        from scan_history import ScanHistory

        with (tempfile.TemporaryDirectory() as temporary, patch.object(app, "ROOT", Path(temporary)),
              patch.object(app, "_launch_next_cell")):
            scan = app.start_grid_scan(layout, ["Cafe"], 200, 1, None, {}, region)
            try:
                history = ScanHistory(Path(temporary) / "scan_history.sqlite3")
                for index, cell in enumerate(scan["queue"].page(3)):
                    path = Path(temporary) / f"fixture-{index}.csv"
                    with path.open("w", encoding="utf-8", newline="") as stream:
                        writer = csv.DictWriter(stream, (*dict.fromkeys(SOURCE_FIELDS.values()), "place_id"))
                        writer.writeheader()
                        writer.writerow({"title": f"Fixture {index}", "place_id": str(index),
                                         "latitude": 10, "longitude": 106})
                    history.record("historic", [], (history.signature(scan, cell, app.SCANNER), path))
                barrier = threading.Barrier(3)
                prepare = app._prepare_cached_csv

                def simultaneous(path):
                    barrier.wait(timeout=5)
                    return prepare(path)

                with (patch.object(app, "local_worker_count", return_value=4),
                      patch.object(app, "_prepare_cached_csv", side_effect=simultaneous),
                      patch.object(app.subprocess, "Popen") as source):
                    self.assertTrue(app._reuse_cached_cells(scan, scan["queue"].next_pending(), history, {}))
                    source.assert_not_called()
                self.assertEqual(scan["cache_workers_last"], 3)
                self.assertEqual(scan["queue"].counts(), {"done": 3, "pending": 1})
                self.assertEqual(scan["merchant_store"].summary()["total"], 3)
                self.assertTrue((Path(scan["run_dir"]) / "collected.csv").is_file())
            finally:
                app._release_job(scan)

    def test_geometry_keeps_target_rows_outside_clipped_cell_and_rejects_invalid_points(self):
        from shapely.geometry import Polygon, mapping

        region = (10, 106, 11, 107)
        cell = {"id": "fixture", "attempt": 1, "status": "done", "bounds": region,
                "geometry": mapping(Polygon([(106, 10), (107, 10), (106, 11)]))}
        points = [(10.2, 106.2), (10.9, 106.9), (106.2, 10.2)]
        rows = [{"latitude": y, "longitude": x} for y, x in points]
        scan = {"region_bounds": region, "record_batches": {"fixture:1": rows}}
        app._save_cell_discovery_metrics(scan, cell)
        metrics = cell["discovery_metrics"]
        self.assertEqual((metrics["inside_cell_bbox"], metrics["inside_cell"], metrics["inside_target"],
                          metrics["unknown_coordinates"]), (2, 1, 2, 1))

    def test_grid_start_blockers_explain_missing_prerequisites(self):
        blockers = app._grid_start_blockers(False, None, [], "", [])
        self.assertIn(
            "Vẽ một hình chữ nhật trên bản đồ để chọn vùng quét.", blockers
        )
        self.assertIn(
            "Chọn ít nhất một ngành hàng hoặc nhập từ khóa.", blockers
        )

        running_blockers = app._grid_start_blockers(
            True,
            (10.0, 106.0, 10.1, 106.1),
            [{}],
            "",
            ["Cafe"],
        )
        self.assertEqual(len(running_blockers), 1)
        self.assertIn("đang chạy", running_blockers[0])

    def test_scanner_spawn_failure_is_reported_and_leaves_queue_resumable(self):
        layout, bounds = grid_for_size(1, 2)
        filters = {
            "min_rating": 0.0,
            "min_reviews": 0,
            "require_phone": False,
            "require_website": False,
        }
        with tempfile.TemporaryDirectory() as project_dir:
            with (
                patch.object(app, "ROOT", Path(project_dir).resolve()),
                patch.object(app, "SCANNER", FakeScanner()),
                patch.object(app, "_running_gosom_pid", return_value=None),
                patch.object(AutoPerformanceManager, "allow_next_cell", return_value=True),
                patch(
                    "app.subprocess.Popen",
                    side_effect=OSError("simulated executable start failure"),
                ),
            ):
                scan = app.start_grid_scan(
                    layout,
                    ["Cafe"],
                    200,
                    1,
                    None,
                    filters,
                    bounds,
                )
                self.assertEqual(scan["status"], "interrupted")
                self.assertIn(
                    "simulated executable start failure", scan["error"]
                )
                self.assertEqual(
                    scan["queue"].counts(), {"failed": 1, "pending": 1}
                )
                self.assertIsNone(scan["process"])
                self.assertEqual(scan["active_cell_id"], "")

    def test_inactivity_exit_is_recorded_as_timeout_not_success(self):
        cell = {
            "id": "R001C001",
            "bounds": (10.0, 106.0, 10.1, 106.1),
            "status": "running",
            "raw_count": 0,
            "error": "",
        }

        class Queue:
            def get(self, cell_id):
                return cell if cell_id == cell["id"] else None

            def save(self, saved_cell):
                assert saved_cell is cell

        process = FakeProcess()
        process.returncode = 0
        scan = {
            "process": process,
            "queue": Queue(),
            "active_cell_id": cell["id"],
            "active_cpu_seconds": 0.0,
            "completed_cpu_seconds": 0.0,
            "timeouts": 0,
            "failed_cells": 0,
            "records": [],
            "target": None,
            "region_bounds": (10.0, 106.0, 10.1, 106.1),
            "filters": {},
            "maximum_coverage": True,
            "idle_timeout_seconds": 300,
        }
        with (
            patch.object(app, "_update_resources"),
            patch.object(
                app, "_scan_log", return_value="exiting because of inactivity"
            ),
            patch.object(app, "_collect_cell_results") as collect,
            patch.object(app, "_record_scan_log"),
            patch.object(app, "_save_checkpoint"),
            patch.object(app, "_launch_next_cell"),
            patch.object(app, "filter_records", return_value=([], {})),
        ):
            app._complete_grid_cell(scan)

        collect.assert_called_once_with(scan, cell, allow_partial=True)
        self.assertEqual(cell["status"], "timeout")
        self.assertEqual(scan["timeouts"], 1)
        self.assertEqual(scan["failed_cells"], 1)
        self.assertIsNone(scan["process"])

    def test_scanner_command_uses_configured_inactivity_duration(self):
        cell = {
            "id": "R001C001",
            "status": "pending",
            "bounds": (10.0, 106.0, 10.01, 106.01),
            "raw_count": 0,
        }

        class Queue:
            def next_pending(self):
                return cell

            def save(self, saved_cell):
                assert saved_cell is cell

        with tempfile.TemporaryDirectory() as run_dir:
            scan = {
                "status": "running",
                "queue": Queue(),
                "run_dir": run_dir,
                "depth": 1,
                "cell_size_m": 500,
                "queries": ["Cafe"],
                "idle_timeout_seconds": 300,
                "research_turn_after": 0,
            }
            with (
                app.RESEARCH_WORKER_LOCK,
                patch("app.subprocess.Popen", return_value=FakeProcess()) as popen,
                patch.object(app, "ROOT", Path(run_dir)),
                patch.object(app, "_save_checkpoint"),
                patch.object(app, "_tracked_processes"),
                patch.object(app, "_update_resources"),
                patch.object(app, "_running_gosom_pid", return_value=None),
                patch.object(AutoPerformanceManager, "allow_next_cell", return_value=True),
            ):
                app._launch_next_cell(scan)
                app._release_source(scan)

        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("-exit-on-inactivity") + 1], "300s")
        self.assertEqual(command[command.index("-c") + 1], "1")
        self.assertEqual(command[command.index("-geo") + 1], "10.0050000,106.0050000")
        self.assertTrue(1 <= int(command[command.index("-zoom") + 1]) <= 21)
        self.assertNotIn("-grid-bbox", command)
        self.assertNotIn("-grid-strict", command)

    def test_selected_region_filter_keeps_results_outside_planning_cell(self):
        region = (10.0, 106.0, 10.03, 106.03)
        records = [
            {
                "place_id": "inside-cell",
                "title": "Inside cell",
                "address": "A",
                "latitude": "10.005",
                "longitude": "106.005",
            },
            {
                "place_id": "inside-region",
                "title": "Inside region outside cell",
                "address": "B",
                "latitude": "10.02",
                "longitude": "106.02",
            },
            {
                "place_id": "outside-region",
                "title": "Outside region",
                "address": "C",
                "latitude": "10.04",
                "longitude": "106.04",
            },
        ]

        leads, metrics = app.filter_records(
            records,
            [],
            [],
            [],
            target=None,
            region_bounds=region,
        )

        self.assertEqual(
            {record["place_id"] for record in leads},
            {"inside-cell", "inside-region"},
        )
        self.assertEqual(metrics["spatial_excluded"], 1)

    def test_collection_count_ignores_quality_filters_and_keeps_unknown_or_closed(self):
        bounds = (10.0, 106.0, 10.1, 106.1)
        records = [
            {
                "place_id": "low-quality",
                "title": "Low quality lead",
                "address": "A",
                "latitude": "10.01",
                "longitude": "106.01",
                "review_rating": "2.0",
                "review_count": "1",
                "status": "",
            },
            {
                "place_id": "closed",
                "title": "Closed lead",
                "address": "B",
                "latitude": "10.02",
                "longitude": "106.02",
                "status": "Closed permanently",
            },
            {
                "place_id": "outside",
                "title": "Outside lead",
                "address": "C",
                "latitude": "10.2",
                "longitude": "106.2",
            },
        ]
        scan = {
            "records": records,
            "maximum_coverage": False,
            "target": 1,
            "region_bounds": bounds,
            "filters": {
                "min_rating": 4.5,
                "min_reviews": 100,
                "require_phone": True,
                "require_website": True,
                "exclude_closed": True,
            },
        }

        app._refresh_valid_count(scan)

        self.assertEqual(scan["valid_count"], 2)
        self.assertEqual(
            {record["place_id"] for record in scan["unique_records"]},
            {"low-quality", "closed"},
        )
        self.assertEqual(scan["in_region_count"], 2)
        self.assertEqual(scan["outside_region_count"], 1)

    def test_dedup_keeps_distinct_branches_and_only_merges_confirmed_matches(self):
        records = [
            {"place_id": "p1", "title": "Same shop", "address": "Same address"},
            {"place_id": "p1", "title": "Same shop", "address": "Same address"},
            {"place_id": "p2", "title": "Same shop", "address": "Same address"},
            {
                "place_id": "p3",
                "title": "Same shop",
                "address": "Same address",
                "link": "https://www.google.com/maps/place/shop/data=!1sp3",
            },
            {
                "place_id": "p4",
                "title": "Same shop",
                "address": "Same address",
                "link": "https://www.google.com/maps/place/shop/data=!1sp3",
            },
            {
                "title": "Anonymous shop",
                "address": "Another address",
                "phone": "0900000000",
                "latitude": "10.000000",
                "longitude": "106.000000",
            },
            {
                "title": "Anonymous shop",
                "address": "Another address",
                "phone": "0900000000",
                "latitude": "10.000000",
                "longitude": "106.000000",
            },
            {
                "title": "Anonymous shop",
                "address": "Another address",
                "phone": "0900000000",
                "latitude": "10.000200",
                "longitude": "106.000200",
            },
            {"title": "Unidentified shop", "address": "Third address"},
            {"title": "Unidentified shop", "address": "Third address"},
        ]

        leads, metrics = app.filter_records(
            records, [], [], [], target=None, region_bounds=None
        )

        self.assertEqual(len(leads), 8)
        self.assertEqual(metrics["duplicates"], 2)
        self.assertEqual(
            {record.get("place_id") for record in leads if record.get("place_id")},
            {"p1", "p2", "p3", "p4"},
        )

    def test_category_synonyms_share_query_and_filter_normalization(self):
        queries = app.build_queries(
            [
                "Cafe",
                "Coffee shop",
                "Quán cà phê",
                "Trà sữa",
                "Bubble tea",
                "Quán ăn bình dân",
                "Casual dining",
            ],
            [],
        )
        self.assertEqual(
            queries,
            ["Quán cà phê", "Trà sữa", "Quán ăn bình dân"],
        )

        leads, _ = app.filter_records(
            [{"category": "Coffee shop", "title": "Local coffee"}],
            ["Quán cà phê"],
            [],
            [],
            target=None,
        )
        self.assertEqual(len(leads), 1)

    def test_vietnamese_fb_categories_and_synonyms_are_normalized(self):
        queries = app.build_queries(
            [
                "Bánh canh",
                "Bánh canh cua",
                "Bún bò Huế",
                "Bun bo Hue",
                "Bún",
                "Bun shop",
                "Phở",
                "Pho restaurant",
                "Cơm tấm",
                "Broken rice restaurant",
            ],
            [],
        )
        self.assertEqual(
            queries,
            ["Bánh canh", "Bún bò Huế", "Bún", "Phở", "Cơm tấm"],
        )
        self.assertEqual(
            app.normalize_category("Bánh canh cua"),
            app.normalize_category("Bánh canh"),
        )

    def test_collection_keeps_quality_unknown_and_phone_missing_records(self):
        self.assertEqual(
            app._collection_filters(),
            {
                "min_rating": 0.0,
                "min_reviews": 0,
                "require_phone": False,
                "require_website": False,
                "exclude_closed": False,
            },
        )
        bounds = (10.0, 106.0, 10.1, 106.1)
        records = [
            {
                "place_id": "no-phone",
                "title": "Small cafe",
                "address": "A",
                "latitude": "10.01",
                "longitude": "106.01",
                "review_rating": "1.0",
                "review_count": "0",
                "status": "",
            },
            {
                "place_id": "has-phone",
                "title": "Local bakery",
                "address": "B",
                "latitude": "10.02",
                "longitude": "106.02",
                "phone": "0900000000",
            },
        ]

        collected, collection_metrics = app.filter_records(
            records,
            [],
            [],
            [],
            exclude_closed=False,
            target=None,
            region_bounds=bounds,
        )
        bd_list, bd_metrics = app.filter_records(
            records,
            [],
            [],
            [],
            require_phone=True,
            exclude_closed=False,
            target=None,
            region_bounds=bounds,
        )

        self.assertEqual(len(collected), 2)
        self.assertEqual(collection_metrics["excluded_reasons"], {})
        self.assertEqual([item["place_id"] for item in bd_list], ["has-phone"])
        self.assertEqual(
            bd_metrics["excluded_reasons"],
            {"Thiếu số điện thoại từ nguồn": 1},
        )

    def test_done_cell_is_not_marked_coverage_verified(self):
        self.assertEqual(
            app._coverage_status_label(
                {"status": "done", "coverage_status": "unverified"}
            ),
            "Chưa xác minh độ bao phủ",
        )
        self.assertEqual(
            app._coverage_status_label(
                {"status": "done", "coverage_status": "verified"}
            ),
            "Đã xác minh độc lập",
        )

    def test_lead_classification_uses_only_available_contact_and_location_fields(self):
        cases = (
            ({"phone": "0900000000"}, "Có thể liên hệ ngay"),
            ({"website": "https://example.test"}, "Cần bổ sung thông tin"),
            ({"address": "A"}, "Cần khảo sát trực tiếp"),
            ({"status": "Unknown"}, "Cần xác minh thêm"),
        )
        for record, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(app.classify_lead(record), expected)

    def test_grid_export_persists_only_unique_in_region_records(self):
        records = [
            {
                "place_id": "inside",
                "title": "Inside",
                "latitude": "10.01",
                "longitude": "106.01",
            },
            {
                "place_id": "outside",
                "title": "Outside",
                "latitude": "10.2",
                "longitude": "106.2",
            },
        ]
        scan = {
            "records": records,
            "raw_fieldnames": ["place_id", "title", "latitude", "longitude"],
            "region_bounds": (10.0, 106.0, 10.1, 106.1),
            "status": "done",
            "failed_cells": 0,
        }
        with tempfile.TemporaryDirectory() as output_dir:
            with patch.object(app, "ROOT", Path(output_dir)):
                app._persist_grid_results(scan)
                with (Path(output_dir) / "grid_scan_latest.csv").open(
                    "r", encoding="utf-8-sig", newline=""
                ) as csv_file:
                    exported = list(csv.DictReader(csv_file))

        self.assertEqual([record["place_id"] for record in exported], ["inside"])

    def test_workbook_keeps_axio_columns_and_adds_lead_classification(self):
        record = {
            "title": "Field survey",
            "address": "A",
            "latitude": "10",
            "longitude": "106",
            "status": "",
            "phone_type": "Di động",
            "zalo": "https://zalo.me/0900000000",
            "emails": "owner@example.test",
            "_enrichment_checked_at": "2026-12-09T00:00:00+00:00",
            "_enrichment_sources": "https://example.test/",
            "_enrichment_evidence": '{"email":"https://example.test/"}',
        }
        from io import BytesIO
        from openpyxl import load_workbook

        workbook = load_workbook(BytesIO(app.build_workbook([record], "offline", "")))

        self.assertEqual(
            tuple(cell.value for cell in workbook["Leads"][1]), app.HEADERS
        )
        verification = workbook["Verification"]
        headers = [cell.value for cell in verification[1]]
        classification_column = headers.index("Lead classification") + 1
        self.assertEqual(
            verification.cell(2, classification_column).value,
            "Có thể liên hệ ngay",
        )
        self.assertEqual(
            workbook["Leads"].cell(2, app.HEADERS.index("Loại SĐT") + 1).value,
            "Di động",
        )
        self.assertEqual(
            workbook["Leads"].cell(2, app.HEADERS.index("Link Zalo") + 1).value,
            "https://zalo.me/0900000000",
        )
        self.assertIn("enrichment evidence", headers)
        self.assertEqual(workbook["Leads"].max_column, 26)

    def test_export_modes_select_all_phone_zalo_and_survey_records(self):
        records = [
            {"place_id": "phone", "phone": "0900000000"},
            {"place_id": "zalo", "zalo": "https://zalo.me/0900000001"},
            {"place_id": "survey", "address": "No contacts"},
        ]
        self.assertEqual(
            len(app._select_export_records(records, "Toàn bộ Merchant")), 3
        )
        self.assertEqual(
            [record["place_id"] for record in app._select_export_records(
                records, "Merchant có điện thoại"
            )],
            ["phone"],
        )
        self.assertEqual(
            [record["place_id"] for record in app._select_export_records(
                records, "Merchant có Zalo"
            )],
            ["zalo"],
        )
        self.assertEqual(
            [record["place_id"] for record in app._select_export_records(
                records, "Thiếu thông tin cần khảo sát"
            )],
            ["survey"],
        )

    def test_active_csv_is_not_reparsed_without_a_file_change(self):
        cell = {"id": "R001C001"}

        class Queue:
            def get(self, cell_id):
                return cell if cell_id == cell["id"] else None

        scan = {
            "queue": Queue(),
            "active_cell_id": cell["id"],
            "active_output_path": "cell.csv",
            "records": [],
            "record_batches": {},
        }
        with (
            patch.object(app, "_file_signature", return_value=(10, 1)),
            patch.object(app, "_collect_cell_results") as collect,
        ):
            self.assertFalse(app._refresh_active_results(scan))
            self.assertFalse(app._refresh_active_results(scan))

        collect.assert_called_once()

    def test_full_app_refresh_is_throttled_for_partial_rows(self):
        scan = {
            "ui_refresh_pending": True,
            "last_full_render_monotonic": 10.0,
        }
        self.assertFalse(app._full_app_refresh_due(scan, now=39.9))
        self.assertTrue(app._full_app_refresh_due(scan, now=40.0))
        self.assertFalse(app._full_app_refresh_due(scan, now=40.1))

    def test_resource_manager_pauses_and_resumes_with_memory_hysteresis(self):
        total = 16 * 1024**3
        state = {}
        self.assertFalse(
            AutoPerformanceManager.allow_next_cell(
                total, int(1.5 * 1024**3), state, now=0
            )
        )
        self.assertTrue(state["paused"])
        self.assertFalse(
            AutoPerformanceManager.allow_next_cell(
                total, int(3.2 * 1024**3), state, now=10
            )
        )
        self.assertFalse(
            AutoPerformanceManager.allow_next_cell(
                total, int(3.2 * 1024**3), state, now=69.9
            )
        )
        self.assertTrue(
            AutoPerformanceManager.allow_next_cell(
                total, int(3.2 * 1024**3), state, now=70
            )
        )
        self.assertFalse(state["paused"])

    def test_resource_manager_resets_recovery_when_ram_drops(self):
        total = 16 * 1024**3
        state = {"paused": True, "healthy_since": 0.0}
        self.assertFalse(
            AutoPerformanceManager.allow_next_cell(
                total, int(2.5 * 1024**3), state, now=30
            )
        )
        self.assertIsNone(state["healthy_since"])

    def test_retry_does_not_requeue_completed_cells(self):
        with tempfile.TemporaryDirectory() as run_dir:
            queue = GridQueue(run_dir)
            queue.initialize([
                {"id": "R001C001", "status": "done"},
                {"id": "R001C002", "status": "pending"},
            ])

            queue.retry_incomplete()

            self.assertEqual(queue.counts(), {"done": 1, "pending": 1})
            self.assertEqual(queue.next_pending()["id"], "R001C002")

    def test_format_mb_returns_nullable_numeric_values(self):
        self.assertIsNone(app._format_mb(None))
        self.assertEqual(app._format_mb(1_048_576), 1.0)

    def test_grid_log_metrics_separate_cell_bounds_from_search_results(self):
        bounds = (10.0, 106.0, 10.01, 106.01)
        entries = [
            {
                "job": (
                    "Job{URL: https://www.google.com/maps/place/Inside/"
                    "data=!1splace-inside!8m2!3d10.005!4d106.005}"
                ),
                "status": "success",
                "message": "job finished",
            },
            {
                "job": (
                    "Job{URL: https://www.google.com/maps/place/Outside/"
                    "data=!1splace-outside!8m2!3d10.02!4d106.02}"
                ),
                "status": "success",
                "message": "job finished",
            },
            {
                "job": (
                    "Job{URL: https://www.google.com/maps/place/Failed/"
                    "data=!1splace-failed!8m2!3d10.005!4d106.005}"
                ),
                "status": "failed",
                "message": "job finished",
            },
            {
                "job": "Job{URL: https://www.google.com/maps/search/Cafe}",
                "status": "success",
                "message": "job finished",
            },
        ]
        log_text = "\n".join(json.dumps(entry) for entry in entries)

        region_bounds = (10.0, 106.0, 10.015, 106.015)
        self.assertEqual(
            app._parse_grid_log_metrics(log_text, bounds, region_bounds),
            {
                "raw_candidates": 2,
                "cell_bbox_excluded": 1,
                "cell_bbox_kept": 1,
                "target_region_kept": 1,
                "target_region_excluded": 1,
            },
        )

    def test_active_grid_log_metrics_buffer_partial_json_lines(self):
        bounds = (10.0, 106.0, 10.01, 106.01)
        line = json.dumps(
            {
                "job": (
                    "Job{URL: https://www.google.com/maps/place/Outside/"
                    "data=!1splace-outside!8m2!3d10.02!4d106.02}"
                ),
                "status": "success",
                "message": "job finished",
            }
        )
        scan = {}

        app._consume_grid_log_chunk(scan, line[:20], bounds, bounds)
        self.assertEqual(
            scan["active_grid_log_metrics"], app._empty_grid_log_metrics()
        )
        app._consume_grid_log_chunk(
            scan, line[20:], bounds, bounds, flush=True
        )

        self.assertEqual(
            scan["active_grid_log_metrics"],
            {
                "raw_candidates": 1,
                "cell_bbox_excluded": 1,
                "cell_bbox_kept": 0,
                "target_region_kept": 0,
                "target_region_excluded": 1,
            },
        )

    def test_resume_rebuilds_grid_log_metrics_from_all_attempts(self):
        with tempfile.TemporaryDirectory() as run_dir:
            queue = GridQueue(run_dir)
            cells = [
                {
                    "id": "R001C001",
                    "bounds": (10.0, 106.0, 10.01, 106.01),
                },
                {
                    "id": "R001C002",
                    "bounds": (10.01, 106.01, 10.02, 106.02),
                },
            ]
            queue.initialize(cells)
            first = queue.get("R001C001")
            first["attempt"] = 2
            queue.save(first)
            second = queue.get("R001C002")
            second["attempt"] = 1
            queue.save(second)
            logs = {
                "R001C001.log": (
                    "https://www.google.com/maps/place/Inside/data="
                    "!1splace-one!8m2!3d10.005!4d106.005"
                ),
                "R001C001.attempt2.log": (
                    "https://www.google.com/maps/place/Outside/data="
                    "!1splace-two!8m2!3d10.02!4d106.02"
                ),
                "R001C002.log": (
                    "https://www.google.com/maps/place/Inside/data="
                    "!1splace-three!8m2!3d10.015!4d106.015"
                ),
            }
            for name, url in logs.items():
                entry = {
                    "job": f"Job{{URL: {url}}}",
                    "status": "success",
                    "message": "job finished",
                }
                (Path(run_dir) / name).write_text(
                    json.dumps(entry) + "\n", encoding="utf-8"
                )

            self.assertEqual(
                app._rebuild_grid_log_metrics(
                    run_dir, queue, (10.0, 106.0, 10.018, 106.018)
                ),
                {
                    "raw_candidates": 3,
                    "cell_bbox_excluded": 1,
                    "cell_bbox_kept": 2,
                    "target_region_kept": 2,
                    "target_region_excluded": 1,
                },
            )

    def test_log_metrics_upgrade_excludes_active_attempt_from_rebuilt_totals(self):
        with tempfile.TemporaryDirectory() as run_dir:
            queue = GridQueue(run_dir)
            queue.initialize([{
                "id": "R001C001",
                "bounds": (10.0, 106.0, 10.01, 106.01),
                "status": "running",
            }])
            cell = queue.get("R001C001")
            cell["attempt"] = 1
            queue.save(cell)
            log_path = Path(run_dir) / "R001C001.log"
            entry = {
                "job": (
                    "Job{URL: https://www.google.com/maps/place/OutsideCell/"
                    "data=!1splace-one!8m2!3d10.015!4d106.015}"
                ),
                "status": "success",
                "message": "job finished",
            }
            log_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
            scan = {
                "queue": queue,
                "run_dir": run_dir,
                "region_bounds": (10.0, 106.0, 10.02, 106.02),
                "active_cell_id": "R001C001",
                "active_log_path": str(log_path),
                "log_scan_offset": log_path.stat().st_size,
                "grid_log_metrics": {},
                "active_grid_log_metrics": {
                    "raw_candidates": 1,
                    "cell_bbox_excluded": 1,
                    "cell_bbox_kept": 0,
                },
            }

            app._upgrade_scan_grid_log_metrics(scan)

            self.assertEqual(
                scan["grid_log_metrics"],
                app._empty_grid_log_metrics(),
            )
            self.assertEqual(
                scan["active_grid_log_metrics"]["target_region_kept"],
                1,
            )
            self.assertEqual(
                scan["grid_log_metrics"]["raw_candidates"]
                + scan["active_grid_log_metrics"]["raw_candidates"],
                1,
            )

    def test_grid_sizes_are_persisted_and_processed_in_order(self):
        cases = ((840, 28, 30), (1000, 25, 40), (5000, 50, 100), (10000, 100, 100))
        for expected_total, rows, columns in cases:
            with self.subTest(total=expected_total), tempfile.TemporaryDirectory() as run_dir:
                layout, _ = grid_for_size(rows, columns)
                self.assertEqual(len(layout), expected_total)

                queue = GridQueue(run_dir)
                queue.initialize(layout)

                self.assertEqual(queue.total(), expected_total)
                self.assertEqual(queue.counts(), {"pending": expected_total})
                first = queue.next_pending()
                self.assertEqual(first["id"], "R001C001")
                first["status"] = "running"
                first["raw_count"] = 7
                queue.save(first)
                queue.update_raw_counts({first["id"]: 7})

                self.assertEqual(queue.next_pending()["id"], "R001C002")
                self.assertEqual(queue.get(first["id"])["raw_count"], 7)
                self.assertEqual(len(queue.page(100)), 100)
                queue.retry_incomplete()
                self.assertEqual(queue.counts(), {"pending": expected_total})

    def test_backend_checkpoint_and_resume_do_not_materialize_cells(self):
        layout, bounds = grid_for_size(100, 100)
        with tempfile.TemporaryDirectory() as project_dir:
            with (
                patch.object(app, "ROOT", Path(project_dir).resolve()),
                patch.object(app, "SCANNER", FakeScanner()),
                patch.object(app, "_running_gosom_pid", return_value=None),
                patch.object(AutoPerformanceManager, "allow_next_cell", return_value=True),
                patch("app.subprocess.Popen", return_value=FakeProcess()),
            ):
                scan = app.start_grid_scan(
                    layout,
                    ["Cafe"],
                    200,
                    1,
                    None,
                    {
                        "min_rating": 0.0,
                        "min_reviews": 0,
                        "require_phone": False,
                        "require_website": False,
                    },
                    bounds,
                    cell_timeout_seconds=None,
                )
                self.assertTrue(scan["maximum_coverage"])
                self.assertNotIn("cells", scan)
                self.assertEqual(scan["queue"].total(), 10000)
                self.assertEqual(
                    scan["queue"].counts(), {"pending": 9999, "running": 1}
                )

                checkpoint_path = Path(scan["run_dir"]) / "checkpoint.json"
                checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                self.assertEqual(checkpoint["version"], 2)
                self.assertTrue(checkpoint["maximum_coverage"])
                self.assertNotIn("cells", checkpoint)

                active = scan["queue"].get(scan["active_cell_id"])
                active["status"] = "stopped"
                scan["queue"].save(active)
                scan.update(
                    status="stopped",
                    active_cell_id="",
                    process=None,
                    process_identity=None,
                )
                app._save_checkpoint(scan)
                app._release_source(scan)
                app._release_job(scan)

                resumed = app._load_grid_checkpoint(checkpoint_path)
                self.assertEqual(resumed["cell_count"], 10000)
                self.assertEqual(resumed["queue"].counts(), {"pending": 10000})
                self.assertTrue(resumed["maximum_coverage"])
                app._release_job(resumed)

    def test_resume_forces_unlimited_maximum_coverage(self):
        layout, bounds = grid_for_size(1, 1)
        with tempfile.TemporaryDirectory() as project_dir:
            with (
                patch.object(app, "ROOT", Path(project_dir).resolve()),
                patch.object(app, "SCANNER", FakeScanner()),
                patch.object(app, "_running_gosom_pid", return_value=None),
                patch.object(AutoPerformanceManager, "allow_next_cell", return_value=True),
                patch("app.subprocess.Popen", return_value=FakeProcess()),
            ):
                scan = app.start_grid_scan(
                    layout,
                    ["Cafe"],
                    200,
                    1,
                    20,
                    {
                        "min_rating": 0.0,
                        "min_reviews": 0,
                        "require_phone": False,
                        "require_website": False,
                    },
                    bounds,
                    maximum_coverage=False,
                )
                active = scan["queue"].get(scan["active_cell_id"])
                active["status"] = "stopped"
                scan["queue"].save(active)
                scan.update(
                    status="stopped",
                    active_cell_id="",
                    process=None,
                    process_identity=None,
                )
                app._save_checkpoint(scan)
                app._release_source(scan)
                app._release_job(scan)

                resumed = app._load_grid_checkpoint(
                    Path(scan["run_dir"]) / "checkpoint.json"
                )
                app._release_job(resumed)

        self.assertTrue(resumed["maximum_coverage"])
        self.assertIsNone(resumed["target"])

    def test_completed_orphan_cell_is_recovered_without_rescanning(self):
        with tempfile.TemporaryDirectory() as run_dir:
            queue = GridQueue(run_dir)
            queue.initialize([{
                "id": "R001C004",
                "bounds": (10.0, 106.0, 10.01, 106.01),
                "status": "running",
            }])
            cell = queue.get("R001C004")
            cell["attempt"] = 1
            queue.save(cell)
            output_path = Path(run_dir) / "R001C004.csv"
            with output_path.open("w", encoding="utf-8", newline="") as output:
                csv.writer(output).writerow(app.SOURCE_FIELDS.values())
            log_path = Path(run_dir) / "R001C004.log"
            log_path.write_text(
                json.dumps({"numOfJobsFailed": 0}) + "\n"
                + json.dumps({"message": "scrapemate exited"}) + "\n",
                encoding="utf-8",
            )

            self.assertTrue(
                app._recover_finished_checkpoint_cell(
                    queue, run_dir, "R001C004"
                )
            )
            recovered = queue.get("R001C004")
            self.assertEqual(recovered["status"], "done")
            self.assertEqual(recovered["coverage_status"], "unverified")
            self.assertIn("exit code unavailable", recovered["error"])


if __name__ == "__main__":
    unittest.main()
