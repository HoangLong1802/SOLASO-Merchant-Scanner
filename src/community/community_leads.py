"""Durable intake for permissioned community leads and Meta form submissions."""

import csv
import io
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from openpyxl import load_workbook

from community_research import COLUMNS, CommunityContacts
from enrichment_queue import _connect
from merchant_research import EXCLUDED_CONTACT, business_phone, normalize, now_iso
from merchant_store import digest

FIELDS = (*COLUMNS, "external_id", "facebook_id")
KINDS = {
    "public": "Tham chiếu doanh nghiệp công khai",
    "import": "Danh sách được cấp phép",
    "opt_in": "Đăng ký tự nguyện",
    "meta_form": "Meta Lead Ads",
    "meta_page": "Meta Page được cấp quyền",
}
ORIGIN = {"public": "public_reference", "meta_page": "public_reference",
          "import": "authorized_import", "meta_form": "authorized_import", "opt_in": "opt_in"}
LIMIT = 500


def source_url(value):
    parts = urlsplit(value.strip())
    if (parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username
            or parts.password or any(key.casefold() in {"token", "access_token", "auth", "password", "session", "signature"}
                                     for key, _ in parse_qsl(parts.query))):
        raise ValueError("Cần URL HTTPS của nguồn, không kèm thông tin đăng nhập hoặc token.")
    return parts.geturl()


