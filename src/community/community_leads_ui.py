"""Community Lead Intelligence and its persistent recovery console."""

import csv
import io
import sqlite3
from pathlib import Path
from zipfile import BadZipFile

import streamlit as st
from openpyxl.utils.exceptions import InvalidFileException

from community_research import PURPOSE, ROLES
from community_research_ui import outreach_workbook
from src.community.community_leads import CommunityLeads, FIELDS, KINDS, import_rows

ERRORS = (ValueError, OSError, sqlite3.Error, BadZipFile, InvalidFileException, csv.Error)
METRICS = (
    "Nguồn cộng đồng đang theo dõi", "Cơ hội doanh nghiệp đã ghi nhận", "Lead đã tiếp nhận",
    "Chủ đã xác minh", "Quản lý đã xác minh", "Số công việc đã xác minh", "Lead trùng",
    "Đủ điều kiện liên hệ BD", "Lead lỗi", "Đang chờ xử lý",
)


def queue_panel(database, master, *, key):
    section = st.expander("Hàng đợi Community Lead Intelligence", key=key, on_change="rerun")
    if not section.open:
        return
    with section:
        store = CommunityLeads(database)
        if message := st.session_state.pop(f"{key}_notice", None):
            st.success(message)
        rows = store.jobs()
        st.dataframe(rows, hide_index=True, alt="Hàng đợi lead và trạng thái khôi phục")
        if failures := store.import_errors():
            st.caption("Tệp bị từ chối cần sửa và tải lại. Nhật ký chỉ lưu tên tệp và lỗi.")
            st.dataframe(failures, hide_index=True, alt="Lịch sử lỗi đọc tệp")
        if rows:
            job = st.selectbox("Chi tiết lead", [row["id"] for row in rows], key=f"{key}_job")
            payload, attempts, phones = store.details(job)
            st.write({field: payload[field] for field in (
                "business_name", "branch_address", "facebook_id", "source_url", "evidence", "permission_reference"
            ) if payload.get(field)})
            if attempts:
                st.dataframe(attempts, hide_index=True, alt="Lịch sử xử lý lead")
            if phones:
                st.dataframe(phones, hide_index=True, alt="Lịch sử xác minh kênh điện thoại")
        if st.button("Thử lại lead lỗi", key=f"{key}_retry"):
            try:
                st.session_state[f"{key}_notice"] = f"Đã thử lại {store.process(master, retry=True)} lead."
                st.rerun()
            except ERRORS as exc:
                st.error(str(exc))
        if st.button("Xử lý lead đang chờ", key=f"{key}_process"):
            try:
                st.session_state[f"{key}_notice"] = f"Đã xử lý {store.process(master)} lead."
                st.rerun()
            except ERRORS as exc:
                st.error(str(exc))


