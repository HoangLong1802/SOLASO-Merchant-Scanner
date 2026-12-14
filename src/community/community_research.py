"""Authorized community intake and decision-maker reviews in research SQLite."""

import csv
import io
import re
import sqlite3
from contextlib import nullcontext
from urllib.parse import parse_qsl, urlsplit

from enrichment_queue import _connect
from merchant_research import EXCLUDED_CONTACT, business_phone, clean_url, normalize, now_iso

ROLES = {
    "founder": "Nhà sáng lập", "legal_representative": "Đại diện pháp luật",
    "owner": "Chủ doanh nghiệp", "manager": "Quản lý được ủy quyền",
    "partnership": "Đầu mối hợp tác", "store": "Liên hệ cửa hàng", "recruitment": "Tuyển dụng",
}
ORIGINS = {
    "authorized_import": "Nhập dữ liệu được phép", "public_reference": "Nguồn doanh nghiệp công khai",
    "opt_in": "Doanh nghiệp đăng ký đồng ý", "partner": "Đối tác cung cấp có phép",
}
PURPOSE = {"business": "Công việc", "partnership": "Hợp tác", "store": "Cửa hàng", "recruitment": "Tuyển dụng"}
COLUMNS = ("business_name", "branch_address", "scope", "name", "role", "channel", "purpose",
           "origin", "source_url", "evidence", "permission_reference")


def csv_contacts(blob):
    if len(blob) > 1024 * 1024:
        raise ValueError("Tệp CSV vượt 1 MB.")
    reader = csv.DictReader(io.StringIO(blob.decode("utf-8-sig")))
    if not set(COLUMNS) <= set(reader.fieldnames or []):
        raise ValueError("CSV cần đúng các cột của tệp mẫu.")
    rows = []
    for row in reader:
        if len(rows) == 500 or None in row or any(row[column] is None for column in COLUMNS):
            raise ValueError("CSV không hợp lệ hoặc vượt 500 dòng.")
        rows.append({column: row[column] for column in COLUMNS})
    return rows


