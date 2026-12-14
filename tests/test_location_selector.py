import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from shapely import transform
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape

import app
from location_geometry import bounds, corridor, covers, polygon, polygon_grid, projectors
from location_search import RURAL, catalog, connect, matches, road_candidates, save


class LocationGeometryTests(unittest.TestCase):
    def test_full_historical_scope_includes_cached_rural_districts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.sqlite3"
            with closing(connect(path)) as db, db:
                save(db, "city:historic", "Inner", "city", "historical", "", box(106, 10, 106.1, 10.1), "fixture")
                for i, district in enumerate(RURAL):
                    west = 106.2 + i * .1
                    save(db, f"district:{i}", district, "district", "historical", "city:historic",
                         box(west, 10, west + .04, 10.04), "fixture")
            rows = {row["id"]: row for row in catalog(path)}
            inner = polygon(json.loads(rows["city:historic"]["geometry"]))
            full = polygon(json.loads(rows["city:historic_full"]["geometry"]))
            self.assertTrue(full.covers(inner))
            self.assertFalse(inner.covers(Point(106.22, 10.02)))
            self.assertTrue(full.covers(Point(106.22, 10.02)))
    def setUp(self):
        self.target = Polygon([(106.67, 10.79), (106.675, 10.79), (106.67, 10.795)])
        self.geometry = mapping(self.target)

    def test_plan_and_merchant_filter_use_the_polygon(self):
        cells = polygon_grid(json.dumps(self.geometry), 100)
        self.assertTrue(cells)
        for cell in cells:
            clipped = shape(cell["geometry"])
            self.assertLess(clipped.difference(self.target).area, 1e-16)
        inside = {"title": "Inside", "place_id": "one", "latitude": 10.791, "longitude": 106.671}
        outside = {"title": "Outside", "place_id": "two", "latitude": 10.794, "longitude": 106.674}
        leads, metrics = app.filter_records([inside, outside, dict(inside)], [], [], [],
                                            region_bounds=bounds(self.target), region_shape=self.target)
        self.assertEqual([record["place_id"] for record in leads], ["one"])
        self.assertEqual(metrics["spatial_excluded"], 1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "ROOT", Path(tmp)):
            scan = {
                "records": [inside, outside, dict(inside)], "region_bounds": bounds(self.target),
                "region_shape": self.target, "indexed_count": 0, "status": "complete", "failed_cells": 0,
                "raw_fieldnames": list(inside),
            }
            app._persist_grid_results(scan)
            self.assertEqual(scan["valid_count"], 1)
            self.assertIn("Inside", Path(scan["raw_path"]).read_text(encoding="utf-8-sig"))
            self.assertNotIn("Outside", Path(scan["raw_path"]).read_text(encoding="utf-8-sig"))

    def test_projected_corridor_and_manual_polygon(self):
        drawn = {"type": "Feature", "geometry": self.geometry}
        self.assertTrue(polygon(drawn["geometry"]).equals(self.target))
        line = LineString([(106.669, 10.791), (106.673, 10.791)])
        buffered = corridor(line, 100)
        forward, _ = projectors(line)
        projected_line = transform(line, forward, interleaved=False)
        projected_buffer = transform(buffered, forward, interleaved=False)
        for point in projected_buffer.exterior.coords:
            self.assertAlmostEqual(Point(point).distance(projected_line), 100, delta=0.01)
        clipped = corridor(line, 100, self.target)
        self.assertLess(clipped.difference(self.target).area, 1e-16)
        self.assertTrue(covers(clipped, 10.791, 106.671))
        self.assertFalse(covers(clipped, 10.791, 106.6695))

    def test_ambiguous_road_context_and_offline_cache(self):
        rows = [{"normalized": "phuong duc nhuan"}, {"normalized": "phuong duc nhuan"}]
        self.assertEqual(len(matches("Duc Nhuan", rows)), 2)
        self.assertEqual(matches("invalid location", rows), [])
        two_roads = {"elements": [
            {"id": 1, "tags": {"name": "Nguyễn Kiệm"}, "geometry": [
                {"lat": 10.7901, "lon": 106.6701}, {"lat": 10.791, "lon": 106.671}]},
            {"id": 2, "tags": {"name": "Nguyễn Kiệm"}, "geometry": [
                {"lat": 10.7903, "lon": 106.673}, {"lat": 10.7904, "lon": 106.674}]},
            {"id": 3, "tags": {"name": "Nguyễn Kiệm"}, "geometry": [
                {"lat": 10.791, "lon": 106.671}, {"lat": 10.792, "lon": 106.671}]},
        ]}
        parent = {"id": "district:test-one", "geometry": json.dumps(self.geometry)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "geo.sqlite3"
            first = road_candidates("Nguyen Kiem", parent, path=path, fetch=lambda *_: two_roads)
            self.assertEqual(len(first), 2)
            cached = road_candidates("Nguyễn Kiệm", parent, path=path, fetch=lambda *_: self.fail("network call"))
            self.assertEqual(first, cached)
            other = {**parent, "id": "district:test-two"}
            self.assertEqual(road_candidates("Nguyễn Kiệm", other, path=path, fetch=lambda *_: {"elements": []}), [])
