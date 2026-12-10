import csv
import html
import io
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

import folium
import psutil
import streamlit as st
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from folium.plugins import Draw, MarkerCluster
from streamlit_folium import st_folium

from convert import (
    HEADERS, SOURCE_FIELDS, ZALO_STATUS_HEADER, export_phone_and_zalo, read_csv, write_phone_and_zalo,
)
from enrichment_queue import EnrichmentQueue, _normalize_phone
from grid_scan import (
    AutoPerformanceManager,
    GridQueue,
    bounds_from_feature,
    cell_failure_reason,
    cell_search_view,
    make_grid,
    point_in_bounds,
    track_cell_failure,
)
from osm_discovery_test import ATTRIBUTION as OSM_ATTRIBUTION, cell_snapshot
from local_osm import DEFAULT_INDEX as LOCAL_OSM_INDEX, query as query_local_osm
from merchant_research import WORKER_LOCK as RESEARCH_WORKER_LOCK
from merchant_research_ui import render_deep_search
from scan_history import ScanHistory


ROOT = Path(__file__).resolve().parent
SCANNER = ROOT / "google-maps-scraper.exe"
TEMPLATE = ROOT / "template.xlsx"
CSV_SOURCE = ROOT / "results.csv"
OUTPUT = ROOT / "Merchant_Leads_Grid.xlsx"
ENRICHMENT_DB = ROOT / "enrichment.sqlite3"
SCAN_TIMEOUT_SECONDS = 15 * 60
IDLE_TIMEOUT_SECONDS = 5 * 60
MAX_MAP_CELLS = 200
MAX_MAP_MERCHANT_MARKERS = 500
FULL_APP_REFRESH_SECONDS = 30
EXPORT_SOURCE_FIELDS = {
    **SOURCE_FIELDS,
    "Loại SĐT": "phone_type",
    "Link Zalo": "zalo",
    "Email khác": "emails_other",
    "Hotline / SĐT Website": "hotline",
    "Facebook": "facebook",
    "Instagram": "instagram",
    "LinkedIn": "linkedin",
    "TikTok": "tiktok",
    "YouTube": "youtube",
    "X (Twitter)": "x",
}
ENRICHMENT_COVERAGE_FIELDS = (
    ("Điện thoại", ("phone",)),
    ("Loại số điện thoại", ("phone_type",)),
    ("Zalo", ("zalo",)),
    ("Website", ("website",)),
    ("Email", ("emails", "email")),
    ("Hotline", ("hotline",)),
    ("Facebook", ("facebook",)),
    ("Instagram", ("instagram",)),
    ("TikTok", ("tiktok",)),
    ("LinkedIn", ("linkedin",)),
    ("YouTube", ("youtube",)),
    ("X", ("x",)),
    ("Social khác", ("other_social",)),
)
CATEGORY_OPTIONS = (
    "Quán cà phê",
    "Trà sữa",
    "Quán trà",
    "Quán nước",
    "Nước ép và sinh tố",
    "Quán ăn",
    "Nhà hàng",
    "Quán ăn Việt Nam",
    "Quán ăn bình dân",
    "Quán nhỏ",
    "Quán ăn sáng",
    "Cơm",
    "Phở/Bún/Mì",
    "Bánh canh",
    "Bún",
    "Bún bò Huế",
    "Bún riêu",
    "Bún chả",
    "Hủ tiếu",
    "Mì Quảng",
    "Phở",
    "Cơm tấm",
    "Quán cơm",
    "Cơm gà",
    "Cơm niêu",
    "Bánh cuốn",
    "Bánh xèo",
    "Gỏi cuốn",
    "Cháo",
    "Xôi",
    "Chè",
    "Quán ốc",
    "Bánh tráng",
    "Lẩu",
    "Nướng/BBQ",
    "Hải sản",
    "Món chay",
    "Pizza",
    "Sushi",
    "Gà rán",
    "Đồ ăn nhanh",
    "Đồ ăn mang đi",
    "Ẩm thực đường phố",
    "Quán ăn vặt",
    "Tiệm bánh",
    "Bánh mì",
    "Bánh ngọt và tráng miệng",
    "Cửa hàng kem",
    "Food truck",
    "Food court",
    "Catering",
    "Deli",
)
CATEGORY_SYNONYM_GROUPS = (
    ("Quán cà phê", "Cafe", "Café", "Coffee shop", "Coffeehouse", "Quán cafe"),
    ("Trà sữa", "Bubble tea", "Milk tea", "Boba", "Boba tea"),
    ("Quán trà", "Tea house", "Tea room"),
    ("Quán nước", "Drink shop", "Beverage shop"),
    ("Nước ép và sinh tố", "Juice shop", "Smoothie shop", "Juice bar"),
    ("Nhà hàng", "Restaurant", "Dining restaurant"),
    ("Quán ăn", "Eatery", "Food establishment"),
    ("Quán ăn Việt Nam", "Vietnamese restaurant"),
    ("Quán ăn bình dân", "Casual dining", "Cơm bình dân", "Local eatery"),
    ("Quán nhỏ", "Small local restaurant", "Neighborhood eatery"),
    ("Quán ăn sáng", "Breakfast restaurant", "Breakfast spot"),
    ("Phở/Bún/Mì", "Noodle shop", "Noodle restaurant"),
    ("Bánh canh", "Banh canh", "Bánh canh cua"),
    ("Bún", "Bun shop", "Bun restaurant"),
    ("Bún bò Huế", "Bun bo Hue", "Hue beef noodle soup"),
    ("Bún riêu", "Bun rieu", "Crab noodle soup"),
    ("Bún chả", "Bun cha", "Hanoi grilled pork noodles"),
    ("Hủ tiếu", "Hu tieu", "Hu tieu noodle shop"),
    ("Mì Quảng", "Mi Quang", "Quang noodle"),
    ("Phở", "Pho", "Pho restaurant"),
    ("Cơm tấm", "Com tam", "Broken rice", "Broken rice restaurant"),
    ("Quán cơm", "Rice shop", "Rice restaurant"),
    ("Cơm gà", "Com ga", "Chicken rice"),
    ("Cơm niêu", "Com nieu", "Claypot rice"),
    ("Bánh cuốn", "Banh cuon", "Steamed rice roll"),
    ("Bánh xèo", "Banh xeo", "Vietnamese pancake"),
    ("Gỏi cuốn", "Goi cuon", "Vietnamese spring roll"),
    ("Cháo", "Chao", "Rice porridge"),
    ("Xôi", "Xoi", "Sticky rice"),
    ("Chè", "Che", "Vietnamese dessert"),
    ("Quán ốc", "Quan oc", "Snail restaurant"),
    ("Bánh tráng", "Banh trang", "Rice paper snacks"),
    ("Lẩu", "Hot pot", "Hotpot restaurant"),
    ("Nướng/BBQ", "BBQ restaurant", "Barbecue restaurant", "Grill restaurant"),
    ("Hải sản", "Seafood restaurant"),
    ("Món chay", "Vegetarian restaurant", "Vegan restaurant"),
    ("Đồ ăn nhanh", "Fast food", "Fast food restaurant"),
    ("Đồ ăn mang đi", "Takeaway", "Takeout", "Meal takeaway"),
    ("Ẩm thực đường phố", "Street food", "Food stall"),
    ("Quán ăn vặt", "Snack bar", "Snack shop"),
    ("Tiệm bánh", "Bakery", "Bake shop"),
    ("Bánh mì", "Banh mi", "Sandwich shop"),
    ("Bánh ngọt và tráng miệng", "Patisserie", "Pastry shop", "Dessert shop"),
    ("Cửa hàng kem", "Ice cream shop", "Ice cream parlor"),
    ("Food court", "Food court"),
    ("Catering", "Caterer"),
    ("Deli", "Delicatessen"),
)
CLOSED_STATES = {
    "closed",
    "closed permanently",
    "closed temporarily",
    "permanently closed",
    "temporarily closed",
    "da dong cua",
    "da dong cua tam thoi",
    "da dong cua vinh vien",
}
OPEN_STATES = {"open", "open now", "currently open", "dang mo cua"}
BLOCK_PATTERNS = (
    r"\bcaptcha\b",
    r"\bre.?captcha\b",
    r"unusual traffic",
    r"automated queries",
    r"verify (?:that )?you are human",
    r"access denied",
    r"HTTP(?:\s+status)?\s*[:=]?\s*(?:403|429)\b",
    r"\bstatus(?:\s+code)?\s*[:=]?\s*(?:403|429)\b",
    r"\b403\s+forbidden\b",
    r"\b429\s+too many requests\b",
    r"too many requests",
    r"rate.?limit",
)
INACTIVITY_EXIT_PATTERN = r"exiting because of inactivity"
ACCESS_ERROR_PATTERN = re.compile(
    r"HTTP(?:\s+status)?\s*[:=]?\s*(?:403|429)\b|"
    r"\bstatus(?:\s+code)?\s*[:=]?\s*(?:403|429)\b|"
    r"\b403\s+forbidden\b|\b429\s+too many requests\b|"
    r"access denied|too many requests",
    re.IGNORECASE,
)
TIMEOUT_PATTERN = re.compile(
    r"\btimeout\b|\btimed out\b|deadline exceeded", re.IGNORECASE
)


def normalize(value):
    text = str(value or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^\w]+", " ", text.casefold()).strip()


CATEGORY_CANONICAL = {
    normalize(alias): canonical
    for canonical, *aliases in CATEGORY_SYNONYM_GROUPS
    for alias in (canonical, *aliases)
}


def normalize_category(value):
    normalized = normalize(value)
    return normalize(CATEGORY_CANONICAL.get(normalized, value))


def _collection_filters():
    return {
        "min_rating": 0.0,
        "min_reviews": 0,
        "require_phone": False,
        "require_website": False,
        "exclude_closed": False,
    }


def business_state(record):
    status = normalize(record.get("status", ""))
    if status in CLOSED_STATES:
        return "closed"
    if status in OPEN_STATES:
        return "open"
    return "unknown"


def build_queries(keywords, location_parts):
    location = ", ".join(part.strip() for part in location_parts if part.strip())
    queries = []
    seen = set()
    for keyword in keywords:
        normalized_keyword = normalize(keyword)
        keyword = CATEGORY_CANONICAL.get(normalized_keyword, keyword.strip())
        query = ", ".join(part for part in (keyword, location) if part)
        key = normalize(query)
        if key and key not in seen:
            queries.append(query)
            seen.add(key)
    return queries


def _number(record, field, parser):
    try:
        return parser(record.get(field, ""))
    except (TypeError, ValueError):
        return None


def _url_key(record):
    value = record.get("link") or ""
    if not value:
        candidate = record.get("url") or ""
        if "/maps/place/" not in candidate.casefold():
            return ""
        value = candidate
    return value.split("#", 1)[0].split("?", 1)[0].rstrip("/")


def _record_identifiers(record):
    identifiers = set()
    for field in ("place_id", "cid", "data_id"):
        value = str(record.get(field) or "").strip()
        if value:
            identifiers.add((field, value if field == "place_id" else value.casefold()))
    return identifiers


def _record_coordinates(record):
    latitude = _number(record, "latitude", float)
    longitude = _number(record, "longitude", float)
    if latitude is None or longitude is None:
        return None
    return latitude, longitude


def _fallback_dedupe_key(record):
    if _record_identifiers(record) or _url_key(record):
        return None
    title = normalize(record.get("title", ""))
    address = normalize(record.get("address", ""))
    if not title or not address:
        return None
    phone = re.sub(r"\D", "", str(record.get("phone") or ""))
    coordinates = _record_coordinates(record)
    if not phone and coordinates is None:
        return None
    rounded_coordinates = (
        tuple(round(value, 6) for value in coordinates)
        if coordinates is not None
        else (None, None)
    )
    return title, address, phone, *rounded_coordinates


class _MerchantIndex:
    def __init__(self):
        self.seen_ids = set()
        self.seen_urls = {}
        self.seen_fallback_keys = set()
        self.records = []
        self.accepted = set()

    def add(self, record):
        identifiers = _record_identifiers(record)
        url_key = _url_key(record)
        address = normalize(record.get("address", ""))
        coordinates = _record_coordinates(record)
        url_duplicate = bool(url_key) and any(
            not (
                identifiers
                and _record_identifiers(existing)
                and not identifiers & _record_identifiers(existing)
            )
            and not (
                address
                and normalize(existing.get("address", ""))
                and address != normalize(existing.get("address", ""))
            )
            and not (
                coordinates is not None
                and _record_coordinates(existing) is not None
                and any(
                    abs(left - right) > 0.00005
                    for left, right in zip(
                        coordinates, _record_coordinates(existing)
                    )
                )
            )
            for existing in self.seen_urls.get(url_key, [])
        )
        fallback_key = _fallback_dedupe_key(record)
        fallback_duplicate = (
            fallback_key is not None and fallback_key in self.seen_fallback_keys
        )
        duplicate = bool(identifiers & self.seen_ids) or url_duplicate or fallback_duplicate
        if duplicate:
            return False
        self.seen_ids.update(identifiers)
        if url_key:
            self.seen_urls.setdefault(url_key, []).append(record)
        if fallback_key is not None:
            self.seen_fallback_keys.add(fallback_key)
        self.records.append(record)
        self.accepted.add(id(record))
        return True