def render_community_leads(database, master, build_workbook):
    section = st.expander("Community Lead Intelligence · Facebook và nguồn được phép",
                          key="community_leads", on_change="rerun")
    if not section.open or master is None:
        return
    with section:
        store = CommunityLeads(database)
        metrics = store.metrics()
        for start in (0, 5):
            for column, label, value in zip(st.columns(5), METRICS[start:start + 5], metrics[start:start + 5]):
                column.metric(label, value)
        if note := st.session_state.pop("community_leads_notice", None):
            st.success(note)
        manage, intake, verify = st.tabs(("Nguồn", "Tiếp nhận lead", "Xác minh và xuất"))
        with manage:
            source_management(store)
        sources = {row["id"]: row for row in store.sources() if row["enabled"]}
        with intake:
            if sources:
                ident = st.selectbox("Nguồn tiếp nhận lead", list(sources),
                                     format_func=lambda key: sources[key]["name"])
                intake_forms(store, sources[ident])
            else:
                st.info("Thêm nguồn trong tab Nguồn trước khi tiếp nhận.")
        with verify:
            phone_review(store)
            st.caption("Xác minh vai trò và quyền liên hệ trong mục Nguồn cộng đồng và xác minh người quyết định.")
            st.download_button("Xuất lead đủ điều kiện BD", lambda: outreach_workbook(store, None, build_workbook),
                               "Community_BD_Contacts.xlsx", on_click="ignore",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        queue_panel(database, master, key="community_leads_intake_queue")


def source_management(store):
    with st.form("community_lead_source"):
        name = st.text_input("Tên cộng đồng hoặc nguồn")
        kind = st.selectbox("Loại nguồn", list(KINDS), format_func=KINDS.__getitem__)
        url = st.text_input("URL HTTPS của nguồn")
        reference = st.text_input("Mã hồ sơ quyền sử dụng nguồn")
        object_id = st.text_input("ID Page hoặc form Meta được cấp quyền")
        if st.form_submit_button("Lưu nguồn"):
            try:
                store.add_source(name, kind, url, reference, object_id)
                notify("Đã lưu nguồn.")
            except ERRORS as exc:
                st.error(str(exc))
    rows = store.sources()
    if rows:
        st.dataframe([{key: row[key] for key in ("name", "kind", "url", "enabled", "cooldown", "error")}
                      for row in rows], hide_index=True, alt="Nguồn và trạng thái Meta")
        sources = {row["id"]: row for row in rows}
        ident = st.selectbox("Nguồn cần bật hoặc tạm dừng", list(sources),
                             format_func=lambda ident: sources[ident]["name"])
        if st.button("Tạm dừng nguồn" if sources[ident]["enabled"] else "Bật lại nguồn"):
            store.set_enabled(ident, not sources[ident]["enabled"])
            notify("Đã cập nhật trạng thái nguồn.")


def intake_forms(store, source):
    ident = source["id"]
    if source["kind"].startswith("meta_"):
        if st.button("Đọc trang dữ liệu Meta được cấp quyền"):
            try:
                result = store.meta(ident)
                if isinstance(result, list):
                    st.session_state["community_lead_meta_links"] = (ident, result)
                else:
                    notify(f"Đã thêm {result} lead từ form Meta vào hàng đợi.")
            except ERRORS as exc:
                st.error(str(exc))
        links_id, links = st.session_state.get("community_lead_meta_links", (None, []))
        if links_id == ident and links:
            st.dataframe(links, hide_index=True, alt="URL bài viết từ Meta Page được cấp quyền")
    st.download_button("Tải mẫu CSV lead", (",".join(FIELDS) + "\r\n").encode("utf-8-sig"),
                       "Community_Lead_Template.csv", on_click="ignore")
    with st.form(f"community_lead_import_{ident}"):
        upload = st.file_uploader("CSV hoặc Excel từ nguồn được phép", type=["csv", "xlsx"])
        authorized = st.checkbox("Tôi có quyền lưu dữ liệu, gồm các mã định danh và kênh công việc đã cung cấp.")
        if st.form_submit_button("Đưa tệp vào hàng đợi"):
            try:
                if upload is None:
                    raise ValueError("Chọn tệp CSV hoặc Excel.")
                rows = import_rows(upload.getvalue(), Path(upload.name).suffix)
                notify(f"Đã thêm {store.stage(ident, rows, authorized=authorized)} lead mới.")
            except ERRORS as exc:
                if upload is not None and authorized and not isinstance(exc, sqlite3.Error):
                    store.record_import_error(ident, Path(upload.name).name, str(exc))
                st.error(str(exc))
    with st.form(f"community_lead_manual_{ident}"):
        business = st.text_input("Tên doanh nghiệp")
        address = st.text_input("Địa chỉ chi nhánh")
        scope = st.selectbox("Phạm vi", ["branch", "brand"], format_func={"branch": "Chi nhánh", "brand": "Thương hiệu"}.__getitem__)
        name = st.text_input("Tên người liên hệ đã cung cấp hoặc công bố")
        role = st.selectbox("Vai trò khai báo", list(ROLES), index=list(ROLES).index("store"), format_func=ROLES.__getitem__)
        channel = st.text_input("Số điện thoại hoặc email công việc")
        purpose = st.selectbox("Mục đích sử dụng", list(PURPOSE), format_func=PURPOSE.__getitem__)
        facebook_id = st.text_input("Facebook ID đã được cung cấp hợp lệ")
        url = st.text_input("URL bằng chứng doanh nghiệp")
        evidence = st.text_area("Nội dung bằng chứng hoặc thông tin đăng ký")
        reference = st.text_input("Mã chứng từ đồng ý của lead")
        authorized = st.checkbox("Đã đối chiếu quyền lưu và mục đích sử dụng.")
        if st.form_submit_button("Ghi nhận lead hoặc đăng ký"):
            try:
                row = dict(business_name=business, branch_address=address, scope=scope, name=name, role=role,
                           channel=channel, purpose=purpose, facebook_id=facebook_id, source_url=url,
                           evidence=evidence, permission_reference=reference)
                notify(f"Đã thêm {store.stage(ident, [row], authorized=authorized)} lead mới.")
            except ERRORS as exc:
                st.error(str(exc))


def phone_review(store):
    rows = {row["id"]: row for row in store.rows() if row["channel"] and "@" not in row["channel"]}
    if not rows:
        return
    with st.form("community_lead_phone"):
        ident = st.selectbox("Số công việc cần kiểm chứng", list(rows),
                             format_func=lambda ident: f"{rows[ident]['channel']} · hồ sơ #{ident}")
        reviewer = st.text_input("Người kiểm chứng")
        evidence = st.text_area("Bằng chứng xác nhận số này là kênh công việc")
        verified = st.selectbox("Kết quả kiểm chứng", [True, False],
                                format_func={True: "Xác nhận số công việc", False: "Thu hồi xác nhận"}.__getitem__)
        if st.form_submit_button("Lưu kiểm chứng số"):
            try:
                store.verify_phone(ident, reviewer=reviewer, evidence=evidence, verified=verified)
                notify("Đã lưu kiểm chứng số công việc.")
            except ERRORS as exc:
                st.error(str(exc))


def notify(message):
    st.session_state["community_leads_notice"] = message
    st.rerun()
