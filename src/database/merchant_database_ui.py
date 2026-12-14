"""Local database controls and portable import/export."""

import csv
import hashlib
import io
import json
import sqlite3
from pathlib import Path

import streamlit as st
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from convert import HEADERS, SOURCE_FIELDS
from location_geometry import polygon
from merchant_research import ResearchQueue
from merchant_research_ui import excel_records
from merchant_store import FIELDS, MASTER_FIELDS


def imported_records(data, filename):
    aliases = SOURCE_FIELDS | {"Loại SĐT": "phone_type", "Link Zalo": "zalo", "Facebook": "facebook",
                               "Tên merchant": "title", "name": "title", "email": "emails"}
    if filename.casefold().endswith(".xlsx"):
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            tab = workbook["Leads"] if "Leads" in workbook.sheetnames else workbook.active
            rows = tab.values
            headers = tuple(next(rows, ()))
            if tab.title == "Leads" and headers == HEADERS:
                yield from excel_records(io.BytesIO(data))
            else:
                fields = _import_fields(headers, aliases)
                for row in rows:
                    yield {field: value for field, value in zip(fields, row) if field in FIELDS}
        finally:
            workbook.close()
        return
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    headers = reader.fieldnames or []
    fields = dict(zip(headers, _import_fields(headers, aliases)))
    for row in reader:
        if None in row:
            raise ValueError(f"CSV có hàng thừa cột tại dòng {reader.line_num}.")
        yield {fields[key]: value for key, value in row.items() if fields[key] in FIELDS}


def _import_fields(headers, aliases):
    names = {str(key).strip().casefold(): value for key, value in aliases.items()}
    fields = [names.get(str(key).strip().casefold(), str(key).strip().casefold()) for key in headers]
    supported = [field for field in fields if field in FIELDS]
    if "title" not in supported:
        raise ValueError("Tệp cần cột title, name hoặc tên theo mẫu Axio.")
    if len(supported) != len(set(supported)):
        raise ValueError("Tệp có các cột nguồn ánh xạ trùng.")
    return fields


