"""Leaflet camera state, independent of scanner target geometry."""

import html
import json
import math
import sqlite3
from contextlib import closing
from functools import lru_cache

import folium
import streamlit as st
from folium.plugins import MarkerCluster
from streamlit_folium import st_folium

from location_search import CACHE

HCMC_CENTER = (10.7769, 106.7009)
HCMC_ZOOM = 11


def map_point(record):
    try:
        lat, lon = float(record["latitude"]), float(record["longitude"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if -85.05113 <= lat <= 85.05113 and -180 <= lon <= 180 and (lat, lon) != (0, 0):
        return lat, lon
    return None


@lru_cache(maxsize=2)
def _cached_hcmc_bounds(path, _modified):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT bbox FROM locations WHERE id='city:historic'").fetchone()
        south, west, north, east = json.loads(row[0]) if row else ()
        if 0 < south < north < 85 and 0 < west < east < 180:
            return south, west, north, east
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass
    return None


def historical_bounds():
    try:
        return _cached_hcmc_bounds(CACHE, CACHE.stat().st_mtime_ns)
    except OSError:
        return None


def _camera(fit=None, *, max_zoom=16):
    if fit:
        south, west, north, east = fit
        center = HCMC_CENTER if max_zoom == HCMC_ZOOM else ((south + north) / 2, (west + east) / 2)
        return center, HCMC_ZOOM, fit, max_zoom
    return HCMC_CENTER, HCMC_ZOOM, None, HCMC_ZOOM


def _position(returned):
    try:
        bounds = returned["bounds"]
        south, west = bounds["_southWest"]["lat"], bounds["_southWest"]["lng"]
        north, east = bounds["_northEast"]["lat"], bounds["_northEast"]["lng"]
        zoom = float(returned["zoom"])
        if not (-90 < south < north < 90 and west < east and 0 <= zoom <= 22):
            return None
        mercator = [math.asinh(math.tan(math.radians(lat))) for lat in (south, north)]
        lat = math.degrees(math.atan(math.sinh(sum(mercator) / 2)))
        lon = ((west + east) / 2 + 180) % 360 - 180
        return (lat, lon), zoom
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def viewport_map(name, *, context=None, area=None, layout=None, result_bounds=None):
    state = st.session_state.setdefault(f"viewport_{name}", {"generation": 0})
    home = historical_bounds()
    reset = st.button("Về TP.HCM", key=f"viewport_reset_{name}")
    first = "camera" not in state
    changed = not first and state["context"] != context
    results_arrived = not first and result_bounds and not state["has_results"]
    if reset or first or changed or results_arrived:
        fit = home if reset else (area if changed and area else result_bounds or area or home)
        state["camera"] = _camera(fit, max_zoom=HCMC_ZOOM if fit == home else 16)
        state["generation"] += 1
        state.pop("position", None)
    elif state["layout"] != layout:
        if position := state.get("position"):
            state["camera"] = (*position, None, HCMC_ZOOM)
        state["generation"] += 1
    state.update(context=context, layout=layout, has_results=bool(result_bounds))
    center, zoom, fit, max_zoom = state["camera"]
    view = folium.Map(location=center, zoom_start=zoom, control_scale=True, tiles="OpenStreetMap")
    if fit:
        south, west, north, east = fit
        view.fit_bounds(((south, west), (north, east)), padding=(24, 24), max_zoom=max_zoom)
    key = f"map_{name}_{state['generation']}"

    def remember():
        if position := _position(st.session_state.get(key, {})):
            state["position"] = position

    return view, key, remember


def render_research_map(records, limit=300):
    points = [(record, point) for record in records if (point := map_point(record))]
    fit = None
    if points:
        lats, lons = zip(*(point for _, point in points))
        fit = min(lats), min(lons), max(lats), max(lons)
    view, key, remember = viewport_map(
        "research", context=st.session_state.get("location_map_version", 0),
        area=st.session_state.get("selected_region"), result_bounds=fit,
    )
    layer = folium.FeatureGroup(name="Deep Research")
    cluster = MarkerCluster().add_to(layer)
    for record, point in points[:limit]:
        folium.Marker(point, tooltip=html.escape(str(record.get("title") or "Merchant"))).add_to(cluster)
    st_folium(view, key=key, on_change=remember, height=420, use_container_width=True,
              feature_group_to_add=layer, returned_objects=("bounds", "zoom"))
