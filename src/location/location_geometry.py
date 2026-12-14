"""Shared map, planning and merchant geometry (GeoJSON in WGS84)."""

import json
from functools import lru_cache

from pyproj import Transformer
from shapely import make_valid, prepare, transform
from shapely.geometry import Point, box, mapping, shape
from shapely.ops import unary_union

from grid_scan import make_grid


def polygon(value):
    geom = make_valid(shape(value))
    if geom.geom_type == "GeometryCollection":
        geom = unary_union([part for part in geom.geoms if part.geom_type in {"Polygon", "MultiPolygon"}])
    if geom.is_empty or geom.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError("Nguồn không có ranh giới đa giác.")
    west, south, east, north = geom.bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("Ranh giới nằm ngoài hệ tọa độ WGS84.")
    return geom


def bounds(geom):
    west, south, east, north = geom.bounds
    return south, west, north, east


def projectors(geom):
    point = geom.representative_point()
    zone = min(60, int((point.x + 180) // 6) + 1)
    epsg = (32600 if point.y >= 0 else 32700) + zone
    return _projectors_for(epsg)


@lru_cache(maxsize=16)
def _projectors_for(epsg):
    return (
        Transformer.from_crs(4326, epsg, always_xy=True).transform,
        Transformer.from_crs(epsg, 4326, always_xy=True).transform,
    )


def square_km(geom):
    return transform(geom, projectors(geom)[0], interleaved=False).area / 1_000_000


def corridor(road, meters, parent=None):
    if meters not in (50, 100, 200, 500):
        raise ValueError("Khoảng đệm đường không hợp lệ.")
    if road.is_empty or road.geom_type not in {"LineString", "MultiLineString"}:
        raise ValueError("Nguồn không có hình học tuyến đường.")
    forward, inverse = projectors(road)
    projected = transform(road, forward, interleaved=False)
    buffered = transform(projected.buffer(meters), inverse, interleaved=False)
    return polygon(mapping(buffered.intersection(parent) if parent is not None else buffered))


def covers(geom, latitude, longitude):
    return geom.covers(Point(longitude, latitude))


@lru_cache(maxsize=2)
def polygon_grid(encoded, cell_size_m):
    target = polygon(json.loads(encoded))
    prepare(target)
    cells = []
    for cell in make_grid(bounds(target), cell_size_m):
        south, west, north, east = cell["bounds"]
        rectangle = box(west, south, east, north)
        if not target.intersects(rectangle):
            continue
        clipped = target.intersection(rectangle)
        if clipped.area > 0:
            clipped = polygon(mapping(clipped))
            cells.append({**cell, "bounds": bounds(clipped), "geometry": mapping(clipped)})
    return tuple(cells)
