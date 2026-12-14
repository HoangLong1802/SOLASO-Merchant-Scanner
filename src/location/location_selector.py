"""Streamlit controls for selecting the same geometry used by the scanner."""

import json
from functools import lru_cache

import streamlit as st
from shapely.geometry import mapping, shape

from location_geometry import bounds, corridor, polygon
from location_search import CACHE, DISTRICTS, bootstrap, catalog, lookup_boundary, matches, road_candidates, road_labels


def set_target(geometry=None, name="", source="", distance=None, details=None):
    state = st.session_state
    state.selected_region = bounds(geometry) if geometry is not None else None
    state.selected_geometry = mapping(geometry) if geometry is not None else None
    state.selected_location = {"name": name, "source": source, "distance": distance, **(details or {})}
    state.location_map_version = state.get("location_map_version", 0) + 1
    state.pop("grid_scan", None)
    state.pop("local_osm_result", None)


@lru_cache(maxsize=2)
def _catalog(_version):
    return catalog()


@lru_cache(maxsize=32)
def _wards(scope_id, parent_id, version):
    rows = _catalog(version)
    areas = {row["id"]: row for row in rows if row["kind"] != "ward"}
    parent = polygon(json.loads(areas[parent_id]["geometry"]))
    result = []
    for row in rows:
        if row["kind"] != "ward":
            continue
        if row["status"] == "historical" and parent_id.startswith("district:") and row["parent"] != parent_id:
            continue
        if scope_id == parent_id == "city:expanded":
            result.append(row)
            continue
        ward = polygon(json.loads(row["geometry"]))
        if parent.intersects(ward) and parent.intersection(ward).area >= 0.01 * ward.area:
            result.append(row)
    return result


