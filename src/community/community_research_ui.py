"""Community intake and permission-filtered BD export."""

import io
import sqlite3

import streamlit as st
from openpyxl import load_workbook

from community_research import COLUMNS, ORIGINS, PURPOSE, ROLES, CommunityContacts, csv_contacts
from excel_format import format_export_workbook

LEVELS = {
    "U": "Chưa xác minh", "S": "Xác nhận trực tiếp", "A": "Chủ / quản lý công bố",
    "B": "Đầu mối hợp tác chính thức", "C": "Vai trò công bố, chưa đủ kênh BD", "D": "Liên hệ cửa hàng",
}
PERMISSIONS = {"unknown": "Chưa rõ", "granted": "Được phép", "denied": "Từ chối", "revoked": "Đã thu hồi"}
SCOPES = {"branch": "Chi nhánh", "brand": "Thương hiệu"}
OUTREACH_FIELDS = ("merchant_id", "branch_id", "name", "role", "scope", "channel",
                   "purpose", "authority", "level", "permission", "verified_at", "source_urls")


def outreach_workbook(store, merchant_id, build_workbook):
    rows = store.rows(merchant_id, outreach=True)
    workbook = load_workbook(io.BytesIO(build_workbook([], "Community Intelligence", None)))
    contacts = workbook.create_sheet("Decision_Maker_Contacts")
    verification = workbook["Verification"]
    verification.delete_rows(1, verification.max_row)
    fields = ("id", "merchant_id", "branch_id", "reviewer", "verified_at", "review_evidence",
              "permission", "approval_reference", "source_urls")
    for sheet, columns in ((contacts, OUTREACH_FIELDS), (verification, fields)):
        sheet.append(columns)
        for row in rows:
            sheet.append([row.get(field) for field in columns])
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    format_export_workbook(workbook)
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def render_community_research(database, master, build_workbook):
    section = st.expander("Nguồn cộng đồng và xác minh người quyết định", key="community_panel",
                          on_change="rerun")
    if not section.open:
        return
    with section:
        if master is None:
            st.info("Cần Local Database để đối chiếu đúng doanh nghiệp và chi nhánh.")
            return
        search = st.text_input("Tên doanh nghiệp cần đối chiếu", key="community_merchant_search")
        if len(search.strip()) < 2:
            return
        records = {str(record["_master_id"]): record for record in master.records(search=search, limit=30)}
        if not records:
            st.info("Chưa tìm thấy doanh nghiệp phù hợp trong kho.")
            return
        merchant_id = st.selectbox("Doanh nghiệp hoặc chi nhánh", list(records), format_func=lambda key:
                                   f"{records[key]['title']} · {records[key].get('address') or 'Chưa có địa chỉ'}")
        merchant = records[merchant_id]
        store = CommunityContacts(database)
        with st.form("community_intake"):
            st.write("Tiếp nhận thông tin cộng đồng")
            scope = st.selectbox("Phạm vi", list(SCOPES), format_func=SCOPES.__getitem__)
            origin = st.selectbox("Nguồn tiếp nhận", list(ORIGINS), index=1, format_func=ORIGINS.__getitem__)
            name = st.text_input("Tên người liên hệ công bố hoặc đã xác nhận")
            role = st.selectbox("Vai trò", list(ROLES), format_func=ROLES.__getitem__)
            channel = st.text_input("Điện thoại hoặc email công việc")
            purpose = st.selectbox("Mục đích công bố", list(PURPOSE), format_func=PURPOSE.__getitem__)
            source_url = st.text_input("URL nguồn công khai")
            evidence = st.text_area("Bằng chứng về doanh nghiệp, vai trò và mục đích")
            reference = st.text_input("Mã hồ sơ đồng ý hoặc quyền cung cấp dữ liệu")
            allowed = st.checkbox("Tôi xác nhận đây là dữ liệu doanh nghiệp được phép lưu và đã đối chiếu hồ sơ đã chọn.")
            if st.form_submit_button("Lưu thông tin cộng đồng"):
                try:
                    added, refs = store.submit(merchant, [dict(
                        business_name=merchant.get("title"), branch_address=merchant.get("address") if scope == "branch" else "",
                        scope=scope, origin=origin, name=name, role=role, channel=channel, purpose=purpose,
                        source_url=source_url, evidence=evidence, permission_reference=reference
                    )], business_channels_only=allowed)
                    st.success(f"Đã thêm {added} liên hệ và {refs} nguồn bằng chứng.")
                except (ValueError, sqlite3.Error) as exc:
                    st.error(str(exc))
        st.download_button("Tải CSV mẫu", (",".join(COLUMNS) + "\r\n").encode("utf-8-sig"),
                           "community_contacts.csv", on_click="ignore")
        with st.form("community_import"):
            upload = st.file_uploader("CSV được phép nhập cho hồ sơ đang chọn", type="csv")
            permission = st.checkbox("Tôi có quyền lưu dữ liệu và tệp không chứa kênh liên hệ cá nhân.")
            if st.form_submit_button("Nhập CSV"):
                try:
                    if upload is None:
                        raise ValueError("Chọn tệp CSV.")
                    added, refs = store.submit(merchant, csv_contacts(upload.getvalue()), business_channels_only=permission)
                    st.success(f"Đã thêm {added} liên hệ và {refs} nguồn bằng chứng.")
                except (ValueError, sqlite3.Error) as exc:
                    st.error(str(exc))
        rows = {item["id"]: item for item in store.rows(merchant_id)}
        if not rows:
            return
        contact_id = st.selectbox("Liên hệ cần xác minh", list(rows), format_func=lambda ident:
                                  f"{rows[ident]['name'] or 'Chưa nêu tên'} · {ROLES[rows[ident]['role']]} · "
                                  f"{rows[ident]['channel'] or 'Chưa có kênh'}")
        row = rows[contact_id]
        history = store.history(contact_id)
        st.caption(f"{LEVELS[row['level']]} · Quyền liên hệ: {PERMISSIONS[row['permission']]}")
        for records_, label in ((history["sources"], "Nguồn và bằng chứng đã tiếp nhận"),
                                (history["reviews"], "Lịch sử xác minh và thay đổi quyền liên hệ")):
            if records_:
                st.dataframe(records_, hide_index=True, alt=label)
        with st.form(f"community_review_{contact_id}"):
            level = st.selectbox("Mức xác minh", list(LEVELS), index=list(LEVELS).index(row["level"]),
                                 format_func=LEVELS.__getitem__)
            permission = st.selectbox("Quyền liên hệ", list(PERMISSIONS), index=list(PERMISSIONS).index(row["permission"]),
                                      format_func=PERMISSIONS.__getitem__)
            reviewer = st.text_input("Người xác minh")
            authority = st.text_input("Phạm vi thẩm quyền được chứng minh")
            evidence = st.text_area("Căn cứ cho mức xác minh")
            reference = st.text_input("Mã chứng từ cho phép liên hệ")
            confirmed = st.checkbox("Đã xác nhận trực tiếp với người có thẩm quyền")
            if st.form_submit_button("Lưu xác minh và quyền liên hệ"):
                try:
                    store.review(contact_id, level, permission, reviewer, evidence, reference,
                                 direct_confirmed=confirmed, authority=authority, expected_review=row["revision"])
                    st.rerun()
                except (ValueError, sqlite3.Error) as exc:
                    st.error(str(exc))
        st.download_button("Tải danh sách BD có quyền liên hệ",
                           lambda: outreach_workbook(store, merchant_id, build_workbook),
                           "Decision_Maker_Contacts.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           on_click="ignore")