def filter_records(
    records,
    categories,
    custom_keywords,
    location_parts,
    min_rating=0.0,
    min_reviews=0,
    require_phone=False,
    require_website=False,
    exclude_closed=True,
    target: int | None = 1000,
    region_bounds=None,
):
    category_keys = {
        normalize_category(item) for item in categories if normalize(item)
    }
    custom_keys = [normalize(item) for item in custom_keywords if normalize(item)]
    locations = [normalize(item) for item in location_parts if normalize(item)]
    eligible = []
    spatial_excluded = 0
    closed_excluded = 0
    missing_phone_candidates = 0
    excluded_reasons = {}
    excluded_samples = []

    def exclude(record, reason):
        excluded_reasons[reason] = excluded_reasons.get(reason, 0) + 1
        if len(excluded_samples) < 100:
            excluded_samples.append(
                {
                    "Tên": record.get("title", ""),
                    "Danh mục": record.get("category", ""),
                    "Địa chỉ": record.get("address", ""),
                    "Vĩ độ": record.get("latitude", ""),
                    "Kinh độ": record.get("longitude", ""),
                    "Lý do": reason,
                }
            )

    for record in records:
        if region_bounds is not None:
            coordinates = _record_coordinates(record)
            if coordinates is None:
                spatial_excluded += 1
                exclude(record, "Thiếu tọa độ")
                continue
            if not point_in_bounds(
                coordinates[0], coordinates[1], region_bounds
            ):
                spatial_excluded += 1
                exclude(record, "Ngoài vùng mục tiêu")
                continue
        if exclude_closed and business_state(record) == "closed":
            closed_excluded += 1
            exclude(record, "Đã xác định đóng cửa")
            continue

        category = normalize_category(record.get("category", ""))
        title_and_category = normalize(
            f"{record.get('title', '')} {record.get('category', '')}"
        )
        if category_keys or custom_keys:
            matches_category = category in category_keys or any(
                keyword in title_and_category for keyword in custom_keys
            )
            if not matches_category:
                exclude(record, "Không khớp ngành hàng/từ khóa")
                continue

        address = normalize(record.get("address", ""))
        if any(location not in address for location in locations):
            exclude(record, "Không khớp địa danh")
            continue

        has_phone = bool(str(record.get("phone") or "").strip())
        if not has_phone:
            missing_phone_candidates += 1
            if require_phone:
                exclude(record, "Thiếu số điện thoại từ nguồn")
                continue

        rating = _number(record, "review_rating", float)
        reviews = _number(record, "review_count", int)
        if min_rating > 0 and (rating is None or rating < min_rating):
            exclude(record, "Dưới rating tối thiểu")
            continue
        if min_reviews > 0 and (reviews is None or reviews < min_reviews):
            exclude(record, "Dưới review tối thiểu")
            continue
        if require_website and not str(record.get("website") or "").strip():
            exclude(record, "Thiếu website")
            continue
        eligible.append(record)

    index = _MerchantIndex()
    for record in eligible:
        if not index.add(record):
            exclude(record, "Tr?ng ??a ?i?m")
    unique = index.records

    if target is not None:
        try:
            target = max(0, int(target))
        except (TypeError, ValueError):
            target = 1000
    leads = unique if target is None else unique[:target]
    target_limited = 0 if target is None else len(unique) - len(leads)
    if target_limited:
        for record in unique[len(leads):]:
            exclude(record, "Vượt số lượng mục tiêu")
    metrics = {
        "raw": len(records),
        "spatial_excluded": spatial_excluded,
        "closed_excluded": closed_excluded,
        "missing_phone_candidates": missing_phone_candidates,
        "eligible_before_dedup": len(eligible),
        "duplicates": len(eligible) - len(unique),
        "valid": len(leads),
        "target_limited": target_limited,
        "excluded_reasons": excluded_reasons,
        "excluded_samples": excluded_samples,
        "unknown_kept": sum(business_state(item) == "unknown" for item in leads),
        "phone_rate": _coverage(leads, "phone"),
        "rating_rate": _coverage(leads, "review_rating"),
        "review_rate": _coverage(leads, "review_count"),
    }
    return leads, metrics


def _coverage(records, field):
    if not records:
        return 0.0
    return sum(bool(item.get(field, "").strip()) for item in records) / len(records)


def _verification_evidence(record):
    evidence = [
        value.strip()
        for value in (record.get("status", ""), record.get("descriptions", ""))
        if value and value.strip()
    ]
    return " | ".join(evidence)


def classify_lead(record):
    if any(
        str(record.get(field) or "").strip()
        for field in ("phone", "hotline", "emails", "email")
    ):
        return "Có thể liên hệ ngay"
    if any(
        str(record.get(field) or "").strip()
        for field in (
            "website",
            "zalo",
            "facebook",
            "instagram",
            "linkedin",
            "tiktok",
            "youtube",
            "x",
            "social",
        )
    ):
        return "Cần bổ sung thông tin"
    if str(record.get("address") or "").strip() or _record_coordinates(record):
        return "Cần khảo sát trực tiếp"
    return "Cần xác minh thêm"


def _needs_contact_survey(record):
    return not any(
        str(record.get(field) or "").strip()
        for field in (
            "phone",
            "hotline",
            "website",
            "emails",
            "email",
            "zalo",
            "facebook",
            "instagram",
            "linkedin",
            "tiktok",
            "youtube",
            "x",
            "other_social",
        )
    )


def _select_export_records(records, export_mode):
    if export_mode == "Merchant có điện thoại":
        return [record for record in records if str(record.get("phone") or "").strip()]
    if export_mode == "Merchant có Zalo":
        return [record for record in records if str(record.get("zalo") or "").strip()]
    if export_mode == "Thiếu thông tin cần khảo sát":
        return [record for record in records if _needs_contact_survey(record)]
    return list(records)


def _run_enrichment_worker(database_path, stop_event, worker_state):
    try:
        queue = EnrichmentQueue(database_path)
        queue.run_exclusive(stop_event=stop_event)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        worker_state["error"] = str(exc)
    finally:
        worker_state["finished"] = True


@st.fragment(run_every=2)
def _render_enrichment_panel(records, scan_is_running):
    scan_is_running = scan_is_running or RESEARCH_WORKER_LOCK.locked()
    queue = EnrichmentQueue(ENRICHMENT_DB)
    queue.apply_results(records)
    counts = queue.counts()
    worker = st.session_state.get("enrichment_worker")
    thread = worker.get("thread") if worker else None
    running = bool(thread and thread.is_alive())

    with st.expander("Auto Enrichment", expanded=False):
        st.caption(
            "Chỉ đọc HTTPS công khai từ website đã có trong dữ liệu, tôn trọng "
            "robots.txt, giới hạn tốc độ, không dùng API trả phí hoặc tìm kiếm "
            "bên ngoài. Nếu nguồn từ chối/CAPTCHA, hàng đợi sẽ dừng."
        )
        columns = st.columns(5)
        columns[0].metric("Pending", counts.get("pending", 0))
        columns[1].metric("Running", counts.get("running", 0))
        columns[2].metric("Done", counts.get("done", 0))
        columns[3].metric("Failed", counts.get("failed", 0))
        columns[4].metric(
            "Blocked / skipped",
            counts.get("blocked", 0) + counts.get("skipped", 0),
        )
        if st.button("Đưa Merchant hiện tại vào hàng đợi", key="enqueue_enrichment"):
            added = queue.enqueue(records)
            st.success(f"Đã thêm {added:,} Merchant mới vào hàng đợi.")
            st.rerun()

        if running:
            if st.button("Dừng Enrichment", key="stop_enrichment"):
                worker["stop_event"].set()
                st.info("Đang dừng sau yêu cầu mạng hiện tại (tối đa 12 giây).")
        else:
            if scan_is_running:
                st.info("Để tránh tăng tải nguồn, Enrichment chỉ chạy khi scanner dừng.")
            start_disabled = scan_is_running or not (
                counts.get("pending", 0) or counts.get("running", 0)
            )
            if st.button(
                "Tiếp tục Enrichment",
                key="start_enrichment",
                disabled=start_disabled,
            ):
                stop_event = threading.Event()
                worker_state = {"stop_event": stop_event, "error": ""}
                worker_state["started"] = True
                thread = threading.Thread(
                    target=_run_enrichment_worker,
                    args=(str(ENRICHMENT_DB), stop_event, worker_state),
                    name="merchant-enrichment",
                    daemon=True,
                )
                worker_state["thread"] = thread
                st.session_state["enrichment_worker"] = worker_state
                thread.start()
                st.rerun()
        if (
            worker
            and worker.get("started")
            and not running
            and not worker.get("refresh_requested")
        ):
            worker["refresh_requested"] = True
            st.rerun()
        if worker and worker.get("error"):
            st.error(f"Enrichment worker: {worker['error']}")
        if counts.get("blocked"):
            st.warning(
                "Nguồn đã từ chối hoặc yêu cầu CAPTCHA. Không tự thử lại; "
                "các Merchant còn lại vẫn ở trạng thái pending."
            )


def build_workbook(records, source, scan_date):
    workbook = load_workbook(TEMPLATE)
    if "Leads" not in workbook.sheetnames:
        raise ValueError("Không tìm thấy sheet Leads trong template.xlsx.")
    sheet = workbook["Leads"]
    if tuple(cell.value for cell in sheet[1]) != HEADERS:
        raise ValueError("Tiêu đề hoặc thứ tự cột trong template.xlsx không khớp.")
    template_max_row = sheet.max_row

    for row in sheet.iter_rows(
        min_row=2, max_row=sheet.max_row, min_col=1, max_col=len(HEADERS)
    ):
        for cell in row:
            cell.value = None
            cell.hyperlink = None

    verification = workbook["Verification"] if "Verification" in workbook.sheetnames else workbook.create_sheet("Verification")
    verification.delete_rows(1, verification.max_row)
    verification_headers = (
        "source",
        "scan time",
        "raw status",
        "notes",
        "Place ID",
        "CID",
        "Data ID",
        "grid cell",
        "Lead classification",
        "enrichment checked at",
        "enrichment source URL",
        "enrichment evidence",
        "enrichment notes",
        "other public social links",
        ZALO_STATUS_HEADER,
    )
    verification.append(verification_headers)
    for cell in verification[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")

    for row_number, record in enumerate(records, start=2):
        if row_number > template_max_row:
            for column in range(1, len(HEADERS) + 1):
                sheet.cell(row_number, column)._style = sheet.cell(2, column)._style
        sheet.cell(row=row_number, column=1, value=row_number - 1)
        for column_number, header in enumerate(HEADERS[1:], start=2):
            source_field = EXPORT_SOURCE_FIELDS.get(header)
            value = record.get(source_field) if source_field else None
            cell = sheet.cell(row=row_number, column=column_number)
            cell.value = value or None
            cell.number_format = "@"

        phone, zalo, zalo_status = export_phone_and_zalo(record)
        write_phone_and_zalo(sheet, row_number, phone, zalo)
        state = business_state(record)
        notes = [
            f"business state: {state}",
            "status inferred from source field only",
            f"lead classification: {classify_lead(record)}",
        ]
        if record.get("_grid_cell"):
            notes.append(f"grid cell: {record['_grid_cell']}")
        if _verification_evidence(record):
            notes.append(f"evidence: {_verification_evidence(record)}")
        verification_values = (
            source,
            scan_date or "Not present in CSV",
            record.get("status") or "",
            "; ".join(notes),
            record.get("place_id") or "",
            record.get("cid") or "",
            record.get("data_id") or "",
            record.get("_geo_cell") or record.get("_grid_cell") or "",
            classify_lead(record),
            record.get("_enrichment_checked_at") or "",
            record.get("_enrichment_sources") or "",
            record.get("_enrichment_evidence") or "",
            record.get("_enrichment_notes") or "",
            record.get("other_social") or "",
            zalo_status,
        )
        for column_number, value in enumerate(verification_values, start=1):
            cell = verification.cell(
                row=row_number, column=column_number, value=value
            )
            cell.number_format = "@"

    for column in verification.columns:
        letter = column[0].column_letter
        verification.column_dimensions[letter].width = min(
            max(max(len(str(cell.value or "")) for cell in column) + 2, 14), 55
        )
    verification.freeze_panes = "A2"
    verification.auto_filter.ref = verification.dimensions

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _read_scan_csv(path):
    if not path.exists() or path.stat().st_size == 0:
        return [], []
    with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or []
    return read_csv(path), fieldnames


def _read_partial_scan_csv(path):
    if not path.exists() or path.stat().st_size == 0:
        return [], []
    with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file, strict=True)
        fieldnames = reader.fieldnames or []
        if not fieldnames or len(fieldnames) != len(set(fieldnames)):
            raise ValueError("CSV không có tiêu đề hợp lệ.")
        missing_fields = set(SOURCE_FIELDS.values()) - set(fieldnames)
        if missing_fields:
            raise ValueError(
                "CSV thiếu các cột cần ánh xạ: " + ", ".join(sorted(missing_fields))
            )

        rows = []
        while True:
            try:
                row = next(reader)
            except StopIteration:
                break
            except csv.Error:
                break
            if None in row or any(value is None for value in row.values()):
                break
            rows.append(row)
    return rows, fieldnames


def _read_completed_scan_csv(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file, strict=True)
        fieldnames = reader.fieldnames or []
        if not fieldnames or len(fieldnames) != len(set(fieldnames)):
            raise ValueError("CSV hoàn tất không có tiêu đề hợp lệ.")
        missing_fields = set(SOURCE_FIELDS.values()) - set(fieldnames)
        if missing_fields:
            raise ValueError(
                "CSV hoàn tất thiếu cột: " + ", ".join(sorted(missing_fields))
            )
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(
                    f"CSV hoàn tất bị thiếu dữ liệu tại dòng {line_number}."
                )
    return fieldnames


def _rebuild_scan_records(scan):
    batches = scan.setdefault("record_batches", {})
    records = [record for rows in batches.values() for record in rows]
    scan["records"] = records
    scan["raw_count"] = len(records)


def _refresh_valid_count(scan):
    records = scan["records"]
    bounds = scan["region_bounds"]
    if (scan.get("indexed_records") is not records
            or scan.get("indexed_region") != bounds
            or scan["indexed_count"] > len(records)):
        scan["indexed_records"] = records
        scan["indexed_region"] = bounds
        scan["merchant_index"] = _MerchantIndex()
        scan["indexed_count"] = 0
        scan["in_region_count"] = 0
    index = scan["merchant_index"]
    layout = scan.get("grid_layout")
    for record in records[scan["indexed_count"]:]:
        coordinates = _record_coordinates(record)
        if bounds is not None and (coordinates is None or not point_in_bounds(*coordinates, bounds)):
            continue
        scan["in_region_count"] += 1
        if layout and coordinates:
            record["_geo_cell"] = layout.cell_id_at(*coordinates)
        index.add(record)
    scan["indexed_count"] = len(records)
    scan["unique_records"] = index.records
    scan["valid_count"] = len(index.records)
    scan["outside_region_count"] = len(records) - scan["in_region_count"]
    scan["duplicate_count"] = scan["in_region_count"] - scan["valid_count"]


