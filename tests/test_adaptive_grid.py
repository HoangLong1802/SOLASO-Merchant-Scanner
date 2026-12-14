import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shapely.geometry import Polygon, mapping, shape
from shapely.ops import unary_union

import app
from adaptive_grid import FAST, MAXIMUM, SCAN_MODES, SMART, can_subdivide, plan, subdivide, subdivision_reason
from grid_scan import GridQueue, make_grid
from location_geometry import bounds
from local_osm import import_snapshot


class AdaptiveGridTests(unittest.TestCase):
    def test_modes_keep_entire_target_and_refine_on_density(self):
        area = Polygon([(106.45, 10.6), (106.8, 10.6), (106.6, 10.95)],
                       holes=[[(106.53, 10.68), (106.56, 10.68), (106.55, 10.72)]])
        plans = {mode: plan(bounds(area), mapping(area), mode)[1] for mode in SCAN_MODES}
        self.assertLess(len(plans[FAST]), len(plans[SMART]))
        self.assertLessEqual(len(plans[MAXIMUM]), 324)
        for cells in plans.values():
            union = unary_union([shape(cell["geometry"]) for cell in cells])
            self.assertLess(area.symmetric_difference(union).area, 1e-12)
        cell = {"bounds": (10.77, 106.69, 10.775, 106.697), "search_depth": 2}
        self.assertEqual(subdivision_reason(cell, mode=FAST, unique_count=24, area_km2=.3), "")
        self.assertEqual(subdivision_reason(cell, mode=SMART, unique_count=24, area_km2=.3),
                         "observed_merchant_density")
        self.assertEqual(subdivision_reason(cell, mode=MAXIMUM, unique_count=10, area_km2=.2),
                         "observed_merchant_density")
        self.assertEqual(subdivision_reason(cell, mode=FAST, max_places=40), "result_saturation_signal")
        fine = {"bounds": (10.77, 106.69, 10.7715, 106.6915), "search_depth": 1, "level": 3}
        for mode in SCAN_MODES:
            self.assertTrue(can_subdivide(fine, mode))
            self.assertEqual(subdivision_reason(fine, mode=mode, max_places=20), "result_saturation_signal")
        self.assertFalse(app._osm_reference_relevant({"name": "Other Cafe", "category": "amenity=cafe"},
                                                     ["Highlands Coffee 66 Nguyen Hue"]))
    def test_coarse_seeds_cover_polygon_and_avoid_large_initial_queue(self):
        area = Polygon([(106.45, 10.6), (106.8, 10.6), (106.6, 10.95)],
                       holes=[[(106.53, 10.68), (106.56, 10.68), (106.55, 10.72)]])
        self.assertGreater(len(make_grid(bounds(area), 200)), 12888)
        _, seeds = plan(bounds(area), mapping(area))
        self.assertLessEqual(len(seeds), 256)
        self.assertLess(area.symmetric_difference(unary_union(
            [shape(cell["geometry"]) for cell in seeds])).area, 1e-12)
        self.assertTrue(all(cell["level"] == 0 and cell["search_depth"] in (1, 2) for cell in seeds))

    def test_split_only_with_evidence_and_commit_is_idempotent(self):
        area = Polygon([(106.69, 10.77), (106.70, 10.77), (106.69, 10.78)])
        _, (parent,) = plan(bounds(area), mapping(area))
        self.assertFalse(subdivision_reason(parent))
        self.assertTrue(can_subdivide(parent))
        self.assertEqual(subdivision_reason(parent, max_places=40), "result_saturation_signal")
        children = subdivide(parent)
        self.assertLess(area.symmetric_difference(unary_union(
            [shape(cell["geometry"]) for cell in children])).area, 1e-14)
        with tempfile.TemporaryDirectory() as tmp:
            queue = GridQueue(tmp)
            queue.initialize([parent])
            scan = {"planner": "adaptive", "queue": queue, "cell_count": 1, "queries": ["Cafe"]}
            parent = queue.get(parent["id"])
            parent.update(status="done", max_places=40)
            with patch.object(app, "_record_scan_log"):
                app._settle_grid_cell(scan, parent)
            queue = GridQueue(tmp)
            self.assertEqual(queue.counts(), {"pending": len(children), "subdivided": 1})
            queue.complete_with_children(parent, children)
            self.assertEqual(queue.total(), len(children) + 1)

    def test_osm_gap_can_refine_and_source_failures_stop(self):
        area = Polygon([(106.69, 10.77), (106.702, 10.77), (106.702, 10.782), (106.69, 10.782)])
        _, seeds = plan(bounds(area), mapping(area))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            queue = GridQueue(path)
            queue.initialize(seeds)
            cell = queue.next_pending()
            south, west, north, east = cell["bounds"]
            snapshot = path / "snapshot.json"
            snapshot.write_text(json.dumps({"bbox": bounds(area), "merchants": [
                {"osm_id": f"node/{i}", "name": f"Reference {i}", "category": "cafe",
                 "latitude": (south+north)/2, "longitude": west + (east-west)*i/5}
                for i in (1, 2, 3)
            ]}), encoding="utf-8")
            index = path / "local.sqlite3"
            import_snapshot(snapshot, index)
            cell.update(status="done", attempt=1)
            scan = {"planner": "adaptive", "queue": queue, "cell_count": len(seeds),
                    "queries": ["Cafe"], "record_batches": {}}
            with patch.object(app, "LOCAL_OSM_INDEX", index), patch.object(app, "_record_scan_log"):
                app._settle_grid_cell(scan, cell)
            self.assertEqual(queue.get(cell["id"])["subdivision_reason"], "osm_reference_gap")
        statuses = [{"status": "failed", "exit_code": 1}, {"status": "timeout"},
                    {"status": "failed", "error": "CSV invalid"}]
        self.assertEqual([app._track_discovery_outcome(scan, cell) for cell in statuses], [False, False, True])

    def test_checkpoint_reopens_scheduled_children(self):
        area = Polygon([(106.69, 10.77), (106.70, 10.77), (106.69, 10.78)])
        with (tempfile.TemporaryDirectory() as tmp, patch.object(app, "ROOT", Path(tmp)),
              patch.object(app, "_launch_next_cell"), patch.object(app, "_running_gosom_pid", return_value=None)):
            scan = app.start_grid_scan([], ["Cafe"], 200, 1, None, {}, bounds(area),
                                       region_geometry=mapping(area), planner="adaptive", scan_mode=MAXIMUM)
            parent = scan["queue"].next_pending()
            parent.update(status="done", max_places=60)
            app._settle_grid_cell(scan, parent)
            scan["started"] = "2026-12-09T12:00:00+07:00"
            scan["elapsed_seconds"] = 37.0
            app._save_checkpoint(scan)
            app._release_job(scan)
            resumed = app._load_grid_checkpoint(Path(scan["run_dir"]) / "checkpoint.json")
            self.assertEqual(resumed["planner"], "adaptive")
            self.assertEqual(resumed["scan_mode"], MAXIMUM)
            self.assertGreaterEqual(app._run_elapsed(resumed), 37.0)
            self.assertLess(app._run_elapsed(resumed), 40.0)
            self.assertEqual(resumed["queue"].get(parent["id"])["status"], "subdivided")
            self.assertEqual(resumed["queue"].next_pending()["parent_id"], parent["id"])
            self.assertEqual(resumed["cell_count"], scan["cell_count"])
            app._release_job(resumed)