class CommunityContacts:
    def __init__(self, path):
        self.path = path
        with _connect(path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS community_contacts (
                    id INTEGER PRIMARY KEY, merchant_id TEXT NOT NULL, branch_id TEXT NOT NULL,
                    name TEXT NOT NULL, name_key TEXT NOT NULL, role TEXT NOT NULL, scope TEXT NOT NULL,
                    channel TEXT NOT NULL, purpose TEXT NOT NULL, authority TEXT NOT NULL DEFAULT 'unconfirmed',
                    level TEXT NOT NULL DEFAULT 'U', permission TEXT NOT NULL DEFAULT 'unknown',
                    verified_at TEXT, UNIQUE(merchant_id, branch_id, name_key, role, channel, purpose)
                );
                CREATE TABLE IF NOT EXISTS community_evidence (
                    contact_id INTEGER, origin TEXT, source_url TEXT, evidence TEXT, permission_reference TEXT,
                    created TEXT NOT NULL, PRIMARY KEY(contact_id, origin, source_url, evidence, permission_reference)
                );
                CREATE TABLE IF NOT EXISTS community_reviews (
                    id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL, reviewer TEXT NOT NULL,
                    level TEXT NOT NULL, authority TEXT NOT NULL, permission TEXT NOT NULL,
                    evidence TEXT NOT NULL, permission_reference TEXT NOT NULL, created TEXT NOT NULL
                );
            """)

    def submit(self, merchant, rows, *, business_channels_only, connection=None, contact_ids=None):
        if not business_channels_only:
            raise ValueError("Cần xác nhận dữ liệu chỉ gồm kênh liên hệ công việc được phép lưu.")
        merchant_id = str(merchant.get("_master_id") or "")
        if not merchant_id:
            raise ValueError("Cần chọn doanh nghiệp đã có trong Local Database.")
        inserted = attached = 0
        with (_connect(self.path) if connection is None else nullcontext(connection)) as db:
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            for raw in rows:
                row = {key: str(raw.get(key) or "").strip() for key in COLUMNS}
                scope, role, purpose, origin = (row[key] for key in ("scope", "role", "purpose", "origin"))
                supplied_name, merchant_name = normalize(row["business_name"]), normalize(merchant.get("title"))
                if not supplied_name or supplied_name != merchant_name:
                    raise ValueError("Tên doanh nghiệp không khớp hồ sơ đã chọn.")
                expected = normalize(merchant.get("address"))
                if scope not in {"brand", "branch"} or (
                    scope == "branch" and (not expected or normalize(row["branch_address"]) != expected)
                ) or (scope == "brand" and row["branch_address"]):
                    raise ValueError("Địa chỉ phải khớp chi nhánh. Với cấp thương hiệu, để trống địa chỉ.")
                if role not in ROLES or purpose not in PURPOSE or origin not in ORIGINS:
                    raise ValueError("Vai trò, mục đích hoặc loại nguồn không hợp lệ.")
                url = clean_url(row["source_url"])
                parts = urlsplit(url)
                if row["source_url"] and (not url or "." not in (parts.hostname or "")
                        or re.search(r"/(?:groups|people|profile\.php|login)(?:/|$)", parts.path, re.I)
                        or any(key.casefold() in {"access_token", "token", "auth", "session", "password", "signature"}
                               for key, _ in parse_qsl(parts.query))):
                    raise ValueError("Chỉ nhận URL HTTPS dẫn đến nguồn doanh nghiệp công khai.")
                evidence, reference = row["evidence"], row["permission_reference"]
                if not evidence or (origin == "public_reference" and not url) or (
                    origin != "public_reference" and not reference
                ):
                    raise ValueError("Cần bằng chứng và URL công khai hoặc mã hồ sơ cho phép.")
                channel = row["channel"]
                if channel and (purpose == "recruitment" or role == "recruitment" or EXCLUDED_CONTACT.search(evidence)):
                    raise ValueError("Liên hệ tuyển dụng hoặc cá nhân không được tiếp nhận làm kênh BD.")
                if channel:
                    phone = business_phone(channel)
                    if phone:
                        channel = phone[0]
                    elif re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", channel):
                        channel = channel.lower()
                    else:
                        raise ValueError("Kênh liên hệ phải là một điện thoại hoặc email công việc.")
                branch_id = merchant_id if scope == "branch" else ""
                identity = (merchant_id, branch_id, normalize(row["name"]), role, channel, purpose)
                cursor = db.execute("""INSERT OR IGNORE INTO community_contacts
                    (merchant_id,branch_id,name_key,role,channel,purpose,name,scope) VALUES (?,?,?,?,?,?,?,?)""",
                    (*identity, row["name"][:150], scope))
                inserted += cursor.rowcount
                contact_id = db.execute("""SELECT id FROM community_contacts WHERE
                    merchant_id=? AND branch_id=? AND name_key=? AND role=? AND channel=? AND purpose=?""",
                    identity).fetchone()[0]
                if contact_ids is not None:
                    contact_ids.append(contact_id)
                cursor = db.execute("INSERT OR IGNORE INTO community_evidence VALUES (?,?,?,?,?,?)",
                                    (contact_id, origin, url, evidence[:600], reference[:300], now_iso()))
                attached += cursor.rowcount
        return inserted, attached

    def review(self, contact_id, level, permission, reviewer, evidence, permission_reference="", *,
               direct_confirmed=False, authority="", expected_review=None):
        reviewer, evidence, permission_reference = [str(x or "").strip() for x in
                                                     (reviewer, evidence, permission_reference)]
        if (level not in {"S", "A", "B", "C", "D", "U"} or permission not in
                {"unknown", "granted", "denied", "revoked"} or not reviewer or not evidence
                or (permission == "granted" and not permission_reference)):
            raise ValueError("Cần mức xác minh, người duyệt và chứng cứ riêng khi cho phép liên hệ.")
        if not authority and level in {"S", "A", "B"}:
            raise ValueError("Cần mô tả phạm vi thẩm quyền được chứng minh.")
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT role,channel,purpose FROM community_contacts WHERE id=?", (contact_id,)).fetchone()
            if row is None:
                raise ValueError("Liên hệ không tồn tại.")
            revision = db.execute("SELECT max(id) FROM community_reviews WHERE contact_id=?", (contact_id,)).fetchone()[0]
            if revision != expected_review:
                raise ValueError("Liên hệ đã được duyệt ở phiên khác. Hãy tải lại.")
            role, channel, purpose = row
            direct_role = role in {"owner", "manager", "partnership"} and bool(channel)
            if level == "S" and not (direct_role and direct_confirmed):
                raise ValueError("Mức S cần xác nhận trực tiếp đúng người có thẩm quyền và đúng kênh.")
            if level == "A" and not (role in {"owner", "manager"} and channel and db.execute(
                "SELECT 1 FROM community_evidence WHERE contact_id=? AND source_url<>''", (contact_id,)
            ).fetchone()):
                raise ValueError("Mức A cần nguồn công khai nêu rõ liên hệ công việc của chủ hoặc quản lý.")
            if level == "B" and not (role == "partnership" and purpose == "partnership" and channel):
                raise ValueError("Mức B cần kênh hợp tác chính thức.")
            if level == "D" and role != "store":
                raise ValueError("Mức D dành cho liên hệ chung của cửa hàng.")
            if level in {"S", "A", "B"} and (purpose not in {"business", "partnership"}
                                               or EXCLUDED_CONTACT.search(evidence)):
                raise ValueError("Bằng chứng phải nêu mục đích công việc hoặc hợp tác.")
            stamp = now_iso()
            authority = str(authority or "unconfirmed").strip()[:300]
            db.execute("""INSERT INTO community_reviews
                (contact_id,reviewer,level,authority,permission,evidence,permission_reference,created)
                VALUES (?,?,?,?,?,?,?,?)""",
                (contact_id, reviewer[:150], level, authority, permission, evidence[:600], permission_reference[:300], stamp))
            db.execute("""UPDATE community_contacts SET level=?,permission=?,authority=?,verified_at=?
                WHERE id=?""", (level, permission, authority, stamp if level != "U" else None, contact_id))

    def rows(self, merchant_id=None, *, outreach=False):
        where = ["c.merchant_id=?"] if merchant_id is not None else []
        if outreach:
            where += ["c.level IN ('S','A','B')", "c.permission='granted'", "c.channel!=''",
                      "c.purpose IN ('business','partnership')"]
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            if outreach and db.execute("SELECT 1 FROM sqlite_master WHERE name='community_lead_jobs'").fetchone():
                where.append("""(c.channel LIKE '%@%' OR NOT EXISTS (
                    SELECT 1 FROM community_lead_jobs j WHERE j.contact_id=c.id
                ) OR EXISTS (SELECT 1 FROM community_phone_reviews p WHERE p.contact_id=c.id
                    AND p.id=(SELECT max(id) FROM community_phone_reviews WHERE contact_id=c.id)
                    AND p.verified=1 AND p.phone=c.channel))""")
            query = """SELECT c.*, r.id AS revision,r.reviewer,r.evidence AS review_evidence,
                r.permission_reference AS approval_reference,
                (SELECT group_concat(source_url, ' | ') FROM (SELECT DISTINCT e.source_url
                 FROM community_evidence e WHERE e.contact_id=c.id AND e.source_url!='')) AS source_urls
                FROM community_contacts c LEFT JOIN community_reviews r
                ON r.id=(SELECT max(id) FROM community_reviews WHERE contact_id=c.id)"""
            if where:
                query += " WHERE " + " AND ".join(where)
            return [dict(row) for row in db.execute(query + " ORDER BY c.id", (str(merchant_id),) if merchant_id is not None else ())]

    def history(self, contact_id):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return {
                "sources": [dict(row) for row in db.execute(
                    "SELECT * FROM community_evidence WHERE contact_id=? ORDER BY created", (contact_id,))],
                "reviews": [dict(row) for row in db.execute(
                    "SELECT * FROM community_reviews WHERE contact_id=? ORDER BY id", (contact_id,))],
            }