def render_location_selector(disabled):
    state = st.session_state
    st.subheader("Vị trí quét")
    if st.button("Đặt lại vị trí", disabled=disabled, key="reset_location"):
        state.location_form_version = state.get("location_form_version", 0) + 1
        state.pop("location_inputs", None)
        state.pop("location_candidates", None)
        set_target()
        st.rerun()
    if not CACHE.is_file() or not _catalog(CACHE.stat().st_mtime_ns):
        st.warning("Chưa có bộ ranh giới địa phương. Có thể tải dữ liệu hoặc vẽ vùng trên bản đồ.")
        if st.button("Tải ranh giới Hồ Chí Minh", disabled=disabled):
            try:
                with st.spinner("Đang tải ranh giới…"):
                    bootstrap()
                st.rerun()
            except (OSError, ValueError, KeyError) as exc:
                st.error(f"Không tải được ranh giới: {exc}")
        return

    version = CACHE.stat().st_mtime_ns
    rows = _catalog(version)
    by_id = {row["id"]: row for row in rows}
    form = state.get("location_form_version", 0)
    scopes = [key for key in ("city:historic", "city:historic_full", "city:expanded") if key in by_id]
    scope = st.selectbox("Thành phố và phạm vi", scopes,
                         format_func=lambda key: by_id[key]["name"], key=f"geo_scope_{form}", disabled=disabled)
    districts = [row for row in rows if row["kind"] == "district" and (
        scope != "city:historic" or row["name"] in DISTRICTS or row["name"].startswith("Thành phố Thủ Đức"))]
    cols = st.columns(2)
    district = cols[0].selectbox("Quận / huyện lịch sử", [None, *[row["id"] for row in districts]],
                                 format_func=lambda key: f"{by_id[key]['name']} · lịch sử" if key else "Toàn phạm vi",
                                 key=f"geo_district_{form}_{scope}", disabled=disabled)
    parent = district or scope
    wards = _wards(scope, parent, version)
    ward = cols[1].selectbox("Phường / xã", [None, *[row["id"] for row in wards]],
                              format_func=lambda key: (
                                  f"{by_id[key]['name']} · {'lịch sử' if by_id[key]['status'] == 'historical' else 'hiện hành'}"
                                  if key else "Chọn phường / xã"),
                              key=f"geo_ward_{form}_{parent}", disabled=disabled)
    custom = st.text_input("Tên phường hoặc địa danh tùy chỉnh (có hoặc không dấu)",
                           key=f"geo_custom_{form}_{parent}_{ward}", disabled=disabled)
    street = st.selectbox("Tên đường", road_labels(), index=None, accept_new_options=True,
                          key=f"geo_street_{form}_{parent}_{ward}", disabled=disabled)
    distance = st.selectbox("Khoảng đệm mỗi bên đường (m)", [50, 100, 200, 500], index=1,
                            key=f"geo_distance_{form}", disabled=disabled) if street else None
    signature = (scope, district, ward, custom, street, distance)
    details = {
        "city": by_id[scope]["name"],
        "district": by_id[district]["name"] if district else None,
        "ward": by_id[ward]["name"] if ward else None,
        "street": street,
    }
    previous = state.get("location_inputs")
    state.location_inputs = signature
    if not disabled and previous != signature:
        state.pop("location_candidates", None)
        if not custom and not street and (district or ward or previous is not None and previous[0] != scope):
            row = by_id[ward or parent]
            set_target(polygon(json.loads(row["geometry"])), row["name"], row["source"], details=details)
        elif previous is not None:
            set_target()

    if st.button("Xác định vùng", key="resolve_location", disabled=disabled):
        state.pop("location_candidates", None)
        set_target()
        try:
            area = by_id[ward or parent]
            areas = matches(custom, [*wards, *districts, by_id[scope]]) if custom else [area]
            if custom and district:
                areas = [item for item in areas if item["kind"] == "ward" or item["id"] == district]
            if custom and not areas:
                areas = lookup_boundary(custom, area)
            if not areas:
                st.warning("Không tìm thấy ranh giới địa danh trong phạm vi đã chọn. Hãy đổi phạm vi hoặc vẽ vùng.")
            elif street and len(areas) != 1:
                st.warning("Chọn phường cụ thể trước khi tìm đường.")
            elif street:
                roads = road_candidates(street, areas[0])
                if not roads:
                    st.warning("Không tìm thấy tuyến đường có hình học trong phạm vi đã chọn.")
                state.location_candidates = (roads, areas[0], distance)
            else:
                state.location_candidates = (areas, None, None)
        except (OSError, ValueError, KeyError) as exc:
            st.warning(f"Không xác định được vùng chính xác: {exc}. Bạn có thể vẽ vùng trên bản đồ.")

    if selection := state.get("location_candidates"):
        candidates, area, meters = selection
        if candidates:
            def label(row):
                south, west, north, east = json.loads(row["bbox"])
                status = {"historical": "lịch sử", "current": "hiện hành", "mapped": "theo OSM"}[row["status"]]
                context = f" · {area['name']}" if area else ""
                return f"{row['name']}{context} · {status} · {(south+north)/2:.5f}, {(west+east)/2:.5f}"

            candidate = candidates[0] if len(candidates) == 1 else st.selectbox(
                "Chọn kết quả phù hợp", candidates, index=None, format_func=label, disabled=disabled,
                key=f"geo_candidate_{state.get('location_map_version', 0)}",
            )
            if candidate and not disabled:
                try:
                    if area:
                        geometry = corridor(shape(json.loads(candidate["geometry"])), meters,
                                            polygon(json.loads(area["geometry"])))
                    else:
                        geometry = polygon(json.loads(candidate["geometry"]))
                    resolved = area or candidate
                    selected_details = dict(details)
                    if resolved["kind"] in {"district", "ward"}:
                        selected_details[resolved["kind"]] = resolved["name"]
                    if area:
                        selected_details["street"] = candidate["name"]
                    set_target(geometry, label(candidate), candidate["source"], meters, selected_details)
                except ValueError as exc:
                    st.warning(f"Không tạo được vùng quét: {exc}")
                state.pop("location_candidates", None)
