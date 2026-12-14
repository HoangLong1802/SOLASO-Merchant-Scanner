"""Coarse-first geographic planning and evidence-driven subdivision."""

import math
import json
from functools import lru_cache

from shapely.geometry import box, mapping

from grid_scan import METERS_PER_LATITUDE_DEGREE, make_grid
from location_geometry import bounds, polygon

ROOT_METERS = 1200
MAX_LEVEL = 6
FAST = "Fast Scan"
SMART = "Smart Scan"
MAXIMUM = "Maximum Coverage"
SCAN_MODES = (FAST, SMART, MAXIMUM)
# Seed meters, seeds per axis, minimum split span, minimum density span, unique
# merchants and merchants/km² required for density-driven refinement.
PROFILES = {
    FAST: (1800, 12, 120, 900, 20, 100),
    SMART: (ROOT_METERS, 16, 120, 550, 12, 60),
    MAXIMUM: (ROOT_METERS, 18, 120, 280, 8, 35),
}


def span_meters(region):
    south, west, north, east = region
    scale = max(math.cos(math.radians((south + north) / 2)), 0.01)
    return max(north - south, (east - west) * scale) * METERS_PER_LATITUDE_DEGREE


def _clipped(cell, target, mode):
    south, west, north, east = cell["bounds"]
    shape = box(west, south, east, north)
    if target is not None:
        shape = shape.intersection(target)
        if not shape.area:
            return None
        shape = polygon(mapping(shape))
    area_bounds = bounds(shape)
    depth = 2 if span_meters(area_bounds) >= 600 else 1
    if mode == MAXIMUM:
        depth += 1
    return {**cell, "bounds": area_bounds, "geometry": mapping(shape), "search_depth": depth}


def plan(region, geometry=None, mode=SMART):
    return _plan(tuple(region), json.dumps(geometry) if geometry else None, mode)


@lru_cache(maxsize=4)
def _plan(region, encoded_geometry, mode):
    # Adapt very large bounding boxes before materializing seed regions.
    minimum, axis, *_ = PROFILES[mode]
    root_size = max(minimum, math.ceil(span_meters(region) / axis / 100) * 100)
    target = polygon(json.loads(encoded_geometry)) if encoded_geometry else None
    seeds = tuple(clipped for cell in make_grid(region, root_size)
                  if (clipped := _clipped({**cell, "level": 0}, target, mode)))
    return root_size, seeds


def can_subdivide(cell, mode=SMART):
    return cell.get("level", 0) < MAX_LEVEL and span_meters(cell["bounds"]) >= PROFILES[mode][2]


def subdivision_reason(cell, *, mode=SMART, max_places=0, reference_count=0, unmatched_count=0,
                       unique_count=0, area_km2=0):
    if max_places >= 20 * cell["search_depth"]:
        return "result_saturation_signal"
    minimum_references, minimum_missing = (2, 1) if mode == MAXIMUM else (3, 2)
    if reference_count >= minimum_references and unmatched_count >= minimum_missing and unmatched_count * 2 >= reference_count:
        return "osm_reference_gap"
    _, _, _, minimum_span, minimum_unique, minimum_density = PROFILES[mode]
    if (area_km2 > 0 and unique_count >= minimum_unique and unique_count >= area_km2 * minimum_density
            and span_meters(cell["bounds"]) >= minimum_span):
        return "observed_merchant_density"
    return ""


def subdivide(cell, mode=SMART):
    south, west, north, east = cell["bounds"]
    mid_lat, mid_lon = (north + south) / 2, (west + east) / 2
    target = polygon(cell["geometry"])
    quadrants = ((south, west, mid_lat, mid_lon), (south, mid_lon, mid_lat, east),
                 (mid_lat, west, north, mid_lon), (mid_lat, mid_lon, north, east))
    return tuple(child for index, quadrant in enumerate(quadrants, 1) if (child := _clipped({
        "id": f"{cell['id']}Q{index}", "bounds": quadrant, "status": "pending",
        "level": cell.get("level", 0) + 1, "parent_id": cell["id"],
    }, target, mode)))