def import_rows(blob, extension):
    if len(blob) > 1024 * 1024:
        raise ValueError("Tệp vượt 1 MB.")

    def parse(values):
        header = tuple(str(value or "").strip() for value in next(values, ()))
        if len(set(header)) != len(header) or not {"business_name", "branch_address", "evidence"} <= set(header):
            raise ValueError("Tệp cần các cột business_name, branch_address và evidence.")
        rows = []
        for columns in values:
            if not any(value is not None and value != "" for value in columns):
                continue
            if len(rows) >= LIMIT or len(columns) > len(header):
                raise ValueError("Tệp vượt 500 dòng hoặc có cột ngoài tiêu đề.")
            rows.append({key: (str(value) if value is not None else "") for key, value in zip(header, columns)
                         if key in FIELDS})
        if not rows:
            raise ValueError("Tệp không có lead.")
        return rows

    if extension.casefold() == ".csv":
        return parse(iter(csv.reader(io.StringIO(blob.decode("utf-8-sig")), strict=True)))
    if extension.casefold() != ".xlsx":
        raise ValueError("Chọn CSV UTF-8 hoặc XLSX.")
    with ZipFile(io.BytesIO(blob)) as zipped:
        if sum(item.file_size for item in zipped.infolist()) > 12 * 1024 * 1024:
            raise ValueError("Tệp Excel quá lớn sau giải nén.")
    with closing(load_workbook(io.BytesIO(blob), read_only=True)) as workbook:
        def values():
            for row in workbook.active.iter_rows():
                if any(cell.data_type == "f" for cell in row):
                    raise ValueError("Excel nhập cần chứa giá trị, không chứa công thức.")
                yield tuple(cell.value for cell in row)
        return parse(values())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def graph_page(source, *, transport=None):
    version = os.environ.get("SOLASO_META_GRAPH_VERSION", "")
    token = os.environ.get("SOLASO_META_ACCESS_TOKEN", "")
    if (not re.fullmatch(r"[A-Za-z0-9_.|=-]{1,4096}", token)
            or not re.fullmatch(r"v\d{1,3}\.\d", version)):
        raise ValueError("Cấu hình SOLASO_META_ACCESS_TOKEN và SOLASO_META_GRAPH_VERSION.")
    if source["kind"] not in {"meta_form", "meta_page"} or not re.fullmatch(r"\d{5,30}", source["object_id"]):
        raise ValueError("Nguồn Graph API không hợp lệ.")
    edge = "leads" if source["kind"] == "meta_form" else "posts"
    fields = "id,created_time,field_data" if edge == "leads" else "id,created_time,permalink_url"
    params = {"fields": fields, "limit": 25}
    if edge == "leads" and source["cursor"]:
        params["after"] = source["cursor"]
    request = Request(f"https://graph.facebook.com/{version}/{source['object_id']}/{edge}?{urlencode(params)}",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    opener = transport or build_opener(NoRedirect()).open
    try:
        with opener(request, timeout=12) as response:
            content = response.read(2 * 1024 * 1024 + 1)
    except HTTPError as exc:
        with closing(exc):
            try:
                code = json.loads(exc.read(32768)).get("error", {}).get("code")
            except (ValueError, AttributeError):
                code = None
        error = ValueError(f"Meta Graph API trả HTTP {exc.code}. Kiểm tra quyền nguồn hoặc thử lại sau.")
        error.cooldown = 60 if exc.code in {429, 503} or code in {4, 17, 32, 613} else 0
        raise error from None
    if len(content) > 2 * 1024 * 1024:
        raise ValueError("Phản hồi Meta vượt giới hạn.")
    payload = json.loads(content)
    if not isinstance(payload, dict) or "error" in payload or not isinstance(payload.get("data"), list):
        raise ValueError("Phản hồi Meta không đúng định dạng hoặc nguồn chưa được cấp quyền.")
    paging = payload.get("paging") or {}
    cursor = (paging.get("cursors") or {}).get("after") if paging.get("next") else ""
    return payload["data"][:25], str(cursor or "")


def form_lead(item, source):
    aliases = {
        "business_name": ("business_name", "company_name", "company"),
        "branch_address": ("branch_address", "business_address", "street_address"),
        "name": ("full_name",), "channel": ("work_phone_number", "work_phone", "work_email"),
        "facebook_id": ("facebook_business_id",),
    }
    values = {field["name"]: field["values"][0] for field in item.get("field_data", [])
              if isinstance(field.get("values"), list) and field["values"] and field.get("name")}
    row = {key: next((values[name] for name in choices if values.get(name)), "")
           for key, choices in aliases.items()}
    role = values.get("business_role")
    row.update(external_id=item.get("id", ""), role=role if role in {"owner", "manager", "partnership"} else "store",
               purpose="partnership" if role == "partnership" else "business",
               evidence=f"Đăng ký qua form {source['object_id']} vào {item.get('created_time', 'ngày chưa rõ')}.")
    return row


class CommunityLeads:
    def __init__(self, database):
        self.path = database
        self.contacts = CommunityContacts(database)
        with _connect(database) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS community_lead_sources (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL,
                    reference TEXT NOT NULL, object_id TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
                    cursor TEXT NOT NULL DEFAULT '', cooldown TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    UNIQUE(kind,url,object_id)
                );
                CREATE TABLE IF NOT EXISTS community_lead_jobs (
                    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                    payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0, replays INTEGER NOT NULL DEFAULT 0, contact_id INTEGER,
                    created TEXT NOT NULL, UNIQUE(source_id,fingerprint)
                );
                CREATE TABLE IF NOT EXISTS community_lead_attempts (
                    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, status TEXT NOT NULL,
                    error TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS community_phone_reviews (
                    id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL, phone TEXT NOT NULL,
                    verified INTEGER NOT NULL, reviewer TEXT NOT NULL, evidence TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS community_import_failures (
                    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, filename TEXT NOT NULL,
                    error TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS community_jobs_status ON community_lead_jobs(status,id);
                CREATE INDEX IF NOT EXISTS community_jobs_contact ON community_lead_jobs(contact_id);
                CREATE INDEX IF NOT EXISTS community_phone_contact ON community_phone_reviews(contact_id,id);
            """)

    def sources(self):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM community_lead_sources ORDER BY id")]

    def add_source(self, name, kind, url, reference="", object_id=""):
        name, reference, object_id = (value.strip() for value in (name, reference, object_id))
        if not name or kind not in KINDS or (kind != "public" and not reference):
            raise ValueError("Cần tên nguồn và mã hồ sơ quyền sử dụng cho từng nguồn được cấp phép.")
        if kind.startswith("meta_") and not re.fullmatch(r"\d{5,30}", object_id):
            raise ValueError("Cần ID Page hoặc form được cấp quyền.")
        with _connect(self.path) as db:
            db.execute("""INSERT INTO community_lead_sources(name,kind,url,reference,object_id) VALUES(?,?,?,?,?)
                       ON CONFLICT(kind,url,object_id) DO UPDATE SET name=excluded.name,reference=excluded.reference""",
                       (name[:150], kind, source_url(url), reference[:300], object_id))

    def set_enabled(self, ident, enabled):
        with _connect(self.path) as db:
            db.execute("UPDATE community_lead_sources SET enabled=? WHERE id=?", (int(enabled), ident))

    def _stage(self, db, source, rows):
        count = 0
        for raw in rows:
            row = {key: str(raw.get(key) or "").strip()[:1000] for key in FIELDS}
            row["scope"] = row["scope"] or "branch"
            row["role"] = row["role"] or "store"
            row["purpose"] = row["purpose"] or "business"
            row["origin"] = ORIGIN[source["kind"]]
            row["permission_reference"] = row["permission_reference"] or source["reference"]
            if source["kind"] == "public" and not row["source_url"]:
                row["source_url"] = source["url"]
            key = digest(row["external_id"] or row)
            cursor = db.execute("""INSERT OR IGNORE INTO community_lead_jobs
                (source_id,fingerprint,payload,created) VALUES(?,?,?,?)""",
                                (source["id"], key, json.dumps(row, ensure_ascii=False), now_iso()))
            count += cursor.rowcount
            if not cursor.rowcount:
                db.execute("UPDATE community_lead_jobs SET replays=replays+1 WHERE source_id=? AND fingerprint=?",
                           (source["id"], key))
        return count

    def stage(self, ident, rows, *, authorized):
        if not authorized or not rows or len(rows) > LIMIT:
            raise ValueError("Xác nhận quyền lưu và chọn từ 1 đến 500 dòng.")
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            source = self._source(db, ident)
            return self._stage(db, source, rows)

    @staticmethod
    def _source(db, ident):
        db.row_factory = sqlite3.Row
        source = db.execute("SELECT * FROM community_lead_sources WHERE id=? AND enabled=1", (ident,)).fetchone()
        if source is None:
            raise ValueError("Nguồn không tồn tại hoặc đã tạm dừng.")
        return dict(source)

    def meta(self, ident, *, transport=None):
        with _connect(self.path) as db:
            source = self._source(db, ident)
            if source["kind"] not in {"meta_form", "meta_page"} or source["cooldown"] > now_iso():
                raise ValueError("Nguồn không hỗ trợ Graph API hoặc đang trong thời gian chờ.")
            lease = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat(timespec="seconds")
            reserved = db.execute("""UPDATE community_lead_sources SET cooldown=?
                WHERE id=? AND enabled=1 AND cooldown<=?""", (lease, ident, now_iso())).rowcount
            if not reserved:
                raise ValueError("Nguồn đang có yêu cầu khác.")
        try:
            items, next_cursor = graph_page(source, transport=transport)
            if source["kind"] == "meta_page":
                with _connect(self.path) as db:
                    db.execute("UPDATE community_lead_sources SET error='' WHERE id=?", (ident,))
                return [dict(source_url=source_url(item["permalink_url"]), date=item.get("created_time"))
                        for item in items if item.get("permalink_url")]
            rows = [form_lead(item, source) for item in items if item.get("id")]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            delay = max(20, getattr(exc, "cooldown", 0))
            until = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")
            message = str(exc) if isinstance(exc, ValueError) else "Không đọc được nguồn Meta."
            with _connect(self.path) as db:
                db.execute("UPDATE community_lead_sources SET cooldown=?,error=? WHERE id=?", (until, message, ident))
            raise ValueError(message) from None
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._source(db, ident)
            if current["cursor"] != source["cursor"] or current["cooldown"] != lease:
                raise ValueError("Nguồn vừa thay đổi. Hãy tải lại.")
            count = self._stage(db, source, rows)
            db.execute("UPDATE community_lead_sources SET cursor=?,error='' WHERE id=?",
                       (next_cursor or source["cursor"], ident))
        return count

    def process(self, master, *, retry=False, limit=25):
        with _connect(self.path) as db:
            pending = db.execute("""SELECT j.id FROM community_lead_jobs j
                JOIN community_lead_sources s ON s.id=j.source_id WHERE j.status=? AND s.enabled=1
                ORDER BY j.id LIMIT ?""", ("failed" if retry else "pending", limit)).fetchall()
        for (ident,) in pending:
            with _connect(self.path) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                job = db.execute("""SELECT j.* FROM community_lead_jobs j JOIN community_lead_sources s
                    ON s.id=j.source_id WHERE j.id=? AND j.status=? AND s.enabled=1""",
                                 (ident, "failed" if retry else "pending")).fetchone()
                if job is None:
                    continue
                row = json.loads(job["payload"])
                status, error, contact = "failed", "", None
                db.execute("SAVEPOINT lead")
                try:
                    if not normalize(row["business_name"]):
                        raise ValueError("Thiếu tên doanh nghiệp.")
                    if row["facebook_id"] and not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", row["facebook_id"]):
                        raise ValueError("Facebook ID hợp lệ phải do nguồn được phép cung cấp.")
                    if row["scope"] not in {"branch", "brand"}:
                        raise ValueError("Phạm vi lead không hợp lệ.")
                    if row["scope"] == "branch" and not normalize(row["branch_address"]):
                        raise ValueError("Thiếu địa chỉ chi nhánh.")
                    matches = [record for record in master.records(search=row["business_name"])
                               if normalize(record["title"]) == normalize(row["business_name"]) and (
                                   row["scope"] == "brand" or normalize(record.get("address")) == normalize(row["branch_address"]))]
                    if len(matches) != 1:
                        raise ValueError("Không có đúng một hồ sơ khớp tên và phạm vi. Đối chiếu trong Local Database rồi thử lại.")
                    ids = []
                    count, _ = self.contacts.submit(matches[0], [row], business_channels_only=True,
                                                    connection=db, contact_ids=ids)
                    status, contact = ("linked" if count else "duplicate"), ids[0]
                except (ValueError, sqlite3.IntegrityError) as exc:
                    db.execute("ROLLBACK TO lead")
                    error = str(exc)
                db.execute("RELEASE lead")
                db.execute("UPDATE community_lead_jobs SET status=?,error=?,contact_id=?,attempts=attempts+1 WHERE id=?",
                           (status, error, contact, ident))
                db.execute("INSERT INTO community_lead_attempts(job_id,status,error,created) VALUES(?,?,?,?)",
                           (ident, status, error, now_iso()))
        return len(pending)

    def jobs(self, status=None, limit=50):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""SELECT id, source_id, status, error, attempts, contact_id, created
                FROM community_lead_jobs WHERE (? IS NULL OR status=?) ORDER BY id DESC LIMIT ?""",
                                                   (status, status, limit))]

    def details(self, job_id):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            job = db.execute("SELECT payload,contact_id FROM community_lead_jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                return {}, [], []
            attempts = [dict(row) for row in db.execute("""SELECT status,error,created FROM community_lead_attempts
                WHERE job_id=? ORDER BY id DESC""", (job_id,))]
            phones = [dict(row) for row in db.execute("""SELECT phone,verified,reviewer,evidence,created
                FROM community_phone_reviews WHERE contact_id=? ORDER BY id DESC""", (job["contact_id"],))]
            return json.loads(job["payload"]), attempts, phones

    def record_import_error(self, source, filename, message):
        with _connect(self.path) as db:
            db.execute("INSERT INTO community_import_failures(source_id,filename,error,created) VALUES(?,?,?,?)",
                       (source, filename[:150], message[:600], now_iso()))

    def import_errors(self):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM community_import_failures ORDER BY id DESC LIMIT 50")]

    def verify_phone(self, contact_id, *, reviewer, evidence, verified):
        if not reviewer.strip() or not evidence.strip() or EXCLUDED_CONTACT.search(evidence):
            raise ValueError("Cần người duyệt và bằng chứng xác nhận kênh công việc.")
        with _connect(self.path) as db:
            contact = db.execute("""SELECT c.channel FROM community_contacts c WHERE c.id=? AND EXISTS
                (SELECT 1 FROM community_lead_jobs j WHERE j.contact_id=c.id)""", (contact_id,)).fetchone()
            if not contact or not business_phone(contact[0]):
                raise ValueError("Liên hệ không có số công việc để xác minh.")
            db.execute("""INSERT INTO community_phone_reviews(contact_id,phone,verified,reviewer,evidence,created)
                       VALUES(?,?,?,?,?,?)""",
                       (contact_id, contact[0], int(verified), reviewer.strip()[:150], evidence.strip()[:600], now_iso()))

    def rows(self, merchant_id=None, *, outreach=False):
        with _connect(self.path) as db:
            linked = {row[0] for row in db.execute("SELECT DISTINCT contact_id FROM community_lead_jobs WHERE contact_id IS NOT NULL")}
        return [row for row in self.contacts.rows(merchant_id, outreach=outreach) if row["id"] in linked]

    def metrics(self):
        with _connect(self.path) as db:
            counts = dict(db.execute("SELECT status,count(*) FROM community_lead_jobs GROUP BY status"))
            duplicates = db.execute("SELECT coalesce(sum(replays),0) FROM community_lead_jobs").fetchone()[0]
            opportunities = db.execute("""SELECT count(*) FROM community_lead_jobs j JOIN community_lead_sources s
                ON j.source_id=s.id WHERE s.kind IN ('public','meta_page')""").fetchone()[0]
            phones = db.execute("""SELECT count(*) FROM community_phone_reviews p WHERE verified=1 AND
                id=(SELECT max(id) FROM community_phone_reviews WHERE contact_id=p.contact_id)""").fetchone()[0]
        rows = self.rows()
        return (
            sum(bool(source["enabled"]) for source in self.sources()), opportunities, sum(counts.values()) - opportunities,
            sum(row["role"] == "owner" and row["level"] in {"S", "A"} for row in rows),
            sum(row["role"] == "manager" and row["level"] in {"S", "A"} for row in rows),
            phones, counts.get("duplicate", 0) + duplicates, len(self.rows(outreach=True)),
            counts.get("failed", 0), counts.get("pending", 0),
        )
