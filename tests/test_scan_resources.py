import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from shapely.geometry import Polygon

import app
from grid_scan import AutoPerformanceManager, make_grid
from merchant_research import ResearchQueue
from scan_resources import GIB, SourceLease, eligible_indices, local_worker_count, reserve_bytes, workload_pressure


class ScanResourceTests(unittest.TestCase):
    def test_launch_checks_real_reserve_and_rejects_stale_streamlit_binding(self):
        class LegacyManager:
            @classmethod
            def allow_next_cell(cls, total, available, state, now, *, cpu_percent=0):
                return True

        with self.assertRaisesRegex(TypeError, "unexpected keyword argument 'reserve'"):
            LegacyManager.allow_next_cell(64 * GIB, 10 * GIB, {}, 0, reserve=12 * GIB)
        area = (10.77, 106.69, 10.772, 106.692)
        resources = dict(total_ram=64 * GIB, available_ram=12 * GIB, cpu=10,
                         disk_total=500 * GIB, disk_free=300 * GIB)
        with (tempfile.TemporaryDirectory() as temp, patch.object(app, "ROOT", Path(temp)),
              patch.object(app, "snapshot", return_value=resources),
              patch.object(app, "_running_gosom_pid", return_value=None),
              patch.object(app.subprocess, "Popen") as launch):
            with patch.object(app, "_launch_next_cell"):
                scan = app.start_grid_scan([], ["Cafe"], 200, 1, None, {}, area, planner="adaptive")
            try:
                with patch.object(app, "AutoPerformanceManager", LegacyManager):
                    with self.assertRaisesRegex(RuntimeError, "Resource manager cũ"):
                        app._launch_next_cell(scan)
                self.assertFalse(app._launch_next_cell(scan))
                self.assertGreater(scan["resource_manager"]["pause_threshold_bytes"], 12 * GIB)
                launch.assert_not_called()
                self.assertEqual(scan["queue"].counts(), {"pending": 1})
            finally:
                app._release_job(scan)

    def test_local_parallel_filter_matches_serial_and_reserve_is_enforced(self):
        shape = Polygon([(106, 10), (107, 10), (106, 11)])
        rows = [{"latitude": 10.2, "longitude": 106.3}, {"latitude": 10.9, "longitude": 106.9},
                {"latitude": "nan", "longitude": 106}] * 3000
        serial = eligible_indices(rows, (10, 106, 11, 107), shape, 1, offset=10)
        self.assertEqual(serial, eligible_indices(rows, (10, 106, 11, 107), shape, 4, offset=10))
        self.assertEqual(len(serial), 3000)
        self.assertEqual(serial[:3], [10, 13, 16])
        resources = dict(total_ram=64 * GIB, available_ram=11 * GIB, cpu=10,
                         disk_total=500 * GIB, disk_free=300 * GIB)
        self.assertEqual(reserve_bytes(resources["total_ram"]), 12 * GIB)
        self.assertTrue(workload_pressure("Automatic", resources))
        self.assertEqual(local_worker_count("Automatic", resources, 12000, 4), 1)
        self.assertFalse(AutoPerformanceManager.allow_next_cell(
            resources["total_ram"], resources["available_ram"], {}, 0, reserve=12 * GIB))
        resources.update(available_ram=40 * GIB, disk_free=GIB)
        self.assertTrue(workload_pressure("Performance", resources))

    def test_shared_source_lock_releases_without_second_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "source.lock"
            first = SourceLease(path)
            try:
                with self.assertRaises(OSError):
                    SourceLease(path)
            finally:
                first.close()
            SourceLease(path).close()

    def test_graceful_pause_preserves_pending_and_checkpoint_ownership(self):
        bounds = (10.770, 106.690, 10.772, 106.692)
        with (tempfile.TemporaryDirectory() as temp, patch.object(app, "ROOT", Path(temp)),
              patch.object(app, "_running_gosom_pid", return_value=None)):
            with patch.object(app, "_launch_next_cell"):
                scan = app.start_grid_scan(make_grid(bounds, 200), ["Cafe"], 200, 1, None, {}, bounds)
            path = Path(scan["run_dir"]) / "checkpoint.json"
            with self.assertRaisesRegex(RuntimeError, "phiên khác"):
                app._load_grid_checkpoint(path)
            app._request_grid_control(scan, "pause")
            self.assertFalse(app._launch_next_cell(scan))
            self.assertEqual(scan["status"], "paused")
            resumed = app._load_grid_checkpoint(path)
            try:
                self.assertEqual(resumed["queue"].counts(), {"pending": scan["cell_count"]})
                self.assertEqual(resumed["status"], "running")
            finally:
                app._release_job(resumed)

    def test_failed_master_commit_cannot_complete_cell(self):
        bounds = (10.770, 106.690, 10.772, 106.692)
        with (tempfile.TemporaryDirectory() as temp, patch.object(app, "ROOT", Path(temp)),
              patch.object(app, "_launch_next_cell"), patch.object(app, "_persist_master_batch")):
            scan = app.start_grid_scan(make_grid(bounds, 200), ["Cafe"], 200, 1, None, {}, bounds)
            cell = scan["queue"].next_pending()
            cell["attempt"] = 1
            scan.update(master_pending={f"{cell['id']}:1"}, master_error="simulated disk failure")
            self.assertFalse(app._storage_ready(scan, cell))
            self.assertEqual(scan["status"], "interrupted")
            self.assertEqual(scan["queue"].get(cell["id"])["status"], "stopped")

    def test_research_pause_leaves_remaining_merchants_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = ResearchQueue(Path(temp) / "research.sqlite3")
            queue.enqueue([{"title": f"Fixture {i}", "place_id": str(i)} for i in range(5)], 5, "Quick Search")
            progress = {}
            researched = []

            def research_one(key, *_):
                researched.append(key)
                if len(researched) == 3:
                    progress["pause_requested"] = True
                return 0, 0, 1

            with patch.object(queue, "research_one", side_effect=research_one):
                queue.run(threading.Event(), progress, resource_check=lambda: True)
            self.assertEqual(len(researched), 3)
            self.assertEqual(queue.dashboard()[0], {"done": 3, "pending": 2})