def _persist_scan_records(scan):
    run_dir = scan.get("run_dir")
    fieldnames = scan.get("raw_fieldnames", [])
    if not run_dir or not fieldnames:
        return
    fields = list(fieldnames)
    for field in ("_grid_cell", "_grid_attempt"):
        if field not in fields:
            fields.append(field)
    path = Path(run_dir) / "collected.csv"
    temporary_path = path.with_suffix(".csv.tmp")
    try:
        with temporary_path.open("w", encoding="utf-8-sig", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(
                {field: record.get(field, "") for field in fields}
                for record in scan["records"]
            )
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    scan["collected_path"] = str(path)


def _save_checkpoint(scan):
    run_dir = scan.get("run_dir")
    if not run_dir:
        return
    process_identity = dict(scan.get("process_identity") or {})
    process_tree = []
    for (pid, create_time), process in scan.get("tracked_processes", {}).items():
        try:
            process_tree.append(
                {
                    "pid": pid,
                    "create_time": create_time,
                    "executable": str(Path(process.exe()).resolve()),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    process_identity["process_tree"] = process_tree
    payload = {
        "version": 2,
        "run_dir": str(run_dir),
        "status": scan["status"],
        "cell_count": scan["cell_count"],
        "queue_path": str(scan["queue"].path),
        "queries": scan["queries"],
        "cell_size_m": scan["cell_size_m"],
        "depth": scan["depth"],
        "target": scan["target"],
        "maximum_coverage": scan["maximum_coverage"],
        "cell_timeout_seconds": scan["cell_timeout_seconds"],
        "idle_timeout_seconds": scan["idle_timeout_seconds"],
        "grid_log_metrics": scan.get(
            "grid_log_metrics", _empty_grid_log_metrics()
        ),
        "filters": scan["filters"],
        "region_bounds": scan["region_bounds"],
        "raw_fieldnames": scan["raw_fieldnames"],
        "raw_count": scan["raw_count"],
        "valid_count": scan.get("valid_count", 0),
        "in_region_count": scan.get("in_region_count", 0),
        "duplicate_count": scan.get("duplicate_count", 0),
        "new_merchant_count": _new_merchant_count(scan),
        "elapsed_seconds": _run_elapsed(scan),
        "completed_cpu_seconds": scan.get("completed_cpu_seconds", 0),
        "peak_ram_bytes": scan.get("peak_ram_bytes", 0),
        "failure_streak": scan.get("failure_streak", {}),
        "runner_blocker": scan.get("runner_blocker", ""),
        "failed_cells": scan["failed_cells"],
        "access_errors": scan["access_errors"],
        "timeouts": scan["timeouts"],
        "log_entries": scan["log_entries"],
        "new_merchant_ids": sorted(scan.get("new_merchant_ids", ())),
        "priority_cells": scan.get("priority_cells", []),
        "reused_query_count": scan.get("reused_query_count", 0),
        "started": scan["started"],
        "active_cell_id": scan.get("active_cell_id", ""),
        "process_identity": process_identity,
        "run_config": scan["run_config"],
        "resource_manager": scan.get("resource_manager", {}),
    }
    path = Path(run_dir) / "checkpoint.json"
    temporary_path = path.with_suffix(".json.tmp")
    try:
        temporary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _terminate_checkpoint_process(identity):
    pid = identity.get("pid")
    saved_create_time = identity.get("create_time")
    if not pid:
        return False
    if saved_create_time is None:
        detail = identity.get("identity_error", "không có thời điểm tạo")
        raise RuntimeError(
            f"Checkpoint thiếu định danh tiến trình ({detail}); không resume an toàn."
        )
    identities = [
        {
            "pid": pid,
            "create_time": saved_create_time,
            "executable": identity.get("executable"),
        },
        *identity.get("process_tree", []),
    ]
    processes = []
    seen = set()
    root_process = None
    for process_identity in identities:
        process_pid = process_identity.get("pid")
        process_create_time = process_identity.get("create_time")
        if not process_pid or process_create_time is None:
            continue
        try:
            process = psutil.Process(int(process_pid))
            if abs(process.create_time() - float(process_create_time)) > 1:
                continue
            executable = Path(process.exe()).resolve()
        except psutil.NoSuchProcess:
            continue
        except (OSError, psutil.AccessDenied) as exc:
            raise RuntimeError(
                f"Không thể xác minh scraper cũ trước khi resume: {exc}"
            ) from exc
        expected_executable = process_identity.get("executable")
        if expected_executable and executable != Path(expected_executable).resolve():
            continue
        if int(process_pid) == int(pid) and executable != SCANNER.resolve():
            continue
        process_key = (process.pid, process_create_time)
        if process_key not in seen:
            processes.append(process)
            seen.add(process_key)
        if int(process_pid) == int(pid):
            root_process = process
    if root_process:
        try:
            for child in root_process.children(recursive=True):
                try:
                    child_create_time = child.create_time()
                except psutil.NoSuchProcess:
                    continue
                process_key = (child.pid, child_create_time)
                if process_key not in seen:
                    processes.append(child)
                    seen.add(process_key)
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            raise RuntimeError(f"Không thể kiểm tra cây scraper cũ: {exc}") from exc
    if not processes:
        return False

    waiting = []
    for process in reversed(processes):
        try:
            process.terminate()
            waiting.append(process)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise RuntimeError(f"Không thể dừng scraper cũ trước khi resume: {exc}") from exc
    _, alive = psutil.wait_procs(waiting, timeout=4)
    for process in alive:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise RuntimeError(f"Không thể kết thúc scraper cũ trước khi resume: {exc}") from exc
    _, still_alive = psutil.wait_procs(alive, timeout=4)
    if still_alive:
        raise RuntimeError("Scraper cũ vẫn chạy; không thể resume an toàn.")
    return True


def _recover_finished_checkpoint_cell(queue, run_dir, cell_id):
    if not cell_id:
        return False
    cell = queue.get(cell_id)
    if not cell:
        return False
    attempt = max(int(cell.get("attempt", 0)), 1)
    output_path = Path(run_dir) / (
        f"{cell_id}{'.attempt' + str(attempt) if attempt > 1 else ''}.csv"
    )
    log_path = _grid_cell_log_path(run_dir, cell_id, attempt)
    if not output_path.is_file() or not log_path.is_file():
        return False
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        if not re.search(r'"message"\s*:\s*"scrapemate exited"', log_text):
            return False
        if any(
            re.search(pattern, log_text, re.IGNORECASE)
            for pattern in BLOCK_PATTERNS
        ):
            return False
        stats = [
            json.loads(line)
            for line in log_text.splitlines()
            if line.startswith("{")
        ]
        failed_jobs = any(
            isinstance(entry, dict)
            and int(entry.get("numOfJobsFailed", 0) or 0) > 0
            for entry in stats
        )
        if failed_jobs:
            return False
        fieldnames = _read_completed_scan_csv(output_path)
    except (OSError, UnicodeError, csv.Error, ValueError, TypeError):
        return False
    cell["status"] = "done"
    cell["exit_code"] = None
    cell["error"] = (
        "Recovered completed output after scraper exit; exit code unavailable. "
        "Coverage remains unverified."
    )
    queue.save(cell)
    return True


def _find_resumable_checkpoint():
    paths = sorted(
        ROOT.glob("merchant_grid_*/checkpoint.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    resumable_statuses = {"running", "stopped", "timeout", "interrupted"}
    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        status = payload.get("status")
        if payload.get("version") == 1:
            incomplete_cells = any(
                cell.get("status")
                in {"pending", "running", "failed", "timeout", "stopped"}
                for cell in payload.get("cells", [])
            )
        elif payload.get("version") == 2:
            queue = GridQueue(path.parent)
            counts = queue.counts()
            incomplete_cells = any(
                counts.get(cell_status, 0)
                for cell_status in ("pending", "running", "failed", "timeout", "stopped")
            )
        else:
            continue
        if (
            status in resumable_statuses
            or (status == "complete" and payload.get("failed_cells", 0))
        ) and incomplete_cells:
            return path
    return None


def _load_grid_checkpoint(path):
    running_pid = _running_gosom_pid()
    if running_pid is not None:
        raise RuntimeError(f"Không thể tiếp tục checkpoint khi Gosom đang chạy (PID {running_pid}).")
    path = Path(path).resolve()
    payload = json.loads(path.read_text(encoding="utf-8"))
    run_dir = Path(payload.get("run_dir", "")).resolve()
    version = payload.get("version")
    if (
        version not in {1, 2}
        or run_dir.parent != ROOT
        or not run_dir.name.startswith("merchant_grid_")
        or path != run_dir / "checkpoint.json"
    ):
        raise ValueError("Checkpoint không hợp lệ hoặc nằm ngoài thư mục dự án.")
    if payload.get("status") == "blocked":
        raise ValueError("Lượt bị chặn bởi nguồn không thể tự động resume.")
    scraper_was_running = False
    if payload.get("status") == "running":
        process_identity = payload.get("process_identity") or {}
        if payload.get("active_cell_id") and not process_identity.get("pid"):
            raise RuntimeError(
                "Checkpoint có cell đang chạy nhưng thiếu PID; không resume an toàn."
            )
        scraper_was_running = _terminate_checkpoint_process(process_identity)

    queue = GridQueue(run_dir)
    if version == 1:
        cells = payload.get("cells")
        if not isinstance(cells, list) or not cells:
            raise ValueError("Checkpoint cũ không có danh sách cell hợp lệ.")
        if not queue.path.exists():
            queue.initialize(cells)
    elif not queue.path.is_file():
        raise ValueError("Checkpoint thiếu hàng đợi cell trên ổ đĩa.")
    if not scraper_was_running:
        _recover_finished_checkpoint_cell(
            queue, run_dir, payload.get("active_cell_id", "")
        )
    queue.retry_incomplete()
    counts = queue.counts()
    total_cells = queue.total()
    if total_cells < 1:
        raise ValueError("Hàng đợi checkpoint không có cell hợp lệ.")
    failed_cells = counts.get("failed", 0) + counts.get("timeout", 0)
    timeouts = counts.get("timeout", 0)
    region_bounds = tuple(payload["region_bounds"])
    run_config = dict(payload["run_config"])
    run_config.update(maximum_coverage=True, target=None)
    recorded_metrics = payload.get("grid_log_metrics") or {}
    if not payload.get("active_cell_id") and _empty_grid_log_metrics().keys() <= recorded_metrics.keys():
        grid_log_metrics = _normalize_grid_log_metrics(recorded_metrics)
    else:
        grid_log_metrics = _rebuild_grid_log_metrics(run_dir, queue, region_bounds)

    scan = {
        "queue": queue,
        "cell_count": total_cells,
        "queries": payload["queries"],
        "cell_size_m": payload["cell_size_m"],
        "depth": payload["depth"],
        "target": None,
        "maximum_coverage": True,
        "cell_timeout_seconds": payload.get(
            "cell_timeout_seconds", SCAN_TIMEOUT_SECONDS
        ),
        "idle_timeout_seconds": payload.get(
            "idle_timeout_seconds", IDLE_TIMEOUT_SECONDS
        ),
        "filters": _collection_filters(),
        "region_bounds": region_bounds,
        "grid_layout": make_grid(region_bounds, payload["cell_size_m"]),
        "new_merchant_ids": set(payload.get("new_merchant_ids", [])),
        "priority_cells": payload.get("priority_cells", []),
        "reused_query_count": payload.get("reused_query_count", 0),
        "use_scan_history": run_config.get("reuse_completed_queries", False),
        "records": [],
        "record_batches": {},
        "valid_count": 0,
        "raw_fieldnames": payload.get("raw_fieldnames", []),
        "raw_count": 0,
        "spatial_excluded": 0,
        "grid_log_metrics": grid_log_metrics,
        "active_grid_log_metrics": _empty_grid_log_metrics(),
        "grid_log_line_buffer": "",
        "failed_cells": failed_cells,
        "access_errors": payload.get("access_errors", 0),
        "timeouts": timeouts,
        "log_entries": payload.get("log_entries", []),
        "status": "running",
        "error": "",
        "run_dir": str(run_dir),
        "run_config": run_config,
        "started": payload["started"],
        "started_monotonic": time.monotonic(),
        "process": None,
        "process_identity": None,
        "active_cell_id": "",
        "active_output_path": "",
        "active_log_path": "",
        "active_cpu_seconds": 0.0,
        "completed_cpu_seconds": payload.get("completed_cpu_seconds", 0.0),
        "cpu_seconds": 0.0,
        "avg_cpu_percent": 0.0,
        "peak_ram_bytes": payload.get("peak_ram_bytes", 0),
        "current_ram_bytes": 0,
        "tracked_processes": {},
        "cleanup_errors": [],
        "log_scan_offset": 0,
        "log_detection_tail": "",
        "log_text_tail": "",
        "source_block_detected": False,
        "resource_manager": {
            **(payload.get("resource_manager") or {}),
            "healthy_since": None,
        },
        "active_results_signature": None,
        "ui_refresh_pending": False,
        "last_full_render_monotonic": time.monotonic(),
    }

    collected_path = run_dir / "collected.csv"
    if collected_path.is_file() and collected_path.stat().st_size:
        records, fieldnames = _read_scan_csv(collected_path)
        if fieldnames:
            scan["raw_fieldnames"] = [
                field
                for field in fieldnames
                if field not in {"_grid_cell", "_grid_attempt"}
            ]
        collected_cell_ids = {
            record.get("_grid_cell", "") for record in records
        }
        valid_cell_ids = queue.existing_ids(collected_cell_ids)
        for record in records:
            cell_id = record.get("_grid_cell", "")
            if cell_id not in valid_cell_ids:
                continue
            try:
                attempt = int(record.get("_grid_attempt") or 1)
            except ValueError:
                attempt = 1
            scan["record_batches"].setdefault(
                f"{cell_id}:{attempt}", []
            ).append(record)
    output_paths = []
    for output_path in run_dir.glob("R*.csv"):
        match = re.fullmatch(
            r"(R\d+C\d+)(?:\.attempt(\d+))?\.csv", output_path.name
        )
        if match:
            output_paths.append((output_path, match))
    valid_output_ids = queue.existing_ids(
        match.group(1) for _, match in output_paths
    )
    for output_path, match in output_paths:
        cell_id = match.group(1)
        if cell_id not in valid_output_ids or not output_path.stat().st_size:
            continue
        attempt = int(match.group(2) or 1)
        batch_key = f"{cell_id}:{attempt}"
        if batch_key in scan["record_batches"]:
            continue
        rows, fieldnames = _read_partial_scan_csv(output_path)
        if fieldnames and not scan["raw_fieldnames"]:
            scan["raw_fieldnames"] = fieldnames
        scan["record_batches"][batch_key] = [
            {
                **row,
                "_grid_cell": cell_id,
                "_grid_attempt": attempt,
            }
            for row in rows
        ]
    _rebuild_scan_records(scan)
    cell_raw_counts = {}
    for batch_key, rows in scan["record_batches"].items():
        cell_id = batch_key.rsplit(":", 1)[0]
        cell_raw_counts[cell_id] = cell_raw_counts.get(cell_id, 0) + len(rows)
    queue.update_raw_counts(cell_raw_counts)
    if scan["records"]:
        _refresh_valid_count(scan)
        _persist_scan_records(scan)
    _save_checkpoint(scan)
    return scan


def _collect_cell_results(scan, cell, allow_partial=False, persist=True):
    reader = _read_partial_scan_csv if allow_partial else _read_scan_csv
    rows, fieldnames = reader(Path(scan["active_output_path"]))
    fieldnames_changed = bool(fieldnames and not scan["raw_fieldnames"])
    if fieldnames and not scan["raw_fieldnames"]:
        scan["raw_fieldnames"] = fieldnames
    attempt = int(cell.get("attempt", 1))
    batch_key = f"{cell['id']}:{attempt}"
    if rows:
        tagged_rows = [
            {
                **row,
                "_grid_cell": cell["id"],
                "_grid_attempt": attempt,
            }
            for row in rows
        ]
        layout = scan.get("grid_layout")
        if layout:
            for record in tagged_rows:
                coordinates = _record_coordinates(record)
                if coordinates:
                    cell_id = layout.cell_id_at(*coordinates)
                    if cell_id:
                        record["_geo_cell"] = cell_id
        batches = scan.setdefault("record_batches", {})
        previous = batches.get(batch_key)
        changed = tagged_rows != previous
        if changed:
            if previous is None or (
                next(reversed(batches)) == batch_key and tagged_rows[:len(previous)] == previous
            ):
                new_rows = tagged_rows[len(previous or ()):]
                scan["records"].extend(new_rows)
                tagged_rows = [*(previous or ()), *new_rows]
                scan["raw_count"] = len(scan["records"])
            else:
                scan["records"] = [
                    record for key, batch in batches.items()
                    for record in (tagged_rows if key == batch_key else batch)
                ]
                scan["raw_count"] = len(scan["records"])
            batches[batch_key] = tagged_rows
            cell["raw_count"] = sum(
                len(batch)
                for key, batch in scan["record_batches"].items()
                if key.startswith(f"{cell['id']}:")
            )
            scan["queue"].save(cell)
            _refresh_valid_count(scan)
        if persist:
            _persist_scan_records(scan)
            _save_checkpoint(scan)
        elif changed:
            _save_checkpoint(scan)
    if fieldnames_changed and not rows:
        _save_checkpoint(scan)


def _refresh_active_results(scan):
    cell = scan["queue"].get(scan["active_cell_id"])
    if cell is None:
        return False
    output_signature = _file_signature(scan["active_output_path"])
    if output_signature is None or output_signature == scan.get(
        "active_results_signature"
    ):
        return False
    before = len(scan["records"])
    batches_before = dict(scan.get("record_batches", {}))
    try:
        _collect_cell_results(scan, cell, allow_partial=True, persist=False)
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        cell["error"] = f"CSV live đang được ghi, sẽ đọc lại: {exc}"
        return False
    scan["active_results_signature"] = output_signature
    if cell.get("error", "").startswith("CSV live đang được ghi"):
        cell["error"] = ""
    return (
        len(scan["records"]) != before
        or scan.get("record_batches", {}) != batches_before
    )


def _full_app_refresh_due(scan, now=None):
    if not scan.get("ui_refresh_pending"):
        return False
    now = time.monotonic() if now is None else now
    last_refresh = scan.get("last_full_render_monotonic", now)
    if now - last_refresh < FULL_APP_REFRESH_SECONDS:
        return False
    scan["last_full_render_monotonic"] = now
    scan["ui_refresh_pending"] = False
    return True


def _file_signature(path):
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _watchdog_is_idle(scan, now=None):
    now = time.monotonic() if now is None else now
    activity = False
    for path_key, signature_key in (
        ("active_log_path", "last_log_signature"),
        ("active_output_path", "last_output_signature"),
    ):
        signature = _file_signature(scan.get(path_key, ""))
        if signature != scan.get(signature_key):
            scan[signature_key] = signature
            activity = True
    cpu_seconds = scan.get("active_cpu_seconds", 0.0)
    if cpu_seconds > scan.get("last_cpu_seconds", 0.0) + 0.01:
        scan["last_cpu_seconds"] = cpu_seconds
        activity = True
    if activity:
        scan["last_progress_monotonic"] = now
    return (
        now - scan.get("last_progress_monotonic", now)
        >= scan.get("idle_timeout_seconds", IDLE_TIMEOUT_SECONDS)
    )


def _empty_grid_log_metrics():
    return {
        "raw_candidates": 0,
        "cell_bbox_excluded": 0,
        "cell_bbox_kept": 0,
        "target_region_kept": 0,
        "target_region_excluded": 0,
    }


def _normalize_grid_log_metrics(metrics):
    return {
        name: int((metrics or {}).get(name, 0) or 0)
        for name in _empty_grid_log_metrics()
    }


def _grid_log_line_metrics(line, bounds, region_bounds=None):
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict):
        return None
    if entry.get("message") != "job finished" or entry.get("status") != "success":
        return None
    job = entry.get("job")
    if not isinstance(job, str) or "/maps/place/" not in job:
        return None
    match = re.search(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", job)
    if not match:
        return None
    latitude, longitude = (float(value) for value in match.groups())
    metrics = _empty_grid_log_metrics()
    metrics["raw_candidates"] = 1
    metric = (
        "cell_bbox_kept"
        if point_in_bounds(latitude, longitude, bounds)
        else "cell_bbox_excluded"
    )
    metrics[metric] = 1
    if region_bounds is not None:
        region_metric = (
            "target_region_kept"
            if point_in_bounds(latitude, longitude, region_bounds)
            else "target_region_excluded"
        )
        metrics[region_metric] = 1
    return metrics


def _parse_grid_log_metrics(log_text, bounds, region_bounds=None):
    metrics = _empty_grid_log_metrics()
    for line in log_text.splitlines():
        line_metrics = _grid_log_line_metrics(line, bounds, region_bounds)
        if line_metrics:
            for name in metrics:
                metrics[name] += line_metrics[name]
    return metrics


def _consume_grid_log_chunk(
    scan, chunk_text, bounds, region_bounds=None, flush=False
):
    buffered = scan.get("grid_log_line_buffer", "") + chunk_text
    lines = buffered.splitlines(keepends=True)
    trailing = ""
    if lines and not lines[-1].endswith(("\n", "\r")):
        trailing = lines.pop()
    if flush and trailing:
        lines.append(trailing)
        trailing = ""
    scan["grid_log_line_buffer"] = trailing
    metrics = _normalize_grid_log_metrics(
        scan.setdefault("active_grid_log_metrics", _empty_grid_log_metrics())
    )
    scan["active_grid_log_metrics"] = metrics
    for line in lines:
        line_metrics = _grid_log_line_metrics(
            line.strip(), bounds, region_bounds
        )
        if line_metrics:
            for name in metrics:
                metrics[name] += line_metrics[name]


def _grid_cell_log_path(run_dir, cell_id, attempt):
    suffix = "" if attempt == 1 else f".attempt{attempt}"
    return Path(run_dir) / f"{cell_id}{suffix}.log"


def _rebuild_grid_log_metrics(
    run_dir, queue, region_bounds=None, exclude_attempt=None
):
    totals = _empty_grid_log_metrics()
    for offset in range(0, queue.total(), 100):
        for cell in queue.page(100, offset):
            try:
                attempts = int(cell.get("attempt", 0))
            except (TypeError, ValueError):
                attempts = 0
            for attempt in range(1, attempts + 1):
                if exclude_attempt == (cell["id"], attempt):
                    continue
                log_path = _grid_cell_log_path(run_dir, cell["id"], attempt)
                if not log_path.is_file():
                    continue
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
                metrics = _parse_grid_log_metrics(
                    log_text, cell["bounds"], region_bounds
                )
                for name in totals:
                    totals[name] += metrics[name]
    return totals


def _upgrade_scan_grid_log_metrics(scan):
    totals = scan.get("grid_log_metrics", {})
    if {
        "target_region_kept",
        "target_region_excluded",
    }.issubset(totals):
        return
    active_cell_id = scan.get("active_cell_id")
    active_cell = (
        scan["queue"].get(active_cell_id) if active_cell_id else None
    )
    active_attempt = (
        int(active_cell.get("attempt", 1)) if active_cell else 0
    )
    exclude_attempt = (
        (active_cell_id, active_attempt) if active_cell else None
    )
    scan["grid_log_metrics"] = _rebuild_grid_log_metrics(
        scan["run_dir"],
        scan["queue"],
        scan["region_bounds"],
        exclude_attempt=exclude_attempt,
    )
    if not active_cell:
        return
    active_metrics = _normalize_grid_log_metrics(
        scan.get("active_grid_log_metrics", _empty_grid_log_metrics())
    )
    active_log_path = scan.get("active_log_path")
    offset = scan.get("log_scan_offset", 0)
    if active_log_path and offset:
        with Path(active_log_path).open("rb") as log_file:
            prefix = log_file.read(offset).decode("utf-8", errors="replace")
        prefix_metrics = _parse_grid_log_metrics(
            prefix, active_cell["bounds"], scan["region_bounds"]
        )
        for name in ("target_region_kept", "target_region_excluded"):
            active_metrics[name] = prefix_metrics[name]
    scan["active_grid_log_metrics"] = active_metrics


def _scan_log(scan):
    log_path = scan.get("active_log_path")
    if not log_path:
        return ""
    try:
        with Path(log_path).open("rb") as log_file:
            size = log_file.seek(0, os.SEEK_END)
            offset = scan.get("log_scan_offset", 0)
            if size < offset:
                offset = 0
                scan["log_detection_tail"] = ""
                scan["log_text_tail"] = ""
                scan["grid_log_line_buffer"] = ""
                scan["active_grid_log_metrics"] = _empty_grid_log_metrics()
                scan["inactivity_detected"] = False
            log_file.seek(offset)
            remaining = size - offset
            while remaining > 0:
                chunk = log_file.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                chunk_text = chunk.decode("utf-8", errors="replace")
                active_cell = scan["queue"].get(scan["active_cell_id"])
                if active_cell:
                    _consume_grid_log_chunk(
                        scan,
                        chunk_text,
                        active_cell["bounds"],
                        scan.get("region_bounds"),
                    )
                previous = scan.get("log_detection_tail", "")
                detection_text = previous + chunk_text
                if not scan.get("inactivity_detected") and re.search(
                    INACTIVITY_EXIT_PATTERN, detection_text, re.IGNORECASE
                ):
                    scan["inactivity_detected"] = True
                scan["source_block_detected"] = (
                    scan.get("source_block_detected", False)
                    or any(
                        re.search(pattern, detection_text, re.IGNORECASE)
                        for pattern in BLOCK_PATTERNS
                    )
                )
                scan["access_errors"] += sum(
                    match.end() > len(previous)
                    for match in ACCESS_ERROR_PATTERN.finditer(detection_text)
                )
                scan["timeouts"] += sum(
                    match.end() > len(previous)
                    for match in TIMEOUT_PATTERN.finditer(detection_text)
                )
                scan["log_detection_tail"] = detection_text[-512:]
                scan["log_text_tail"] = _latest_log_text(
                    scan.get("log_text_tail", "") + chunk_text
                )
            scan["log_scan_offset"] = log_file.tell()
    except OSError:
        return ""
    if scan.get("active_cell_id"):
        cell = scan["queue"].get(scan["active_cell_id"])
        if cell:
            log_tail = scan["log_text_tail"][-1500:]
            if cell.get("log_tail") != log_tail:
                cell["log_tail"] = log_tail
                scan["queue"].save(cell)
    return scan["log_text_tail"]


def _process_tree(pid):
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return []
    try:
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    return [parent, *children]


def _record_cleanup_error(scan, error):
    message = str(error)
    errors = scan.setdefault("cleanup_errors", [])
    if message not in errors:
        errors.append(message)


def _tracked_processes(scan):
    tracked = scan.setdefault("tracked_processes", {})
    process = scan.get("process")
    if process is None:
        return list(tracked.values())
    try:
        current = _process_tree(process.pid)
    except psutil.AccessDenied as exc:
        _record_cleanup_error(scan, exc)
        current = []
    for item in current:
        try:
            identity = (item.pid, item.create_time())
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            _record_cleanup_error(scan, exc)
            identity = (item.pid, None)
        tracked[identity] = item
    return list(tracked.values())


def _update_resources(scan):
    cpu_seconds = 0.0
    resident_bytes = 0
    process = scan.get("process")
    if process is not None:
        for item in _tracked_processes(scan):
            try:
                cpu = item.cpu_times()
                cpu_seconds += cpu.user + cpu.system
                resident_bytes += item.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    scan["active_cpu_seconds"] = max(scan["active_cpu_seconds"], cpu_seconds)
    scan["cpu_seconds"] = (
        scan["completed_cpu_seconds"] + scan["active_cpu_seconds"]
    )
    scan["peak_ram_bytes"] = max(scan["peak_ram_bytes"], resident_bytes)
    scan["current_ram_bytes"] = resident_bytes
    scan["active_peak_ram_bytes"] = max(scan.get("active_peak_ram_bytes", 0), resident_bytes)
    if scan.get("active_cell_id"):
        scan["active_system_ram_peak_bytes"] = max(
            scan.get("active_system_ram_peak_bytes", 0), psutil.virtual_memory().used
        )
    elapsed = max(_run_elapsed(scan), 0.001)
    logical_cpus = psutil.cpu_count(logical=True) or 1
    scan["avg_cpu_percent"] = (
        100 * scan["cpu_seconds"] / elapsed / logical_cpus
    )


def _process_tree_rss(processes):
    resident_bytes = 0
    for item in processes:
        try:
            resident_bytes += item.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return resident_bytes


def _terminate_scan(scan):
    process = scan.get("process")
    if process is None:
        return
    _update_resources(scan)
    processes = _tracked_processes(scan)
    waiting = []
    for item in reversed(processes):
        try:
            item.terminate()
            waiting.append(item)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            _record_cleanup_error(scan, exc)
    _, alive = psutil.wait_procs(waiting, timeout=4)
    for item in alive:
        try:
            item.kill()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            _record_cleanup_error(scan, exc)
    _, still_alive = psutil.wait_procs(alive, timeout=4)
    if still_alive:
        _record_cleanup_error(
            scan,
            "Một hoặc nhiều tiến trình con vẫn chạy sau khi gửi lệnh kill."
        )
    if process.poll() is None:
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError as exc:
                if process.poll() is None:
                    _record_cleanup_error(scan, exc)
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                _record_cleanup_error(
                    scan,
                    "Tiến trình scraper vẫn chạy sau khi gửi lệnh kill."
                )
    active_cell_id = scan.get("active_cell_id")
    if active_cell_id:
        cell = scan["queue"].get(active_cell_id)
        if cell is not None:
            cell["system_ram_after_bytes"] = psutil.virtual_memory().used
            cell["system_ram_peak_bytes"] = max(
                cell.get("system_ram_peak_bytes") or 0,
                scan.get("active_system_ram_peak_bytes", 0),
                cell["system_ram_after_bytes"],
            )
            cell["scanner_ram_peak_bytes"] = max(
                cell.get("scanner_ram_peak_bytes") or 0, scan.get("active_peak_ram_bytes", 0)
            )
            cell["scanner_ram_after_bytes"] = _process_tree_rss(
                _tracked_processes(scan)
            )
            cell["elapsed_seconds"] = max(
                time.monotonic() - cell["started_monotonic"], 0
            )
            cell["cpu_seconds"] = max(
                cell["cpu_seconds"], scan["active_cpu_seconds"]
            )
            cell["exit_code"] = process.poll()
            scan["queue"].save(cell)
    if not scan.get("cleanup_errors"):
        scan["tracked_processes"] = {}


def _latest_log_text(text):
    return "".join(text.splitlines(keepends=True)[-50:])[-262144:]


def _record_scan_log(scan, cell, log_text):
    cell["log_tail"] = log_text[-1500:]
    summary = f"{cell['id']}: {cell['status']}"
    if cell.get("error"):
        summary += f" · {cell['error']}"
    combined = "\n".join([*scan["log_entries"], log_text.rstrip(), summary])
    scan["log_entries"] = _latest_log_text(combined).splitlines()


def _persist_grid_results(scan):
    if not scan["records"] or not scan["raw_fieldnames"]:
        return
    records = scan.get("unique_records")
    if records is None:
        _refresh_valid_count(scan)
        records = scan["unique_records"]
    interrupted = scan["status"] in {"timeout", "stopped", "blocked"} or bool(
        scan["failed_cells"]
    )
    if interrupted:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output_path = ROOT / f"grid_scan_partial_{timestamp}.csv"
    else:
        output_path = ROOT / "grid_scan_latest.csv"
    temporary_path = output_path.with_suffix(output_path.suffix + ".tmp")
    try:
        with temporary_path.open("w", encoding="utf-8-sig", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=scan["raw_fieldnames"])
            writer.writeheader()
            for record in records:
                writer.writerow(
                    {
                        field: record.get(field, "")
                        for field in scan["raw_fieldnames"]
                    }
                )
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    scan["raw_path"] = str(output_path)


def _finish_grid_scan(scan, status, error=""):
    scan["status"] = status
    scan["error"] = error
    scan["ended"] = datetime.now().astimezone().isoformat(timespec="seconds")
    scan["elapsed_seconds"] = _run_elapsed(scan)
    _update_resources(scan)
    scan["log_text"] = "\n".join(scan["log_entries"])
    try:
        _refresh_valid_count(scan)
        _persist_grid_results(scan)
    except OSError as exc:
        scan["error"] = f"{scan['error']} Không lưu được CSV thô: {exc}".strip()
    run_dir = scan.get("run_dir")
    if run_dir and Path(run_dir).exists():
        counts = scan["queue"].counts()
        scan["pending_cells"] = counts.get("pending", 0)
        _save_checkpoint(scan)
        scan["diagnostics_dir"] = run_dir


def _merchant_history_keys(record):
    keys = {f"{field}:{value}" for field, value in _record_identifiers(record)}
    return sorted(keys)


def _run_elapsed(scan):
    if scan.get("elapsed_seconds") is not None:
        return scan["elapsed_seconds"]
    try:
        return max((datetime.now().astimezone() - datetime.fromisoformat(scan["started"])).total_seconds(), 0)
    except (KeyError, TypeError, ValueError):
        return max(time.monotonic() - scan.get("started_monotonic", time.monotonic()), 0)


def _new_merchant_count(scan):
    ids = scan.get("new_merchant_ids")
    return sum(bool(ids.intersection(_merchant_history_keys(row)))
               for row in scan.get("unique_records", ())) if ids else 0


def _track_discovery_outcome(scan, cell):
    reason = cell_failure_reason(cell["status"], cell.get("error", ""), cell.get("exit_code"))
    if reason:
        cell["failure_reason"] = reason
    else:
        cell.pop("failure_reason", None)
    if cell["status"] not in {"done", "failed", "timeout"}:
        return False
    return track_cell_failure(scan.setdefault("failure_streak", {}), reason)


def _continue_after_cell(scan, circuit_open):
    if circuit_open:
        state = scan["failure_streak"]
        _finish_grid_scan(scan, "interrupted",
                          f"Tạm dừng sau {state['count']} cell lỗi liên tiếp ({state['reason']}). "
                          "Kết quả một phần và checkpoint đã lưu.")
    else:
        _save_checkpoint(scan)
        _launch_next_cell(scan)


def _remember_cell(scan, cell, history, completed=None, cached=False):
    rows = scan["record_batches"].get(f"{cell['id']}:{cell['attempt']}", ())
    leads, _ = filter_records(rows, [], [], [], target=None, region_bounds=scan["region_bounds"])
    if completed or cached:
        layout = scan["grid_layout"]
        density = Counter(layout.cell_id_at(*_record_coordinates(row)) for row in leads)
        scan["priority_cells"] = [cell_id for cell_id, _ in density.most_common()]
    keys = [_merchant_history_keys(row) for row in leads]
    new = history.record(scan["run_dir"], ((group, cached) for group in keys), completed)
    known = scan.setdefault("new_merchant_ids", set())
    for group, is_new in zip(keys, new):
        if is_new:
            known.update(group)
        else:
            known.difference_update(group)


def _save_cell_discovery_metrics(scan, cell):
    accepted = getattr(scan.get("merchant_index"), "accepted", set())
    counts = dict.fromkeys(("raw", "inside_cell", "outside_cell", "outside_target",
                            "unknown_coordinates", "duplicates", "unique_retained", "unique_new"), 0)
    new_ids = scan.get("new_merchant_ids", set())
    batches = scan.get("record_batches", {})
    for attempt in range(1, int(cell.get("attempt", 0)) + 1):
        batch = batches.get(f"{cell['id']}:{attempt}", ())
        counts["raw"] += len(batch)
        for record in batch:
            point = _record_coordinates(record)
            if point is None:
                counts["unknown_coordinates"] += 1
                continue
            counts["inside_cell" if point_in_bounds(*point, cell["bounds"]) else "outside_cell"] += 1
            if not point_in_bounds(*point, scan["region_bounds"]):
                counts["outside_target"] += 1
            elif id(record) not in accepted:
                counts["duplicates"] += 1
            else:
                counts["unique_retained"] += 1
                counts["unique_new"] += bool(new_ids.intersection(_merchant_history_keys(record)))
    cell["discovery_metrics"] = counts | {
        "source": "Gosom (cache)" if cell.get("reused_query") else "Gosom",
        "elapsed_seconds": cell.get("elapsed_seconds") or 0,
    }


def _reuse_completed_cell(scan, cell, history, signature):
    started = time.monotonic()
    cached_path = history.completed_output(signature)
    if not cached_path:
        return False
    try:
        _read_completed_scan_csv(cached_path)
    except (OSError, ValueError, csv.Error, UnicodeError):
        return False
    cell["attempt"] = int(cell.get("attempt", 0)) + 1
    suffix = "" if cell["attempt"] == 1 else f".attempt{cell['attempt']}"
    output_path = Path(scan["run_dir"]) / f"{cell['id']}{suffix}.csv"
    temporary_path = output_path.with_suffix(".cache.tmp")
    shutil.copyfile(cached_path, temporary_path)
    os.replace(temporary_path, output_path)
    scan["active_output_path"] = str(output_path)
    _collect_cell_results(scan, cell)
    cell["status"] = "done"
    cell["reused_query"] = True
    cell["elapsed_seconds"] = time.monotonic() - started
    scan["queue"].save(cell)
    scan["reused_query_count"] = scan.get("reused_query_count", 0) + 1
    try:
        _remember_cell(scan, cell, history, cached=True)
    except sqlite3.Error as exc:
        _record_scan_log(scan, cell, f"Không cập nhật được lịch sử Merchant: {exc}")
    _save_cell_discovery_metrics(scan, cell)
    _record_scan_log(scan, cell, "Đã dùng lại kết quả truy vấn hoàn tất.")
    scan["queue"].save(cell)
    _save_checkpoint(scan)
    return True


def _running_gosom_pid():
    executable_name = Path(str(SCANNER)).name.casefold()
    return next(
        (process.pid for process in psutil.process_iter(["name"])
         if (process.info.get("name") or "").casefold() == executable_name),
        None,
    )


def _launch_next_cell(scan):
    while scan["status"] == "running":
        priority = scan.get("priority_cells")
        cell = (scan["queue"].preferred_pending(priority) if priority
                else scan["queue"].next_pending())
        if cell is None:
            counts = scan["queue"].counts()
            if any(counts.get(status) for status in ("failed", "timeout", "stopped", "running")):
                _finish_grid_scan(scan, "interrupted", "Còn ô chưa hoàn tất; có thể tiếp tục từ checkpoint.")
            else:
                _finish_grid_scan(scan, "complete")
            return False
        if scan.get("use_scan_history"):
            try:
                history = ScanHistory(ROOT / "scan_history.sqlite3")
                signature = history.signature(scan, cell, SCANNER)
                if _reuse_completed_cell(scan, cell, history, signature):
                    continue
            except (OSError, sqlite3.Error, csv.Error, UnicodeError, ValueError) as exc:
                _record_scan_log(scan, cell, f"Không dùng được bộ nhớ truy vấn: {exc}")

        running_pid = _running_gosom_pid()
        if running_pid is not None:
            message = f"Đang chờ Gosom từ lượt quét khác (PID {running_pid}). Hàng đợi đã lưu."
            if scan.get("runner_blocker") != message:
                scan["runner_blocker"] = message
                _save_checkpoint(scan)
            return False
        scan.pop("runner_blocker", None)
        memory = psutil.virtual_memory()
        resource_state = scan.setdefault("resource_manager", {})
        if not AutoPerformanceManager.allow_next_cell(
            memory.total,
            memory.available,
            resource_state,
            time.monotonic(),
            cpu_percent=psutil.cpu_percent(interval=None),
        ):
            _save_checkpoint(scan)
            return False

        cell["status"] = "running"
        cell["attempt"] = int(cell.get("attempt", 0)) + 1
        cell["started_monotonic"] = time.monotonic()
        cell["system_ram_before_bytes"] = psutil.virtual_memory().used
        cell["system_ram_peak_bytes"] = cell["system_ram_before_bytes"]
        cell["system_ram_after_bytes"] = None
        cell["scanner_ram_peak_bytes"] = 0
        cell["scanner_ram_after_bytes"] = None
        cell["cpu_seconds"] = 0.0
        cell["elapsed_seconds"] = 0.0
        cell["exit_code"] = None
        scan["queue"].save(cell)
        input_path = Path(scan["run_dir"]) / "queries.txt"
        attempt_suffix = "" if cell["attempt"] == 1 else f".attempt{cell['attempt']}"
        output_path = Path(scan["run_dir"]) / (
            f"{cell['id']}{attempt_suffix}.csv"
        )
        log_path = Path(scan["run_dir"]) / f"{cell['id']}{attempt_suffix}.log"
        center, zoom = cell_search_view(cell["bounds"])
        geo = ",".join(f"{value:.7f}" for value in center)
        command = [
            str(SCANNER),
            "-input",
            str(input_path),
            "-results",
            str(output_path),
            "-c",
            "1",
            "-depth",
            str(scan["depth"]),
            "-lang",
            "vi",
            "-exit-on-inactivity",
            f"{scan['idle_timeout_seconds']}s",
            "-geo",
            geo,
            "-zoom",
            str(zoom),
        ]
        try:
            cell["command"] = command
            command_path = Path(scan["run_dir"]) / f"{cell['id']}.command.json"
            command_path.write_text(
                json.dumps(
                    {
                        "argv": command,
                        "cell_bounds": cell["bounds"],
                        "target_region_bounds": scan.get("region_bounds"),
                        "search_center": center,
                        "search_zoom": zoom,
                        "depth": scan["depth"],
                        "queries": scan["queries"],
                        "query_count": len(scan["queries"]),
                        "cell_id": cell["id"],
                        "attempt": cell["attempt"],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            with log_path.open("w", encoding="utf-8") as log_file:
                process = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    creationflags=(
                        subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                    ),
                )
        except OSError as exc:
            cell["status"] = "failed"
            cell["error"] = str(exc)
            cell["system_ram_after_bytes"] = psutil.virtual_memory().used
            cell["elapsed_seconds"] = max(
                time.monotonic() - cell["started_monotonic"], 0
            )
            scan["failed_cells"] += 1
            scan["queue"].save(cell)
            _record_scan_log(scan, cell, str(exc))
            _finish_grid_scan(
                scan,
                "interrupted",
                f"Không khởi chạy được scraper cho cell {cell['id']}: {exc}",
            )
            return False

        scan["process"] = process
        scan["active_peak_ram_bytes"] = 0
        scan["active_system_ram_peak_bytes"] = cell["system_ram_before_bytes"]
        scan["process_identity"] = {"pid": process.pid}
        try:
            process_info = psutil.Process(process.pid)
            scan["process_identity"].update(
                {
                    "create_time": process_info.create_time(),
                    "executable": str(Path(process_info.exe()).resolve()),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
            scan["process_identity"]["identity_error"] = str(exc)
        scan["active_cell_id"] = cell["id"]
        scan["active_output_path"] = str(output_path)
        scan["active_log_path"] = str(log_path)
        scan["active_results_signature"] = None
        scan["last_progress_monotonic"] = time.monotonic()
        scan["last_cpu_seconds"] = 0.0
        scan["last_log_signature"] = None
        scan["last_output_signature"] = None
        scan["tracked_processes"] = {}
        scan["cleanup_errors"] = []
        scan["log_scan_offset"] = 0
        scan["log_detection_tail"] = ""
        scan["log_text_tail"] = ""
        scan["inactivity_detected"] = False
        scan["active_grid_log_metrics"] = _empty_grid_log_metrics()
        scan["grid_log_line_buffer"] = ""
        scan["source_block_detected"] = False
        scan["active_cpu_seconds"] = 0.0
        scan["current_ram_bytes"] = 0
        _save_checkpoint(scan)
        _tracked_processes(scan)
        _update_resources(scan)
        _save_checkpoint(scan)
        return True
    return False


def start_grid_scan(
    cells,
    queries,
    cell_size_m,
    depth,
    target,
    filters,
    region_bounds,
    maximum_coverage=True,
    cell_timeout_seconds=SCAN_TIMEOUT_SECONDS,
):
    if not SCANNER.is_file():
        raise FileNotFoundError(f"Không tìm thấy scraper: {SCANNER.name}")
    cell_count = len(cells)
    if cell_count < 1:
        raise ValueError("Grid phải có ít nhất một ô.")
    if not queries:
        raise ValueError("Chọn ít nhất một từ khóa hoặc ngành hàng.")
    queries = list(dict.fromkeys(queries))

    run_dir = Path(tempfile.mkdtemp(prefix="merchant_grid_", dir=ROOT))
    queue = GridQueue(run_dir)
    try:
        (run_dir / "queries.txt").write_text(
            "\n".join(queries) + "\n", encoding="utf-8"
        )
        queue.initialize(cells)
    except (OSError, sqlite3.Error):
        shutil.rmtree(run_dir)
        raise

    scan = {
        "queue": queue,
        "cell_count": cell_count,
        "queries": queries,
        "cell_size_m": cell_size_m,
        "depth": depth,
        "target": None,
        "maximum_coverage": True,
        "grid_layout": make_grid(region_bounds, cell_size_m),
        "use_scan_history": True,
        "geo_filter_scope": "selected_region",
        "cell_timeout_seconds": cell_timeout_seconds,
        "idle_timeout_seconds": IDLE_TIMEOUT_SECONDS,
        "filters": filters,
        "region_bounds": region_bounds,
        "records": [],
        "record_batches": {},
        "valid_count": 0,
        "raw_fieldnames": [],
        "raw_count": 0,
        "spatial_excluded": 0,
        "grid_log_metrics": _empty_grid_log_metrics(),
        "active_grid_log_metrics": _empty_grid_log_metrics(),
        "grid_log_line_buffer": "",
        "failed_cells": 0,
        "access_errors": 0,
        "timeouts": 0,
        "log_entries": [],
        "status": "running",
        "error": "",
        "run_dir": str(run_dir),
        "run_config": {
            "depth": depth,
            "query_count": len(queries),
            "queries": queries,
            "cell_count": cell_count,
            "cell_size_m": cell_size_m,
            "concurrency": 1,
            "timeout_seconds": cell_timeout_seconds,
            "idle_timeout_seconds": IDLE_TIMEOUT_SECONDS,
            "maximum_coverage": True,
            "reuse_completed_queries": True,
        },
        "started": datetime.now().astimezone().isoformat(timespec="seconds"),
        "started_monotonic": time.monotonic(),
        "process": None,
        "process_identity": None,
        "active_cell_id": "",
        "active_output_path": "",
        "active_log_path": "",
        "active_cpu_seconds": 0.0,
        "completed_cpu_seconds": 0.0,
        "cpu_seconds": 0.0,
        "avg_cpu_percent": 0.0,
        "peak_ram_bytes": 0,
        "current_ram_bytes": 0,
        "tracked_processes": {},
        "cleanup_errors": [],
        "log_scan_offset": 0,
        "log_detection_tail": "",
        "log_text_tail": "",
        "source_block_detected": False,
        "last_progress_monotonic": 0.0,
        "last_cpu_seconds": 0.0,
        "last_log_signature": None,
        "last_output_signature": None,
        "active_results_signature": None,
        "ui_refresh_pending": False,
        "last_full_render_monotonic": time.monotonic(),
        "resource_manager": {
            "paused": False,
            "healthy_since": None,
            "available_bytes": None,
            "pause_threshold_bytes": None,
            "resume_threshold_bytes": None,
            "reason": "",
        },
    }
    try:
        (run_dir / "scan_config.json").write_text(
            json.dumps(scan["run_config"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _save_checkpoint(scan)
    except (OSError, sqlite3.Error):
        shutil.rmtree(run_dir)
        raise
    _launch_next_cell(scan)
    return scan


def _complete_grid_cell(scan, forced_status=None, error=""):
    process = scan["process"]
    cell = scan["queue"].get(scan["active_cell_id"])
    if cell is None:
        raise RuntimeError("Không tìm thấy cell đang hoạt động trong hàng đợi.")
    _update_resources(scan)
    scan["completed_cpu_seconds"] += scan["active_cpu_seconds"]
    scan["active_cpu_seconds"] = 0.0
    timeouts_before_log = scan["timeouts"]
    log_text = _scan_log(scan)
    _consume_grid_log_chunk(
        scan,
        "",
        cell["bounds"],
        scan.get("region_bounds"),
        flush=True,
    )
    cell["log_metrics"] = _normalize_grid_log_metrics(
        scan.get("active_grid_log_metrics", _empty_grid_log_metrics())
    )
    totals = _normalize_grid_log_metrics(
        scan.setdefault("grid_log_metrics", _empty_grid_log_metrics())
    )
    scan["grid_log_metrics"] = totals
    for name in totals:
        totals[name] += cell["log_metrics"][name]

    if not forced_status and (
        scan.get("inactivity_detected")
        or re.search(INACTIVITY_EXIT_PATTERN, log_text, re.IGNORECASE)
    ):
        forced_status = "timeout"
        error = (
            "Gosom thoát do không có hoạt động job trong "
            f"{scan['idle_timeout_seconds']} giây."
        )

    if forced_status:
        cell["status"] = forced_status
        cell["error"] = error
        if forced_status not in {"stopped"}:
            scan["failed_cells"] += 1
        scan["queue"].save(cell)
        try:
            _collect_cell_results(scan, cell, allow_partial=True)
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            cell["error"] = f"{cell['error']} Partial CSV không đọc được: {exc}".strip()
        if forced_status == "timeout" and scan.get("use_scan_history"):
            try:
                _remember_cell(scan, cell, ScanHistory(ROOT / "scan_history.sqlite3"))
            except (OSError, sqlite3.Error) as exc:
                _record_scan_log(scan, cell, f"Không lưu được ID từ kết quả một phần: {exc}")
        circuit_open = _track_discovery_outcome(scan, cell)
        _save_cell_discovery_metrics(scan, cell)
        _record_scan_log(scan, cell, log_text)
        scan["queue"].save(cell)
        if forced_status == "timeout" and scan["timeouts"] == timeouts_before_log:
            scan["timeouts"] += 1
        cleanup_errors = scan.get("cleanup_errors", [])
        if cleanup_errors:
            cell["error"] = (
                f"{cell['error']} Lỗi dọn tiến trình: {'; '.join(cleanup_errors)}"
            ).strip()
        scan["process"] = None
        scan["process_identity"] = None
        scan["active_cell_id"] = ""
        if forced_status == "timeout":
            _continue_after_cell(scan, circuit_open)
        else:
            _finish_grid_scan(scan, forced_status, cell["error"])
        return

    if scan.get("source_block_detected") or any(
        re.search(pattern, log_text, re.IGNORECASE) for pattern in BLOCK_PATTERNS
    ):
        message = "Dừng do nguồn từ chối truy cập hoặc yêu cầu CAPTCHA."
        cell["status"] = "blocked"
        cell["error"] = message
        _track_discovery_outcome(scan, cell)
        scan["failed_cells"] += 1
        scan["queue"].save(cell)
        try:
            _collect_cell_results(scan, cell, allow_partial=True)
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            cell["error"] = f"{cell['error']} Partial CSV không đọc được: {exc}"
        _save_cell_discovery_metrics(scan, cell)
        _record_scan_log(scan, cell, log_text)
        scan["queue"].save(cell)
        scan["process"] = None
        scan["process_identity"] = None
        scan["active_cell_id"] = ""
        _finish_grid_scan(scan, "blocked", cell["error"])
        return

    try:
        if process.returncode == 0:
            _read_completed_scan_csv(scan["active_output_path"])
        _collect_cell_results(scan, cell)
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        cell = scan["queue"].get(cell["id"]) or cell
        cell["status"] = "failed"
        cell["error"] = f"CSV ô lỗi: {exc}"
        scan["failed_cells"] += 1
        try:
            _collect_cell_results(scan, cell, allow_partial=True)
        except (OSError, UnicodeError, csv.Error, ValueError):
            pass
    else:
        cell = scan["queue"].get(cell["id"]) or cell
        if process.returncode == 0:
            cell["status"] = "done"
        else:
            cell["status"] = "failed"
            cell["error"] = f"Scraper exit code {process.returncode}."
            scan["failed_cells"] += 1

    if scan.get("use_scan_history") and cell["status"] == "done":
        try:
            history = ScanHistory(ROOT / "scan_history.sqlite3")
            output_path = scan["active_output_path"]
            signature = history.signature(scan, cell, SCANNER)
            _remember_cell(scan, cell, history, (signature, output_path))
        except (OSError, sqlite3.Error, csv.Error, UnicodeError, ValueError) as exc:
            _record_scan_log(scan, cell, f"Không lưu được bộ nhớ truy vấn: {exc}")

    circuit_open = _track_discovery_outcome(scan, cell)
    _save_cell_discovery_metrics(scan, cell)
    _record_scan_log(scan, cell, log_text)
    scan["queue"].save(cell)
    scan["process"] = None
    scan["process_identity"] = None
    scan["active_cell_id"] = ""
    _continue_after_cell(scan, circuit_open)


@st.fragment(run_every=1)
def _render_scan_status():
    scan = st.session_state.get("grid_scan")
    if scan and scan["status"] == "running":
        scan["last_full_render_monotonic"] = time.monotonic()
        scan["ui_refresh_pending"] = False
    if not scan:
        return
    _upgrade_scan_grid_log_metrics(scan)
    if scan["status"] == "running":
        _update_resources(scan)
        if scan["process"] is None:
            status_before = scan["status"]
            launched = _launch_next_cell(scan)
            if launched or scan["status"] != status_before:
                st.rerun()
        else:
            log_text = _scan_log(scan)
            active_cell = scan["queue"].get(scan["active_cell_id"])
            if active_cell is None:
                raise RuntimeError("Không tìm thấy cell đang chạy trong hàng đợi.")
            elapsed = time.monotonic() - active_cell["started_monotonic"]
            blocked = scan.get("source_block_detected") or any(
                re.search(pattern, log_text, re.IGNORECASE)
                for pattern in BLOCK_PATTERNS
            )
            if blocked:
                _terminate_scan(scan)
                _complete_grid_cell(
                    scan,
                    "blocked",
                    "Dừng do nguồn từ chối truy cập hoặc yêu cầu CAPTCHA.",
                )
                st.rerun()
            if scan["process"].poll() is not None:
                _terminate_scan(scan)
                _complete_grid_cell(scan)
                st.rerun()
            if _refresh_active_results(scan):
                scan["ui_refresh_pending"] = True
            if _full_app_refresh_due(scan):
                st.rerun()
            cell_timeout = scan.get("cell_timeout_seconds")
            if cell_timeout is not None and elapsed >= cell_timeout:
                _terminate_scan(scan)
                _complete_grid_cell(
                    scan,
                    "timeout",
                    f"Ô hiện tại vượt giới hạn {cell_timeout // 60} phút.",
                )
                st.rerun()
            if _watchdog_is_idle(scan):
                _terminate_scan(scan)
                _complete_grid_cell(
                    scan,
                    "timeout",
                    "Watchdog dừng ô vì không có log, CSV hoặc hoạt động CPU "
                    f"trong {scan['idle_timeout_seconds'] // 60} phút.",
                )
                st.rerun()

    elapsed = _run_elapsed(scan)
    counts = scan["queue"].counts()
    total_cells = scan["cell_count"]
    done_cells = counts.get("done", 0)
    error_cells = sum(
        counts.get(cell_status, 0)
        for cell_status in ("failed", "timeout", "blocked")
    )
    remaining_cells = sum(
        counts.get(cell_status, 0)
        for cell_status in ("pending", "running", "stopped")
    )
    current = scan["active_cell_id"] or "—"
    st.progress(
        min((done_cells + error_cells) / max(total_cells, 1), 1.0),
        text=f"Đã xử lý {done_cells + error_cells:,}/{total_cells:,} cell",
    )
    progress_cols = st.columns(6)
    progress_cols[0].metric("Tổng số cell", total_cells)
    progress_cols[1].metric("Đã hoàn thành", done_cells)
    progress_cols[2].metric("Số cell lỗi", error_cells)
    progress_cols[3].metric("Còn lại", remaining_cells)
    progress_cols[4].metric("Merchant hợp lệ", scan.get("valid_count", 0))
    rate_label = "Merchant hợp lệ/phút"
    rate_count = scan.get("valid_count", 0)
    if scan.get("use_scan_history"):
        rate_label = "Merchant ID mới/phút"
        rate_count = _new_merchant_count(scan)
    progress_cols[5].metric(rate_label, round(rate_count * 60 / max(elapsed, 1), 2))
    duplicates = scan.get("duplicate_count", 0)
    in_region = scan.get("in_region_count", 0)
    st.caption(
        f"Tỷ lệ trùng trong vùng: {duplicates / max(in_region, 1):.1%} · "
        f"Truy vấn theo ô đã dùng lại: {scan.get('reused_query_count', 0):,}"
    )
    st.write(
        f"Trạng thái: **{scan['status']}** · Ô đang chạy: **{current}** "
        f"· Thời gian: **{elapsed:.1f}s** · "
        f"RAM đỉnh: **{scan['peak_ram_bytes'] / 1048576:.1f} MB** · "
        f"CPU scraper (% tổng công suất): **{scan['avg_cpu_percent']:.1f}%**"
    )
    resource_state = scan.get("resource_manager", {})
    if scan.get("runner_blocker") and scan["status"] == "running":
        st.warning(scan["runner_blocker"])
    elif resource_state.get("paused"):
        available_mb = resource_state.get("available_bytes", 0) / 1048576
        resume_mb = resource_state.get("resume_threshold_bytes", 0) / 1048576
        st.warning(
            f"{resource_state.get('reason', '')} RAM khả dụng {available_mb:.0f} MB, "
            f"CPU toàn máy {resource_state.get('cpu_percent', 0):.0f}%. "
            f"Tiếp tục sau 60 giây với RAM ≥ {resume_mb:.0f} MB "
            f"và CPU ≤ {AutoPerformanceManager.RESUME_CPU_PERCENT}%."
        )
    if scan["status"] == "running":
        if st.button("Dừng quét lưới", key="stop_grid_scan"):
            message = "Đã dừng theo yêu cầu người dùng."
            if scan["process"] is None:
                _finish_grid_scan(scan, "stopped", message)
            else:
                _terminate_scan(scan)
                _complete_grid_cell(scan, "stopped", message)
            st.rerun()
    if scan.get("error"):
        st.error(scan["error"])
    grid_totals = _normalize_grid_log_metrics(
        scan.get("grid_log_metrics", _empty_grid_log_metrics())
    )
    active_metrics = (
        _normalize_grid_log_metrics(
            scan.get("active_grid_log_metrics", _empty_grid_log_metrics())
        )
        if scan.get("active_cell_id") and scan["status"] == "running"
        else _empty_grid_log_metrics()
    )
    target_region_candidates = (
        grid_totals["target_region_kept"]
        + active_metrics["target_region_kept"]
    )
    cell_bbox_candidates = (
        grid_totals["cell_bbox_kept"] + active_metrics["cell_bbox_kept"]
    )
    st.caption(
        "Ứng viên log (job place thành công, có tọa độ): "
        f"{grid_totals['raw_candidates'] + active_metrics['raw_candidates']:,} · "
        "Trong vùng mục tiêu: "
        f"{grid_totals['target_region_kept'] + active_metrics['target_region_kept']:,} · "
        "Ngoài vùng mục tiêu: "
        f"{grid_totals['target_region_excluded'] + active_metrics['target_region_excluded']:,} · "
        "Trong vùng nhưng ngoài cell lập lịch: "
        f"{max(target_region_candidates - cell_bbox_candidates, 0):,} · "
        "Ngoài bbox ô (chẩn đoán, không loại): "
        f"{grid_totals['cell_bbox_excluded'] + active_metrics['cell_bbox_excluded']:,} · "
        "Trong bbox ô: "
        f"{grid_totals['cell_bbox_kept'] + active_metrics['cell_bbox_kept']:,} · "
        f"Hàng CSV thô: {scan['raw_count']:,} · "
        f"Trùng trong CSV: {scan.get('duplicate_count', 0):,} · "
        f"Merchant duy nhất trong vùng đã lưu: {scan.get('valid_count', 0):,} · "
        f"Ô lỗi: {scan['failed_cells']} · "
        f"Lỗi truy cập: {scan['access_errors']} · Timeout: {scan['timeouts']}."
    )
    live_tail = scan.get("log_text_tail", "") if scan.get("active_cell_id") else ""
    recent_log = _latest_log_text("\n".join([*scan.get("log_entries", []), live_tail]))
    st.caption("Nhật ký quét · 50 dòng gần nhất")
    if recent_log.strip():
        st.code(recent_log.rstrip(), language=None)
    else:
        st.caption("Đang chờ nhật ký từ Gosom.")


def _parse_custom_keywords(text):
    return [part.strip() for part in re.split(r"[\n;]+", text) if part.strip()]


def _grid_start_blockers(
    is_running, region_bounds, preview_cells, grid_error, queries
):
    blockers = []
    if is_running:
        blockers.append("Một lượt quét lưới đang chạy; hãy chờ hoặc dừng lượt đó.")
    if not region_bounds:
        blockers.append("Vẽ một hình chữ nhật trên bản đồ để chọn vùng quét.")
    if grid_error:
        blockers.append(f"Vùng lưới không hợp lệ: {grid_error}")
    elif region_bounds and not preview_cells:
        blockers.append("Không tạo được cell từ vùng đã chọn.")
    if not queries:
        blockers.append("Chọn ít nhất một ngành hàng hoặc nhập từ khóa.")
    return blockers


def _format_rate(rate):
    return f"{rate:.0%}"


def _format_mb(value):
    return None if value is None else round(value / 1048576, 1)


def _coverage_status_label(cell):
    if cell.get("coverage_status") == "verified":
        return "Đã xác minh độc lập"
    if cell.get("status") == "done":
        return "Chưa xác minh độ bao phủ"
    return "Chưa thể xác minh"


def _map_center(records, region_bounds=None):
    if region_bounds is not None:
        min_lat, min_lon, max_lat, max_lon = region_bounds
        return (min_lat + max_lat) / 2, (min_lon + max_lon) / 2
    points = []
    for record in records:
        latitude = _number(record, "latitude", float)
        longitude = _number(record, "longitude", float)
        if latitude is not None and longitude is not None:
            points.append((latitude, longitude))
    if points:
        return (
            sum(point[0] for point in points) / len(points),
            sum(point[1] for point in points) / len(points),
        )
    return 0.0, 0.0


def _verified_osm_match(osm, gosom_records):
    name = normalize(osm.get("name", ""))
    address = normalize(osm.get("address", ""))
    phones = {
        number[0] for value in str(osm.get("phone") or "").split(";")
        if (number := _normalize_phone(value))
    }
    if not name or not (address or phones):
        return False
    for record in gosom_records:
        point = _record_coordinates(record)
        if (not point or normalize(record.get("title", "")) != name
                or abs(point[0] - osm["latitude"]) > 0.00012
                or abs(point[1] - osm["longitude"]) > 0.00012):
            continue
        phone = _normalize_phone(record.get("phone"))
        if (phone and phone[0] in phones) or (address and normalize(record.get("address", "")) == address):
            return True
    return False


def _render_map(center, region_bounds, cells, records, drawing_enabled, *, focus=None, osm_rows=()):
    zoom = 14
    if focus:
        center, zoom = cell_search_view(focus["bounds"])
    map_view = folium.Map(
        location=center,
        zoom_start=zoom,
        control_scale=True,
        tiles="OpenStreetMap",
    )
    if region_bounds is not None:
        min_lat, min_lon, max_lat, max_lon = region_bounds
        folium.Rectangle(
            bounds=((min_lat, min_lon), (max_lat, max_lon)),
            color="#1f77b4",
            weight=2,
            fill=False,
            tooltip="Selected scan region",
        ).add_to(map_view)

    colors = {
        "pending": "#8c8c8c",
        "running": "#f0a202",
        "done": "#2ca25f",
        "failed": "#d62728",
        "timeout": "#ff7f0e",
        "blocked": "#6a3d9a",
        "stopped": "#636363",
    }
    visible_cells = [focus] if focus else itertools.islice(cells, MAX_MAP_CELLS)
    for cell in visible_cells:
        south, west, north, east = cell["bounds"]
        color = colors.get(cell["status"], colors["pending"])
        folium.Rectangle(
            bounds=((south, west), (north, east)),
            color=color,
            weight=1,
            fill=True,
            fill_color=color,
            fill_opacity=0.2,
            tooltip=(
                f"{cell['id']} · {cell['status']} · {_coverage_status_label(cell)} "
                f"· raw: {cell['raw_count']}"
            ),
        ).add_to(map_view)

    markers = MarkerCluster(name="Gosom").add_to(map_view)
    visible_records = records if focus else itertools.islice(records, MAX_MAP_MERCHANT_MARKERS)
    for record in visible_records:
        latitude = _number(record, "latitude", float)
        longitude = _number(record, "longitude", float)
        if latitude is None or longitude is None:
            continue
        title = html.escape(record.get("title", "") or "Merchant")
        folium.Marker(
            location=(latitude, longitude),
            tooltip=title,
            popup=folium.Popup(title, max_width=300),
        ).add_to(markers)

    if osm_rows:
        osm_layer = MarkerCluster(name="OpenStreetMap · ODbL").add_to(map_view)
        for row in osm_rows:
            if _verified_osm_match(row, records):
                continue
            name = html.escape(row.get("name") or row["category"])
            folium.Marker(
                location=(row["latitude"], row["longitude"]),
                tooltip=f"{name} · OpenStreetMap",
                icon=folium.Icon(color="green"),
            ).add_to(osm_layer)
        folium.LayerControl().add_to(map_view)

    options = {
        "polyline": False,
        "polygon": False,
        "circle": False,
        "marker": False,
        "circlemarker": False,
        "rectangle": drawing_enabled,
    }
    Draw(
        position="topleft",
        draw_options=options,
        edit_options={"edit": drawing_enabled, "remove": drawing_enabled},
    ).add_to(map_view)
    return st_folium(
        map_view,
        key=f"grid_map_{focus['id']}" if focus else "grid_map",
        height=570,
        width=None,
        use_container_width=True,
        returned_objects=("all_drawings", "last_active_drawing"),
    )


def _feature_from_map(map_data):
    if not isinstance(map_data, dict):
        return None
    feature = map_data.get("last_active_drawing")
    if isinstance(feature, str):
        feature = json.loads(feature)
    if feature:
        return feature
    drawings = map_data.get("all_drawings")
    if isinstance(drawings, str):
        drawings = json.loads(drawings)
    if isinstance(drawings, dict) and drawings.get("type") == "FeatureCollection":
        drawings = drawings.get("features", [])
    if isinstance(drawings, list) and drawings:
        return drawings[-1]
    return None


def _render_scanner():
    st.session_state.pop("export_bytes", None)
    st.title("Merchant Lead Scanner · Grid")
    st.caption("Local · Python 3.12 · Gosom · Leaflet/OpenStreetMap · không gọi API trả phí")

    scan = st.session_state.get("grid_scan")
    competing_pid = None if scan and scan["status"] == "running" else _running_gosom_pid()
    try:
        if scan and scan["status"] == "blocked":
            checkpoint_path = None
        elif scan and scan.get("run_dir"):
            checkpoint_path = Path(scan["run_dir"]) / "checkpoint.json"
        else:
            checkpoint_path = _find_resumable_checkpoint()
    except (OSError, sqlite3.Error, json.JSONDecodeError, TypeError) as exc:
        checkpoint_path = None
        st.warning(f"Không thể đọc checkpoint: {exc}")
    if not (scan and scan["status"] == "running") and checkpoint_path:
        if competing_pid is not None:
            st.warning(f"Không thể tiếp tục checkpoint khi Gosom đang chạy (PID {competing_pid}).")
        if st.button("Tiếp tục lượt quét đã lưu", key="resume_grid_scan",
                     disabled=RESEARCH_WORKER_LOCK.locked() or competing_pid is not None):
            try:
                resumed_scan = _load_grid_checkpoint(checkpoint_path)
            except (
                OSError,
                sqlite3.Error,
                ValueError,
                RuntimeError,
                json.JSONDecodeError,
            ) as exc:
                st.error(f"Không thể resume lượt quét: {exc}")
            else:
                st.session_state.grid_scan = resumed_scan
                st.session_state.selected_region = tuple(
                    resumed_scan["region_bounds"]
                )
                st.session_state.source_mode_v3 = "Quét theo lưới"
                st.session_state.disable_cell_timeout = (
                    resumed_scan["cell_timeout_seconds"] is None
                )
                st.session_state.grid_depth = resumed_scan["depth"]
                cell_size = resumed_scan["cell_size_m"]
                if cell_size in {200, 300, 500}:
                    st.session_state.grid_size_choice = f"{cell_size}m"
                else:
                    st.session_state.grid_size_choice = "Tùy chỉnh"
                    st.session_state.grid_custom_cell_size = cell_size
                st.rerun()
    is_running = bool(scan and scan["status"] == "running")
    source_mode = st.radio(
        "Nguồn dữ liệu",
        ("CSV hiện có", "Quét theo lưới"),
        index=0,
        key="source_mode_v3",
        horizontal=True,
        disabled=is_running,
    )

    try:
        existing_records = read_csv(CSV_SOURCE)
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        st.error(f"Không đọc được results.csv: {exc}")
        return

    fnb_categories = {normalize(item) for item in CATEGORY_OPTIONS}
    current_categories = sorted({
        CATEGORY_CANONICAL.get(normalize(category), category.strip())
        for record in existing_records
        if (category := str(record.get("category") or "").strip())
        and normalize_category(category) in fnb_categories
    })
    category_options = list(dict.fromkeys((*CATEGORY_OPTIONS, *current_categories)))
    categories = st.multiselect(
        "Từ khóa / ngành hàng",
        category_options,
        default=[item for item in ("Quán cà phê",) if item in category_options],
        disabled=is_running,
    )
    custom_text = st.text_area(
        "Từ khóa tùy chỉnh (mỗi dòng hoặc dấu ; là một từ khóa)",
        height=70,
        disabled=is_running,
    )
    custom_keywords = _parse_custom_keywords(custom_text)

    location_cols = st.columns(4)
    location_parts = [
        location_cols[0].text_input(
            "Thành phố", key="city", disabled=is_running
        ).strip(),
        location_cols[1].text_input("Quận", key="district", disabled=is_running).strip(),
        location_cols[2].text_input("Phường", key="ward", disabled=is_running).strip(),
        location_cols[3].text_input(
            "Tên đường", key="street", disabled=is_running
        ).strip(),
    ]

    maximum_coverage = True
    cell_timeout_seconds = SCAN_TIMEOUT_SECONDS
    target = None
    if source_mode == "Quét theo lưới":
        st.caption(
            "Maximum Coverage luôn bật: không giới hạn tổng Merchant/cell ở "
            "cấp ứng dụng và tiếp tục qua toàn bộ cell."
        )
        disable_cell_timeout = st.checkbox(
            "Tắt timeout 900 giây mỗi ô (watchdog không hoạt động vẫn áp dụng)",
            key="disable_cell_timeout",
            disabled=is_running,
        )
        if disable_cell_timeout:
            cell_timeout_seconds = None
        st.caption(
            f"Watchdog dừng cell không có tiến triển sau "
            f"{IDLE_TIMEOUT_SECONDS // 60} phút; concurrency vẫn bằng 1."
        )
    filter_cols = st.columns(2)
    require_phone = filter_cols[0].checkbox(
        "Danh sách BD cuối: chỉ lấy có số điện thoại",
        key="bd_require_phone_v3",
        disabled=is_running,
    )
    exclude_closed = filter_cols[1].checkbox(
        "Loại đã xác định đóng cửa",
        value=True,
        key="exclude_closed_v3",
        disabled=is_running,
    )
    st.info(
        "Thu thập không lọc rating, review, website hay quy mô. Điều kiện "
        "điện thoại chỉ áp dụng cho danh sách BD/Excel; Unknown được giữ lại."
    )

    cell_size_m = 200
    depth = 1
    if source_mode == "Quét theo lưới":
        size_label = st.selectbox(
            "Kích thước ô lưới",
            ("200m", "300m", "500m", "Tùy chỉnh"),
            index=0,
            key="grid_size_choice",
            disabled=is_running,
        )
        cell_size_m = (
            int(
                st.number_input(
                    "Kích thước tùy chỉnh (m)",
                    min_value=50,
                    max_value=5000,
                    value=200,
                    step=50,
                    key="grid_custom_cell_size",
                    disabled=is_running,
                )
            )
            if size_label == "Tùy chỉnh"
            else int(size_label[:-1])
        )
        depth = st.selectbox(
            "Độ sâu mỗi ô",
            (1, 2, 5, 10),
            index=0,
            key="grid_depth",
            disabled=is_running,
        )

    region_bounds = st.session_state.get("selected_region")
    preview_cells = []
    grid_error = ""
    if source_mode == "Quét theo lưới" and region_bounds is not None:
        try:
            preview_cells = make_grid(region_bounds, cell_size_m)
        except ValueError as exc:
            grid_error = str(exc)
            st.error(grid_error)

    if source_mode == "Quét theo lưới":
        st.caption(
            "Vẽ hình chữ nhật trên bản đồ. Ô chạy tuần tự (concurrency=1); "
            "vùng vẽ là phạm vi mục tiêu, còn mỗi ô chỉ là đơn vị lập lịch. "
            "Kết quả được lọc theo toàn bộ vùng đã chọn, không loại Merchant "
            "chỉ vì tọa độ nằm ngoài bbox của cell tìm kiếm."
        )
    matching_scan = bool(
        scan
        and scan.get("region_bounds") == region_bounds
        and scan.get("cell_size_m") == cell_size_m
    )
    if matching_scan:
        scan_cells = scan["queue"].page(MAX_MAP_CELLS)
        active_cell_id = scan.get("active_cell_id")
        if active_cell_id and all(
            cell["id"] != active_cell_id for cell in scan_cells
        ):
            active_cell = scan["queue"].get(active_cell_id)
            if active_cell:
                if len(scan_cells) == MAX_MAP_CELLS:
                    scan_cells[-1] = active_cell
                else:
                    scan_cells.append(active_cell)
    else:
        scan_cells = list(itertools.islice(preview_cells, MAX_MAP_CELLS))

    if source_mode == "CSV hiện có":
        records = existing_records
        source_label = "results.csv"
        scan_date = None
        raw_count = len(records)
        region_filter = None
        filter_categories = categories
        filter_custom = custom_keywords
        filter_locations = location_parts
    else:
        records = scan.get("records", []) if scan else []
        source_label = "Google Maps scraper · grid"
        scan_date = scan.get("started") if scan else None
        raw_count = scan.get("raw_count", 0) if scan else 0
        region_filter = scan.get("region_bounds") if scan else region_bounds
        filter_categories = []
        filter_custom = []
        filter_locations = []

    enrichment_queue = EnrichmentQueue(ENRICHMENT_DB)
    enrichment_queue.apply_results(records)
    started = time.perf_counter()
    discovery_leads, discovery_metrics = filter_records(
        records,
        categories=filter_categories,
        custom_keywords=filter_custom,
        location_parts=filter_locations,
        min_rating=0.0,
        min_reviews=0,
        require_phone=False,
        require_website=False,
        exclude_closed=exclude_closed,
        target=None,
        region_bounds=region_filter,
    )
    if require_phone:
        leads, metrics = filter_records(
            records,
            categories=filter_categories,
            custom_keywords=filter_custom,
            location_parts=filter_locations,
            min_rating=0.0,
            min_reviews=0,
            require_phone=True,
            require_website=False,
            exclude_closed=exclude_closed,
            target=None,
            region_bounds=region_filter,
        )
    else:
        leads, metrics = discovery_leads, discovery_metrics
    processing_seconds = time.perf_counter() - started
    metrics["raw"] = raw_count

    center_records = leads if leads else existing_records
    center = _map_center(center_records, region_bounds)
    focus = None
    osm_rows = []
    map_records = discovery_leads
    if matching_scan:
        focus_id = st.text_input("Cell xem chi tiết", placeholder="R001C001").strip().upper()
        if focus_id:
            focus = scan["queue"].get(focus_id)
            if focus is None:
                st.warning("Không tìm thấy cell trong lượt quét này.")
    if focus:
        map_records = [
            row for row in discovery_leads
            if (point := _record_coordinates(row)) and point_in_bounds(*point, focus["bounds"])
        ]
        st.caption(f"{focus['id']} · {len(map_records):,} Merchant Gosom trong ô")
        snapshot_path = Path(scan["run_dir"]) / f"{focus['id']}.overpass.json"
        fetch_osm = st.button("Đối chiếu cell với Overpass", disabled=is_running)
        try:
            snapshot = cell_snapshot(snapshot_path, focus["bounds"], scan["region_bounds"]) if fetch_osm else (
                json.loads(snapshot_path.read_text(encoding="utf-8")) if snapshot_path.is_file() else None
            )
            if snapshot:
                osm_rows = snapshot["merchants"]
                matches = sum(_verified_osm_match(row, map_records) for row in osm_rows)
                st.caption(
                    f"Overpass · {snapshot['raw']} ứng viên · {snapshot['inside_cell']} trong ô · "
                    f"{snapshot['outside_cell']} ngoài ô · {snapshot['outside_target']} ngoài vùng · "
                    f"{snapshot['duplicates']} trùng ID · "
                    f"{matches} khớp Gosom · {snapshot['elapsed_seconds']:.2f}s · "
                    f"{snapshot['osm_timestamp'] or '—'}"
                )
                st.markdown(
                    f"[{OSM_ATTRIBUTION['attribution']}]({OSM_ATTRIBUTION['license_url']}) · "
                    f"{OSM_ATTRIBUTION['license']}"
                )
                st.dataframe([
                    {"OSM ID": row["osm_id"], "Tên": row["name"], "Vĩ độ": row["latitude"],
                     "Kinh độ": row["longitude"], "Khớp Gosom": _verified_osm_match(row, map_records)}
                    for row in osm_rows
                ], hide_index=True)
        except (OSError, ValueError, KeyError) as exc:
            st.warning(f"Không đọc được dữ liệu Overpass: {exc}")
    elif len(map_records) > MAX_MAP_MERCHANT_MARKERS:
        st.caption(f"Bản đồ tổng quan hiển thị {MAX_MAP_MERCHANT_MARKERS:,}/{len(map_records):,} điểm.")
    map_data = _render_map(
        center,
        region_bounds if source_mode == "Quét theo lưới" else None,
        scan_cells if source_mode == "Quét theo lưới" else [],
        map_records,
        drawing_enabled=source_mode == "Quét theo lưới" and not is_running,
        focus=focus,
        osm_rows=osm_rows,
    )
    if source_mode == "Quét theo lưới" and not is_running:
        try:
            feature = _feature_from_map(map_data)
            if feature:
                new_bounds = bounds_from_feature(feature)
                if new_bounds != region_bounds:
                    st.session_state.selected_region = new_bounds
                    st.session_state.pop("grid_scan", None)
                    st.rerun()
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            st.error(f"Không đọc được vùng vẽ: {exc}")

    if source_mode == "Quét theo lưới":
        region_cols = st.columns(3)
        region_cols[0].metric("Grid cells", len(preview_cells))
        region_cols[1].metric("Từ khóa", len([*categories, *custom_keywords]))
        region_cols[2].metric("Hàng CSV đã ghi", raw_count)
        if region_bounds and LOCAL_OSM_INDEX.is_file():
            with st.expander("F&B từ chỉ mục OpenStreetMap"):
                if st.button("Tra cứu vùng chọn ngoại tuyến"):
                    try:
                        local_result = query_local_osm(LOCAL_OSM_INDEX, region_bounds)
                    except (OSError, sqlite3.Error, ValueError) as exc:
                        st.warning(str(exc))
                    else:
                        st.session_state["local_osm_result"] = (region_bounds, local_result)
                last_local = st.session_state.get("local_osm_result")
                if last_local and last_local[0] == region_bounds:
                    local_result = last_local[1]
                    st.caption(f"{len(local_result['merchants']):,} đối tượng OSM trong vùng.")
                    if not local_result["snapshot_contains_bbox"]:
                        st.info("Bản trích OSM hiện có chỉ bao phủ một phần hoặc nằm ngoài vùng chọn.")
                    st.markdown(f"[© OpenStreetMap contributors]({OSM_ATTRIBUTION['license_url']}) · ODbL")
                    st.caption("Ngày bản trích " + ", ".join(
                        item.get("osm_timestamp") or "không rõ" for item in local_result["sources"]
                    ))
                    st.dataframe(local_result["merchants"], hide_index=True)
        if region_bounds is None:
            st.warning("Vẽ một hình chữ nhật để tạo grid.")
        elif len(preview_cells) > MAX_MAP_CELLS:
            st.warning(
                f"Vùng có {len(preview_cells):,} cell. Bản đồ chỉ hiển thị tối đa "
                f"{MAX_MAP_CELLS} cell cùng lúc; có thể tiếp tục quét toàn vùng."
            )
        if region_bounds is not None and st.button(
            "Xóa vùng chọn", disabled=is_running, key="clear_region"
        ):
            st.session_state.pop("selected_region", None)
            st.session_state.pop("grid_scan", None)
            st.rerun()

        query_location = [] if source_mode == "Quét theo lưới" else location_parts
        queries = build_queries([*categories, *custom_keywords], query_location)
        if source_mode == "Quét theo lưới" and any(location_parts):
            st.info(
                "Grid dùng vùng vẽ làm phạm vi địa lý; địa danh nhập dạng text "
                "không được nối vào query để tránh xung đột với vùng chọn."
            )
        start_blockers = _grid_start_blockers(
            is_running, region_bounds, preview_cells, grid_error, queries
        )
        if RESEARCH_WORKER_LOCK.locked():
            start_blockers.append("Deep Search đang chạy.")
        if competing_pid is not None:
            start_blockers.append(f"Gosom đang chạy trong lượt khác (PID {competing_pid}).")
        if start_blockers:
            st.warning(
                "Không thể bắt đầu quét lưới:\n- "
                + "\n- ".join(start_blockers)
            )
        if st.button(
            "Bắt đầu quét lưới",
            type="primary",
            disabled=bool(start_blockers),
        ):
            try:
                filters = _collection_filters()
                started_scan = start_grid_scan(
                    preview_cells,
                    queries,
                    cell_size_m,
                    depth,
                    target,
                    filters,
                    region_bounds,
                    maximum_coverage=maximum_coverage,
                    cell_timeout_seconds=cell_timeout_seconds,
                )
                st.session_state.grid_scan = started_scan
                if started_scan["status"] == "complete":
                    st.rerun()
                elif started_scan.get("process") is None:
                    if started_scan.get("runner_blocker"):
                        st.warning(started_scan["runner_blocker"])
                    elif started_scan.get("resource_manager", {}).get("paused"):
                        st.info(
                            "Hàng đợi đã lưu; Auto Performance Manager đang chờ "
                            "CPU và RAM ổn định trước khi khởi chạy cell đầu tiên."
                        )
                    else:
                        st.error(
                            started_scan.get("error")
                            or "Không khởi chạy được tiến trình scraper."
                        )
                else:
                    st.rerun()
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                st.error(f"Không khởi động được grid scan: {exc}")
        if queries:
            st.caption("Queries:")
            st.code("\n".join(queries))
        _render_scan_status()
        if scan:
            page_size = 100
            page_count = max(
                1, (scan["cell_count"] + page_size - 1) // page_size
            )
            page_number = st.selectbox(
                "Trang trạng thái cell",
                range(1, page_count + 1),
                format_func=lambda value: (
                    f"Trang {value} · cell "
                    f"{(value - 1) * page_size + 1:,}–"
                    f"{min(value * page_size, scan['cell_count']):,}"
                ),
                key="grid_status_page",
            )
            status_cells = scan["queue"].page(
                page_size, (page_number - 1) * page_size
            )
            active_cell_id = scan.get("active_cell_id")
            if active_cell_id and all(
                cell["id"] != active_cell_id for cell in status_cells
            ):
                active_cell = scan["queue"].get(active_cell_id)
                if active_cell:
                    status_cells.append(active_cell)
            status_rows = []
            for cell in status_cells:
                if (
                    cell["id"] == active_cell_id
                    and scan["status"] == "running"
                ):
                    log_metrics = scan.get(
                        "active_grid_log_metrics", _empty_grid_log_metrics()
                    )
                else:
                    log_metrics = cell.get("log_metrics")
                log_metrics = _normalize_grid_log_metrics(log_metrics or {})
                discovery = cell.get("discovery_metrics", {})
                status_rows.append({
                    "Ô": cell["id"],
                    "Trạng thái": cell["status"],
                    "Độ bao phủ": _coverage_status_label(cell),
                    "Lần thử": cell.get("attempt", 0),
                    "Ứng viên log": log_metrics["raw_candidates"],
                    "Ngoài bbox ô (chẩn đoán)": log_metrics[
                        "cell_bbox_excluded"
                    ],
                    "Trong bbox ô": log_metrics["cell_bbox_kept"],
                    "Trong vùng mục tiêu": log_metrics[
                        "target_region_kept"
                    ],
                    "Trong vùng nhưng ngoài cell": max(
                        log_metrics["target_region_kept"]
                        - log_metrics["cell_bbox_kept"],
                        0,
                    ),
                    "Ngoài vùng mục tiêu": log_metrics[
                        "target_region_excluded"
                    ],
                    "Hàng CSV": cell["raw_count"],
                    "CSV trong ô": discovery.get("inside_cell"),
                    "CSV ngoài ô": discovery.get("outside_cell"),
                    "CSV ngoài vùng": discovery.get("outside_target"),
                    "Trùng trong vùng": discovery.get("duplicates"),
                    "Merchant mới": discovery.get("unique_new"),
                    "Nguồn": discovery.get("source", "Gosom"),
                    "Lỗi": cell["error"],
                    "Thời gian (s)": round(cell["elapsed_seconds"], 1),
                    "CPU (s)": round(cell["cpu_seconds"], 1),
                    "RAM hệ thống trước (MB)": _format_mb(
                        cell["system_ram_before_bytes"]
                    ),
                    "RAM hệ thống đỉnh (MB)": _format_mb(
                        cell["system_ram_peak_bytes"]
                    ),
                    "RAM hệ thống sau (MB)": _format_mb(
                        cell["system_ram_after_bytes"]
                    ),
                    "RAM scraper đỉnh (MB)": _format_mb(
                        cell["scanner_ram_peak_bytes"]
                    ),
                    "RAM scraper sau (MB)": _format_mb(
                        cell["scanner_ram_after_bytes"]
                    ),
                    "Exit code": cell["exit_code"],
                    "Log kỹ thuật": cell["log_tail"],
                })
            st.caption(
                f"Hiển thị {len(status_cells)} cell; trạng thái đầy đủ được lưu trong checkpoint."
            )
            st.dataframe(status_rows, width="stretch", hide_index=True)

    _render_enrichment_panel(discovery_leads, is_running)

    st.subheader("Merchant preview")
    metric_cols = st.columns(6)
    metric_cols[0].metric(
        "Hàng CSV đã ghi" if source_mode == "Quét theo lưới" else "Kết quả thô",
        metrics["raw"],
    )
    metric_cols[1].metric("Ngoài vùng mục tiêu", metrics["spatial_excluded"])
    metric_cols[2].metric(
        "Trùng đã loại", discovery_metrics["duplicates"]
    )
    metric_cols[3].metric("Merchant duy nhất trong vùng", len(discovery_leads))
    metric_cols[4].metric(
        "Merchant có điện thoại",
        sum(bool(str(record.get("phone") or "").strip()) for record in discovery_leads),
    )
    metric_cols[5].metric("Unknown", discovery_metrics["unknown_kept"])
    coverage_cols = st.columns(4)
    coverage_cols[0].metric(
        "Có điện thoại", _format_rate(discovery_metrics["phone_rate"])
    )
    coverage_cols[1].metric("Có rating", _format_rate(discovery_metrics["rating_rate"]))
    coverage_cols[2].metric("Có review", _format_rate(discovery_metrics["review_rate"]))
    coverage_cols[3].metric("Thời gian lọc", f"{processing_seconds:.3f}s")
    total_discovery = len(discovery_leads)
    enrichment_coverage = [
        {
            "Trường": label,
            "Có dữ liệu": sum(
                any(
                    bool(str(record.get(field) or "").strip())
                    for field in fields
                )
                for record in discovery_leads
            ),
            "Tổng": total_discovery,
            "Đầy đủ": _format_rate(
                sum(
                    any(
                        bool(str(record.get(field) or "").strip())
                        for field in fields
                    )
                    for record in discovery_leads
                )
                / total_discovery
                if total_discovery
                else 0
            ),
        }
        for label, fields in ENRICHMENT_COVERAGE_FIELDS
    ]
    with st.expander("Độ đầy đủ dữ liệu theo trường", expanded=False):
        st.dataframe(
            enrichment_coverage, width="stretch", hide_index=True
        )
    if discovery_metrics["unknown_kept"]:
        st.warning(
            f"{discovery_metrics['unknown_kept']} lead có trạng thái Unknown; "
            "không suy đoán trạng thái kinh doanh."
        )
    if metrics["target_limited"]:
        st.caption(f"Đã giới hạn {metrics['target_limited']} lead vượt mục tiêu.")
    if metrics["excluded_reasons"]:
        with st.expander("Lý do loại dữ liệu"):
            reason_rows = [
                {"Lý do": reason, "Số lượng": count}
                for reason, count in sorted(
                    metrics["excluded_reasons"].items(),
                    key=lambda item: (-item[1], item[0]),
                )
            ]
            st.dataframe(reason_rows, width="stretch", hide_index=True)
            if metrics["excluded_samples"]:
                st.caption("Tối đa 100 ví dụ từ dữ liệu đã xử lý.")
                st.dataframe(
                    metrics["excluded_samples"],
                    width="stretch",
                    hide_index=True,
                )

    preview = [
        {
            "STT": index + 1,
            "Tên doanh nghiệp": record.get("title", ""),
            "Danh mục": record.get("category", ""),
            "Địa chỉ": record.get("address", ""),
            "Điện thoại": record.get("phone", ""),
            "Website": record.get("website", ""),
            "Rating": record.get("review_rating", ""),
            "Review": record.get("review_count", ""),
            "Trạng thái gốc": record.get("status", ""),
            "Phân loại lead": classify_lead(record),
            "Grid cell": record.get("_geo_cell") or record.get("_grid_cell", ""),
        }
        for index, record in enumerate(leads)
    ]
    if preview:
        st.dataframe(preview, width="stretch", hide_index=True)
    else:
        st.info("Chưa có merchant thỏa điều kiện để preview hoặc xuất.")

    export_mode = st.selectbox(
        "Danh sách xuất Excel",
        (
            "Toàn bộ Merchant",
            "Merchant có điện thoại",
            "Merchant có Zalo",
            "Thiếu thông tin cần khảo sát",
        ),
        key="merchant_export_mode",
    )
    export_records = _select_export_records(discovery_leads, export_mode)
    st.caption(f"Danh sách xuất hiện có {len(export_records):,} Merchant.")
    if export_records and st.button(
        "Xuất Excel 26 cột + Verification", type="primary"
    ):
        try:
            workbook_bytes = build_workbook(
                export_records, source_label, scan_date
            )
            OUTPUT.write_bytes(workbook_bytes)
            st.session_state.export_bytes = workbook_bytes
            st.success(f"Đã lưu {OUTPUT.name} trong thư mục dự án.")
        except (OSError, ValueError, KeyError) as exc:
            st.error(f"Không thể tạo Excel: {exc}")
    if st.session_state.get("export_bytes"):
        st.download_button(
            f"Tải {OUTPUT.name}",
            data=st.session_state.export_bytes,
            file_name=OUTPUT.name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            on_click="ignore",
        )


def main():
    st.set_page_config(page_title="Merchant Lead Scanner", layout="wide")
    discovery, research = st.tabs(("Discovery", "Deep Search"))
    with discovery:
        _render_scanner()
    with research:
        render_deep_search(
            ENRICHMENT_DB,
            st.session_state.get("grid_scan"),
            lambda: _read_scan_csv(ROOT / "grid_scan_latest.csv")[0],
            build_workbook,
        )


if __name__ == "__main__":
    main()
