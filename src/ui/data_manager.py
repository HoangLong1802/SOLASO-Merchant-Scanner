"""Read-only session catalogue and links to existing operator controls."""

import json
import os
from pathlib import Path

import streamlit as st

from grid_scan import GridQueue


def read_metadata(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def render_data_manager(paths):
    st.subheader("Quản lý dữ liệu")
    sessions = sorted(paths.session_checkpoints(), key=lambda path: path.stat().st_mtime, reverse=True)
    if not sessions:
        st.info("Chưa có phiên quét.")
        return
    selected = st.selectbox("Phiên quét dữ liệu", sessions, format_func=lambda path: path.parent.name)
    folder = selected.parent
    checkpoint = read_metadata(selected)
    report = read_metadata(folder / "recovery_manifest.json")
    queue = GridQueue(folder)
    counts = queue.counts() if queue.path.is_file() else {}
    location = checkpoint.get("location") or {}
    title = location.get("name") or location.get("label") if isinstance(location, dict) else str(location)
    st.caption(f"{title or 'Khu vực tùy chọn'} · {checkpoint.get('started') or 'Chưa rõ ngày'}")
    dispositions = report.get("dispositions", {})
    columns = st.columns(4)
    columns[0].metric("Dòng thô đã đối soát", report.get("raw_rows", "—"))
    imported = sum(dispositions.get(key, 0) for key in ("new", "updated", "duplicate"))
    columns[1].metric("Dòng có sự kiện SQLite", imported if report else "—")
    columns[2].metric("Mục cần khôi phục", report.get("recovery_pending", "—"))
    columns[3].metric("Ô đã hoàn tất", counts.get("done", "—"))
    failed = sum(dispositions.get(key, 0) for key in ("parse_error", "invalid", "validation_review", "database_pending"))
    if report:
        st.caption(f"Dòng lỗi hoặc chờ ghi SQLite: {failed}")
    st.write(f"Checkpoint {checkpoint.get('status', 'chưa rõ')} · "
             f"Đối soát {report.get('status', 'chưa thực hiện')} · "
             f"Xuất Excel {report.get('exported_rows', '—')}")
    st.code(str(folder), language=None)
    archive = paths.configuration().get("legacy_archive", {}).get(folder.name)
    if archive:
        st.caption(f"Bản lưu: {paths.inside(archive['path'])}")
    if os.name == "nt" and st.button("Mở thư mục phiên"):
        try:
            os.startfile(folder)
        except OSError as exc:
            st.error(str(exc))
    if st.button("Chọn checkpoint để tiếp tục", disabled=checkpoint.get("status") == "blocked"):
        st.session_state["recovery_resume_checkpoint"] = str(selected)
        st.info("Mở Discovery và chọn tiếp tục phiên đã lưu.")
    if st.button("Chọn phiên để thử lại mục lỗi"):
        st.session_state["recovery_session_preferred"] = folder.name
        st.info("Mở tab Khôi phục và chọn mục cần xử lý.")
    export = folder / "verified_merchants.xlsx"
    if report.get("exported_rows") is not None and export.is_file():
        st.download_button("Tải Excel của phiên", export.read_bytes, export.name, on_click="ignore",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    if report:
        st.download_button("Tải báo cáo đối soát", lambda: (folder / "recovery_manifest.json").read_bytes(),
                           "recovery_manifest.json", mime="application/json", on_click="ignore")
    html_report = folder / "bao_cao_phien.html"
    if html_report.is_file():
        st.download_button("Tải báo cáo phiên (HTML)", html_report.read_bytes,
                           html_report.name, mime="text/html", on_click="ignore")
    with st.expander("Đường dẫn dữ liệu"):
        st.code("\n".join(f"{name}: {paths.resolve_database(name)}"
                          for name in ("merchants", "enrichment", "history")), language=None)
