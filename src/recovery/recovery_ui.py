"""Recovery Center controls for persisted Discovery sessions."""

import hashlib
import io
import json
import os
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

import streamlit as st

from adaptive_grid import polygon
from grid_scan import GridQueue
from recovery import RAW_NAME, REPORTS, RecoverySession, atomic_bytes, inspect_raw
from scripts.maintenance.project_paths import ProjectPaths
from scan_resources import SourceLease

ACTIONS = {
    "selected": "Thử lại mục đã chọn", "scan": "Đặt lịch thử lại ô lỗi",
    "parse": "Đọc lại tệp gốc", "database": "Thử lại ghi SQLite",
    "export": "Thử lại xuất Excel", "all": "Thử lại tất cả mục đủ điều kiện",
}


def execute_recovery(folder, master, selected, action, export_session, workers):
    checkpoint = folder / "checkpoint.json"
    queue = GridQueue(folder)
    lease = SourceLease(folder / "scheduler.lock")
    try:
        payload = json.loads(checkpoint.read_text(encoding="utf-8"))
        if workers(folder, queue, payload):
            raise RuntimeError("Phiên này vẫn có Gosom đang ghi kết quả.")
        ledger = RecoverySession(folder)
        bounds = tuple(payload["region_bounds"])
        shape = polygon(payload["region_geometry"]) if payload.get("region_geometry") else None

        def retry_item(item):
            stage = item["stage"]
            if stage in {"scan", "query"}:
                if not queue.retry_failed_cell(item["cell_id"]):
                    raise ValueError("Ô chưa đủ điều kiện retry, đang chạy, hoàn tất hoặc bị nguồn chặn.")
                payload["recovery_only_cells"] = list(dict.fromkeys([
                    *payload.get("recovery_only_cells", []), item["cell_id"],
                ]))
                atomic_bytes(checkpoint, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
                ledger.invalidate_export()
            elif stage == "export":
                if item["error_type"] == "master_export":
                    paths = ProjectPaths()
                    master.export(paths.resolve_database("enrichment"))
                else:
                    export_session(ledger, master)
            elif stage in {"parse", "validate", "database"}:
                ledger.reconcile(item["raw_path"], master, bounds, shape,
                                 retry=stage == "database", retry_line=item["source_line"])
                if ledger.items_state(item["id"]) != "recovered":
                    raise ValueError("Dòng vẫn cần kiểm tra từ nguồn gốc.")
            else:
                raise ValueError("Mục thiếu thông tin chờ khảo sát, không tự động ghi đè.")

        eligible = [item for item in ledger.items() if item["status"] in {"pending", "recovering"}
                    and item["stage"] != "enrichment" and (
                        action == "all" or (action == "selected" and item["id"] in selected)
                        or item["stage"] == action or (action == "scan" and item["stage"] == "query")
                    )]
        processed = 0
        for item in eligible[:10]:
            processed += bool(ledger.retry(item, retry_item, complete=item["stage"] not in {"scan", "query"}))
        if action == "export" and not eligible and not any(
            item["stage"] == "export" and item["status"] != "recovered" for item in ledger.items()
        ) and not ledger.paused():
            try:
                export_session(ledger, master)
                processed += 1
            except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
                ledger.issue("export", type(exc).__name__, str(exc), path=str(folder / "verified_merchants.xlsx"))
        ledger.snapshots(queue, payload["status"])
        return processed
    finally:
        lease.close()


def report_zip(ledger, queue, status):
    ledger.snapshots(queue, status)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in (*[f"{key}.csv" for key in REPORTS], "retry_queue.csv",
                     "recovered_records.csv", "recovery_manifest.json", "bao_cao_phien.html"):
            archive.write(ledger.folder / name, arcname=name)
    return data.getvalue()


def render_recovery(root, master, export_session, workers):
    st.subheader("Trung tâm khôi phục")
    day = st.date_input("Ngày của checkpoint", value=None)
    location = st.text_input("Lọc theo địa điểm")
    candidates = {}
    paths = sorted(ProjectPaths(root).session_checkpoints(), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths:
        if day and datetime.fromtimestamp(path.stat().st_mtime).date() != day:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        label = str(payload.get("location") or "")
        if location.casefold() not in label.casefold():
            continue
        candidates[path.parent.name] = (path.parent, payload)
    if not candidates:
        st.info("Không tìm thấy phiên phù hợp.")
        return
    options = tuple(candidates)
    preferred = st.session_state.pop("recovery_session_preferred", None)
    session = st.selectbox("Phiên quét", options,
                           index=options.index(preferred) if preferred in options else 0)
    folder, payload = candidates[session]
    if os.name == "nt" and st.button("Mở thư mục dữ liệu và khôi phục"):
        os.startfile(folder)
    queue = GridQueue(folder)
    if not queue.path.is_file():
        st.warning("Checkpoint chưa có hàng đợi SQLite. Tiếp tục từ Discovery để chuyển đổi.")
        return
    ledger = RecoverySession(folder) if (folder / "recovery.sqlite3").is_file() else None
    manifest = ledger.manifest(queue, payload["status"]) if ledger else None
    if manifest:
        st.write(f"Trạng thái {manifest['status']} · Mục cần khôi phục {manifest['recovery_pending']} · "
                 f"Dòng chưa đối soát {manifest['unaccounted_rows']}")
        st.json({key: value for key, value in manifest.items() if key != "sources"}, expanded=False)
    else:
        st.caption("Phiên này chưa có sổ đối soát SQLite.")
    if raw_files := sorted(path for path in folder.glob("R*.csv") if RAW_NAME.fullmatch(path.name)):
        raw = st.selectbox("Tệp nguồn cần đối soát", raw_files, format_func=lambda path: path.name)
        st.code(str(raw), language=None)
        st.download_button("Tải tệp nguồn gốc", raw.read_bytes, raw.name,
                           mime="text/csv", on_click="ignore")
        bounds = tuple(payload["region_bounds"])
        shape = polygon(payload["region_geometry"]) if payload.get("region_geometry") else None
        if st.button("Đối soát chỉ đọc"):
            try:
                digest_before = _checksum(raw)
                _, rows = inspect_raw(raw, master, folder.name, bounds, shape)
                if digest_before != _checksum(raw):
                    raise ValueError("Tệp đang thay đổi. Hãy đợi Gosom ghi xong.")
                groups = {}
                for row in rows:
                    groups[row["outcome"]] = groups.get(row["outcome"], 0) + 1
                st.session_state["recovery_raw_audit"] = (str(raw), digest_before, groups)
            except (OSError, sqlite3.Error, ValueError) as exc:
                st.error(str(exc))
        audit = st.session_state.get("recovery_raw_audit")
        if audit and audit[0] == str(raw):
            st.json(audit[2])
            if st.button("Đăng ký mục cần khôi phục từ tệp đã đối soát"):
                try:
                    lease = SourceLease(folder / "scheduler.lock")
                    try:
                        if workers(folder, queue, payload) or _checksum(raw) != audit[1]:
                            raise ValueError("Phiên còn worker hoặc nguồn đã thay đổi.")
                        ledger = RecoverySession(folder)
                        ledger.reconcile(raw, master, bounds, shape, metadata={
                            "keywords": payload.get("queries", []), "target_bounds": bounds,
                            "registration": "historical_read_only_audit",
                        })
                        ledger.snapshots(queue, payload["status"])
                    finally:
                        lease.close()
                    st.success("Đã đăng ký nguồn. Dữ liệu merchant chưa được nhập lại.")
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    st.error(str(exc))
    if ledger is None:
        return
    items = ledger.items()
    stages = sorted({item["stage"] for item in items})
    statuses = sorted({item["status"] for item in items})
    error_types = sorted({item["error_type"] for item in items})
    filters = st.columns(3)
    stage = filters[0].selectbox("Công đoạn", ("", *stages), format_func=lambda value: value or "Tất cả")
    status = filters[1].selectbox("Trạng thái", ("", *statuses), format_func=lambda value: value or "Tất cả")
    error = filters[2].selectbox("Loại lỗi", ("", *error_types), format_func=lambda value: value or "Tất cả")
    shown = {row["id"]: row for row in items if (not stage or row["stage"] == stage)
             and (not status or row["status"] == status) and (not error or row["error_type"] == error)}
    if shown:
        st.dataframe(list(shown.values()), hide_index=True, alt="Công đoạn lỗi và lịch thử lại của từng mục")
    chosen = st.multiselect("Mục khôi phục", tuple(shown),
                            format_func=lambda key: f"{shown[key]['cell_id']} · {shown[key]['stage']} · {shown[key]['source_line'] or '—'}")
    if len(chosen) == 1:
        st.dataframe(ledger.history(chosen[0]), hide_index=True, alt="Lịch sử xử lý của mục đã chọn")
    action = st.selectbox("Thao tác", tuple(ACTIONS), format_func=ACTIONS.__getitem__)
    if st.button("Thực hiện khôi phục", disabled=action == "selected" and not chosen):
        try:
            count = execute_recovery(folder, master, set(chosen), action, export_session, workers)
            st.success(f"Đã xử lý hoặc đặt lịch {count} mục đủ điều kiện.")
            if count and any(row["status"] == "scheduled" for row in ledger.items()):
                st.session_state["recovery_resume_checkpoint"] = str(folder / "checkpoint.json")
                st.caption("Mở Discovery và chọn tiếp tục để chạy các ô đã đặt lịch.")
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            st.error(str(exc))
    pause, resume = st.columns(2)
    if pause.button("Tạm dừng khôi phục"):
        ledger.pause(True)
    if resume.button("Tiếp tục khôi phục"):
        ledger.pause(False)
    failures = folder / "failed_records.csv"
    if failures.is_file():
        st.download_button("Tải dòng lỗi (CSV)", failures.read_bytes, failures.name,
                           mime="text/csv", on_click="ignore")
    st.download_button("Tải báo cáo khôi phục ZIP", lambda: report_zip(ledger, queue, payload["status"]),
                       f"{session}_recovery.zip", mime="application/zip", on_click="ignore")


def _checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