def render_local_database(store, research_db, scan, build_workbook):
    st.subheader("Cơ sở dữ liệu merchant")
    run_id = None
    if scan and scan.get("run_dir"):
        run_id = Path(scan["run_dir"]).name
    if scan and scan.get("master_error"):
        st.warning(f"Một số lần ghi đang chờ thử lại: {scan['master_error']}")
    try:
        store.sync_research(research_db)
    except sqlite3.Error as exc:
        st.warning(f"Chưa đồng bộ được Deep Search: {exc}")
    totals = store.summary(run_id)
    counts, _, research_logs = ResearchQueue(research_db).dashboard()
    labels = [
        ("Merchant duy nhất", totals["total"]), ("Mới trong lượt quét", totals["new"]),
        ("Lượt ghi trùng", totals["duplicates"]), ("Merchant cập nhật", totals["updated"]),
        ("Có điện thoại", totals["phones"]), ("Zalo đã xác minh", totals["zalo"]),
        ("Deep Search hoàn tất", totals["completed"]),
        ("Deep Search chờ xử lý", counts.get("pending", 0) + counts.get("running", 0)),
    ]
    for offset in (0, 4):
        for col, (label, value) in zip(st.columns(4), labels[offset:offset + 4]):
            col.metric(label, f"{value:,}")
    wal = store.path.with_name(store.path.name + "-wal")
    try:
        wal_size = wal.stat().st_size
    except FileNotFoundError:
        wal_size = 0
    size = store.path.stat().st_size + wal_size
    st.caption(f"SQLite {size / 2**20:.2f} MiB · Cập nhật gần nhất {totals['latest'] or '—'}")

    with st.expander("Nhập CSV/Excel và sao lưu"):
        upload = st.file_uploader("CSV UTF-8 hoặc Excel", type=["csv", "xlsx"], key="master_import")
        if st.button("Nhập dữ liệu", disabled=upload is None):
            try:
                content = upload.getvalue()
                batch = "import:" + hashlib.sha256(content).hexdigest()
                results = store.ingest(imported_records(content, upload.name), source="Local import", batch=batch)
                st.session_state.master_import_notice = ", ".join(
                    f"{results[key]} {label}" for key, label in [
                        ("new", "mới"), ("updated", "cập nhật"), ("duplicate", "trùng"),
                        ("replayed", "đã nhập"), ("review", "cần xem lại"), ("skipped", "bỏ qua")])
                st.rerun()
            except (ValueError, OSError, sqlite3.Error, csv.Error, InvalidFileException, KeyError, StopIteration) as exc:
                st.error(f"Không nhập được tệp: {exc}")
        if notice := st.session_state.pop("master_import_notice", None):
            st.success(notice)
        if st.button("Tạo bản sao lưu SQLite"):
            try:
                st.success(store.backup(research_db, Path(research_db).with_name("scan_history.sqlite3")).name)
            except (OSError, sqlite3.Error) as exc:
                st.error(f"Không sao lưu được: {exc}")
        if st.button("Tạo CSV đầy đủ trong thư mục data"):
            try:
                store.export(research_db)
                st.success("Đã tạo bốn tệp CSV trong data.")
            except (OSError, sqlite3.Error) as exc:
                st.error(f"Không xuất được CSV: {exc}")

    c1, c2 = st.columns(2)
    search = c1.text_input("Tìm theo tên, địa chỉ hoặc số điện thoại", key="master_query")
    region = c2.text_input("Tên vùng từ lịch sử quét", key="master_region")
    c1, c2 = st.columns(2)
    since = c1.date_input("Ngày phát hiện từ", value=None, key="master_since")
    until = c2.date_input("Ngày phát hiện đến", value=None, key="master_until")
    filter_mode = st.selectbox("Danh sách", ("Tất cả", "Mới trong lượt quét", "Có điện thoại",
                                            "Zalo đã xác minh", "Deep Search hoàn tất"), key="master_mode")
    selected = st.session_state.get("selected_geometry")
    spatial = st.checkbox("Giới hạn theo đa giác đang chọn", disabled=not selected, key="master_polygon")
    page = int(st.number_input("Trang", min_value=1, step=1, key="master_page"))
    filters = dict(search=search, region=region, since=since.isoformat() if since else "",
                   until=until.isoformat() if until else "", phone=filter_mode == "Có điện thoại",
                   zalo=filter_mode == "Zalo đã xác minh", completed=filter_mode == "Deep Search hoàn tất",
                   run_id=(run_id or "__no_current_scan__") if filter_mode == "Mới trong lượt quét" else None,
                   geometry=polygon(selected) if spatial and selected else None)
    records = list(store.records(**filters, limit=50, offset=(page - 1) * 50))
    columns = ("title", "address", "phone", "website", "research_status", "first_seen", "last_updated")
    st.dataframe([{key: record.get(key) for key in columns} for record in records], hide_index=True)
    c1, c2 = st.columns(2)
    if c1.button("Chuẩn bị CSV theo bộ lọc"):
        data = io.StringIO(newline="")
        writer = csv.DictWriter(data, MASTER_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(store.records(**filters))
        st.session_state.master_csv = data.getvalue().encode("utf-8-sig")
    if c2.button("Chuẩn bị Excel Axio 26 cột"):
        st.session_state.master_xlsx = build_workbook(list(store.records(**filters)), "Local Database", None)
    if data := st.session_state.get("master_csv"):
        c1.download_button("Tải CSV", data, "merchants_filtered.csv", "text/csv", on_click="ignore")
    if data := st.session_state.get("master_xlsx"):
        c2.download_button("Tải Excel", data, "merchants_axio.xlsx", on_click="ignore")
    with st.expander("Lịch sử quét và Deep Search"):
        st.dataframe(list(store.scan_history(limit=50)), hide_index=True)
        st.dataframe([{"unix_time": at, "message": message} for at, message in research_logs], hide_index=True)
    with st.expander("Thông tin xung đột cần xem lại"):
        with store.connect() as db:
            conflicts = db.execute("""SELECT m.payload, c.field,c.existing,c.incoming,c.source,c.observed
                FROM conflicts c JOIN merchants m ON m.id=c.merchant_id ORDER BY c.observed DESC LIMIT 50""")
            st.dataframe([{"merchant": json.loads(row["payload"]).get("title"),
                           **{key: row[key] for key in row.keys() if key != "payload"}} for row in conflicts],
                         hide_index=True)
