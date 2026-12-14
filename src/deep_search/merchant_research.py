"""Resumable public-source merchant research on the enrichment SQLite database."""

import json
import shutil
import subprocess
import os
import re
import sqlite3
import threading
import time
import unicodedata
from email.utils import parsedate_to_datetime
from pathlib import Path
from scripts.maintenance.project_paths import ProjectPaths
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

import psutil

from convert import SOURCE_FIELDS
from scan_resources import GIB, SourceLease, reserve_bytes, snapshot, workload_pressure
from enrichment_queue import (
    EnrichmentError, EnrichmentQueue, PublicWebsiteFetcher, SourceBlocked, SourceDisallowed,
    _PageParser, _SameHostRedirectHandler, _connect, _normalize_phone, _stable_merchant_key,
    _validate_public_https_url,
)


MODES = {"Quick Search": (1, 1), "Deep Search": (3, 4), "Maximum Research": (5, 8)}
MODE_LABELS = {"Quick Search": "Basic Research", "Deep Search": "Deep Research",
               "Maximum Research": "Decision Maker Research"}
RANK = {mode: index for index, mode in enumerate(MODES, 1)}
CACHE_SECONDS = 24 * 3600
RESEARCH_FRESH_SECONDS = 30 * 86400
CONTACT_FIELDS = {"phone", "emails", "website", "facebook", "zalo", "zalo_oa", "social"}
DIRECT_FIELDS = {"phone", "emails"}
REVIEW_ACTIONS = {
    "Confirm owner contact": "A1",
    "Confirm manager contact": "A2",
    "Confirm partnership contact": "B1",
    "Official hotline only": "C1",
    "Wrong contact": None,
    "Outdated contact": None,
    "Requires further verification": None,
}
JOB_FIELDS = set(SOURCE_FIELDS.values()) | {
    "_master_id",
    "place_id", "data_id", "cid", "phone_type", "zalo", "emails_other", "hotline",
    "facebook", "instagram", "linkedin", "tiktok", "youtube", "x",
    "_research_sources", "_research_version", "status", "osm_id", "legal_name", "tax_code", "zalo_oa", "_geo_cell", "_grid_cell",
    "_enrichment_checked_at", "_enrichment_sources",
}
PURPOSES = {
    "A1": "Published owner business contact", "A2": "Authorized management",
    "B1": "Partnership or franchise", "B2": "Business development or marketing",
    "C1": "Store contact", "C2": "Booking or customer service", "D": "Unknown",
}
ROLE_RULES = (
    ("A1", r"owner(?:'s)?\s+business contact|liên hệ công việc.{0,20}chủ (?:quán|doanh nghiệp)"),
    ("A2", r"authorized manager\s*(?:business contact)?\s*:|quản lý được ủy quyền\s*(?:liên hệ)?\s*:"),
    ("B1", r"franchis|partnership|nhượng quyền|đối tác|hợp tác"),
    ("B2", r"business development|phát triển kinh doanh|marketing"),
    ("C2", r"customer service|booking|đặt bàn|chăm sóc khách hàng|cskh"),
    ("C1", r"store contact|liên hệ cửa hàng"),
)
ACTIVITY = {
    "recruitment": r"recruit|hiring|tuyển dụng",
    "franchise": r"franchis|nhượng quyền",
    "partnership": r"partnership|hợp tác|đối tác",
    "opening": r"grand opening|khai trương|mở cửa hàng|mở chi nhánh",
    "expansion": r"expansion|mở rộng",
    "promotion": r"promotion|khuyến mãi|ưu đãi",
    "interview": r"interview|phỏng vấn",
}
PUBLIC_ROLE_LABELS = {
    "founder": r"founder|nhà sáng lập|người sáng lập",
    "legal_representative": r"legal representative|người đại diện theo pháp luật",
    "store_manager": r"store manager|quản lý cửa hàng",
    "authorized_manager": r"authorized manager|quản lý được ủy quyền",
    "partnership_representative": r"partnership representative|đầu mối hợp tác",
}
SOCIAL_HOSTS = {"facebook.com", "zalo.me", "oa.zalo.me", "instagram.com", "tiktok.com",
                "youtube.com", "linkedin.com", "threads.net", "threads.com"}
SOURCE_LABELS = {
    "website": "Website", "facebook": "Facebook", "threads": "Threads", "instagram": "Instagram",
    "tiktok": "TikTok", "zalo": "Zalo OA", "recruitment": "Tuyển dụng", "registry": "Đăng ký doanh nghiệp",
    "franchise": "Nhượng quyền / hợp tác", "news": "Tin doanh nghiệp", "image": "OCR ảnh doanh nghiệp",
}
DEFAULT_SOURCES = frozenset(SOURCE_LABELS) - {"image"}
SOCIAL_PLATFORMS = {
    "facebook.com": "facebook", "threads.com": "threads", "threads.net": "threads",
    "instagram.com": "instagram", "tiktok.com": "tiktok", "zalo.me": "zalo", "oa.zalo.me": "zalo",
}
CONTACT_PATH = re.compile(r"contact|lien-he|nhuong-quyen|franchise|doi-tac|partner", re.I)
RECRUIT_PATH = re.compile(r"tuyen-dung|career|recruit|hiring", re.I)
FRANCHISE_PATH = re.compile(r"nhuong-quyen|franchise|doi-tac|partner", re.I)


def source_failure_kind(error, *, provider=False):
    message = str(error).casefold()
    code = getattr(error, "code", None)
    if code == 429 or re.search(r"\b429\b|too many requests|rate[ -]?limit", message):
        return "rate_limited"
    if provider and (code == 503 or re.search(r"\b503\b", message)):
        return "source_unavailable"
    if code in {401, 403} or isinstance(error, (SourceBlocked, SourceDisallowed)) or re.search(
        r"captcha|access denied|forbidden|robots\.txt|đăng nhập", message
    ):
        return "access_blocked"
    return "source_unavailable" if provider else "retrieval_failed"


def ocr_business_text(data):
    local = ProjectPaths().root / "data" / "ocr"
    executable = os.environ.get("SOLASO_TESSERACT_EXE") or next(
        (str(path) for path in (local / "engine" / "tesseract.exe",
                               Path(os.environ.get("ProgramFiles", "")) / "Tesseract-OCR" / "tesseract.exe")
         if path.is_file()), None
    ) or shutil.which("tesseract")
    if not executable:
        raise EnrichmentError("OCR chưa khả dụng: không có Tesseract.")
    model_dir = os.environ.get("SOLASO_TESSDATA_DIR") or (
        str(local / "tessdata") if (local / "tessdata").is_dir() else None
    )
    args = [executable, "stdin", "stdout", "-l", "vie+eng", "--psm", "6"]
    if model_dir:
        args.extend(("--tessdata-dir", model_dir))
    try:
        process = subprocess.run(args, input=data, capture_output=True, timeout=12, check=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise EnrichmentError("OCR thất bại. Kiểm tra Tesseract và mô hình vie/eng.") from exc
    return process.stdout.decode("utf-8", errors="replace")


def source_platform(url, kind):
    if kind == "image":
        return "image"
    if platform := SOCIAL_PLATFORMS.get(host_of(url)):
        return platform
    if kind == "registry":
        return "registry"
    path = urlsplit(url).path
    if kind == "recruitment" or RECRUIT_PATH.search(path):
        return "recruitment"
    if FRANCHISE_PATH.search(path) or kind == "franchise reporting":
        return "franchise"
    if kind in {"public directory", "public reporting", "association", "event directory"}:
        return "news"
    return "website"


def research_queries(name, address, selected):
    locality = ", ".join(str(address or "").split(",")[-3:]).strip()
    base = f"{name} {locality}".strip()
    if "website" in selected:
        yield f"{base} website chính thức liên hệ"
    if "franchise" in selected:
        yield f"{base} nhượng quyền đối tác franchise liên hệ"
    if any(platform in selected for platform in ("facebook", "threads", "instagram", "tiktok", "zalo")):
        hosts = ("facebook.com", "threads.com", "instagram.com", "tiktok.com", "oa.zalo.me")
        platforms = ("facebook", "threads", "instagram", "tiktok", "zalo")
        yield f"{base} (" + " OR ".join(f"site:{host}" for platform, host in zip(platforms, hosts)
                                        if platform in selected) + ")"
    if "registry" in selected:
        yield f"{base} tên công ty mã số thuế"
    if {"news", "recruitment"} & selected:
        topics = [label for category, label in (("news", "khai trương"), ("recruitment", "tuyển dụng"))
                  if category in selected]
        yield f"{base} " + " OR ".join(topics)


EXCLUDED_CONTACT = re.compile(
    r"\bpersonal\b|cá nhân|ứng viên|ứng tuyển|tuyển dụng|việc làm|nhân sự|recruit|hiring|careers|\bapply\b", re.I
)
WORKER_LOCK = threading.Lock()
REVIEW_VALUE_SQL = """CASE WHEN e.field='phone' AND e.value LIKE '+84%'
                      THEN '0' || substr(e.value,4) ELSE e.value END"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(value):
    text = unicodedata.normalize("NFD", str(value or "").casefold()).replace("đ", "d")
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c))))


def brand_name(value):
    return normalize(re.split(r"\s+[-–|•·]\s+", value or "")[0])


def business_phone(value):
    phone = _normalize_phone(value)
    if phone:
        return phone[2], phone[1]
    digits = re.sub(r"\D", "", str(value or ""))
    if re.fullmatch(r"(?:1800|1900)\d{4,6}", digits):
        return digits, "Hotline / dịch vụ"
    return None


def contact_level(row):
    if row.get("status") != "verified":
        return "D"
    return row.get("level") if row.get("level") in {"S", "A", "B", "C"} else "C"


def sufficient_evidence(mode, rows):
    qualifying = [row for row in rows if row["field"] in DIRECT_FIELDS and contact_level(row) != "D"]
    if mode == "Quick Search":
        return bool(qualifying)
    if mode == "Deep Search":
        return any(contact_level(row) in {"S", "A", "B"} for row in qualifying)
    return (any(contact_level(row) in {"S", "A"} and row["branch"] == "branch" for row in qualifying)
            and any(row["role"] in {"B1", "B2"} and contact_level(row) in {"S", "B"} for row in qualifying))


def research_pressure(path, progress):
    system = snapshot(Path(path).parent)
    progress.update(system_cpu=system["cpu"], available_ram=system["available_ram"])
    if progress.get("write_seconds", 0) >= 0.5:
        progress["write_seconds"] = 0
        return "SQLite đang bận."
    return (workload_pressure("Automatic", system)
            or ("Đang giữ thêm bộ nhớ dự phòng cho hai hàng đợi."
                if system["available_ram"] < reserve_bytes(system["total_ram"]) + GIB else ""))


def configured_provider():
    endpoint = os.environ.get("SOLASO_SEARXNG_URL")
    if endpoint is not None:
        return endpoint.strip()
    try:
        return (ProjectPaths().root / "data" / "searxng_endpoint.txt").read_text(
            encoding="ascii"
        ).strip()
    except (OSError, UnicodeError):
        return ""


def provider_endpoint(value):
    parts = urlsplit(value.strip())
    if (parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parts.scheme not in {"http", "https"}):
        _validate_public_https_url(value)
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("URL SearXNG phải không có thông tin đăng nhập, tham số hoặc fragment.")
    _ = parts.port
    path = parts.path.rstrip("/")
    if not path.endswith("/search"):
        path += "/search"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def clean_url(value):
    try:
        parts = urlsplit(str(value or "").strip())
        host = parts.hostname or ""
        _ = parts.port
        if parts.scheme == "https" and host and not parts.username and not parts.password:
            return urlunsplit(parts._replace(fragment=""))
    except ValueError:
        pass
    return ""


def host_of(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def matches_brand_host(name, host):
    label = normalize(host.split(".")[0]).replace(" ", "")
    if len(label) < 5:
        return False
    words = brand_name(name).split()
    return any(label == "".join(words[:size]) for size in range(1, len(words) + 1))


def seed_website(record):
    value = str(record.get("website") or "").strip()
    if value.lower().startswith("http://"):
        value = "https://" + value[7:]
    return clean_url(value)


class ResearchParser(_PageParser):
    def __init__(self):
        self.business_images = []
        super().__init__()
        self.title = []
        self.in_title = False
        self.dates = []
        self.anchor = None
        self.link_labels = []
        self.schema_text = None
        self.schema = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            attrs_dict = dict(attrs)
            if attrs_dict.get("src") and attrs_dict.get("alt"):
                self.business_images.append((attrs_dict["src"], attrs_dict["alt"]))
        super().handle_starttag(tag, attrs)
        attrs = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"].strip(), [])
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.schema_text = []
        if tag == "meta" and attrs.get("property") == "article:published_time":
            self.dates.append(attrs.get("content") or "")
        if tag == "time" and attrs.get("datetime"):
            self.dates.append(attrs["datetime"])

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.anchor:
            self.link_labels.append((self.anchor[0], " ".join(self.anchor[1])))
            self.anchor = None
        if tag == "script" and self.schema_text is not None:
            raw = "".join(self.schema_text)
            self.schema_text = None
            if len(raw) <= 100_000:
                try:
                    value = json.loads(raw)
                except (ValueError, RecursionError):
                    return
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, dict):
                        self.schema.append(item)
                        if isinstance(item.get("@graph"), list):
                            self.schema.extend(n for n in item["@graph"] if isinstance(n, dict))

    def handle_data(self, data):
        super().handle_data(data)
        if self.schema_text is not None:
            self.schema_text.append(data)
        if self.in_title:
            self.title.append(data)
        if self.anchor:
            self.anchor[1].append(data.strip())


def findings(record, url, html, kind, diagnostics=None):
    parser = ResearchParser()
    parser.feed(html)
    title = " ".join(parser.title).strip()[:300]
    text = normalize(" ".join(parser.text))
    brand = brand_name(record.get("title"))
    street = normalize(str(record.get("address") or "").split(",")[0])
    street_parts = street.split(maxsplit=1)
    branch = bool(re.match(r"\d", street) and len(street.split()) >= 3 and f" {street} " in f" {text} ")
    if branch:
        other_numbers = set(re.findall(rf"\b(\d+[a-z]?) {re.escape(street_parts[1])}\b", text))
        branch = not (other_numbers - {street_parts[0]})
        locality = [normalize(part) for part in str(record.get("address") or "").split(",")[1:]]
        locality = [part for part in locality if part and part != "viet nam" and not part.isdecimal()]
        if locality:
            hcm = {"hcm", "tphcm", "ho chi minh", "thanh pho ho chi minh", "tp ho chi minh", "sai gon"}
            alternatives = set(locality)
            if hcm & alternatives:
                alternatives.update(hcm)
            branch = branch and any(f" {item} " in f" {text} " for item in alternatives)
    trusted_host = kind == "official" and host_of(url) == host_of(seed_website(record))
    brand_tokens = set(brand.split()) & set(normalize(title).split())
    trusted_branch_alias = branch and trusted_host and any(
        len(word) >= 5 and word in host_of(url).split(".")[0] for word in brand_tokens
    )
    published_tax = re.findall(r"(?:mã số thuế|tax code)\s*:\s*(\d{10}(?:-\d{3})?)", " ".join(parser.text), re.I)
    exact_legal_id = bool(record.get("tax_code") and str(record["tax_code"]) in published_tax)
    brand_matches = (
        f" {brand} " in f" {normalize(title)} " or (kind == "official" and f" {brand} " in f" {text} ")
        or trusted_branch_alias
    )
    if not brand or not (brand_matches or (kind == "registry" and exact_legal_id)):
        if diagnostics is not None:
            diagnostics["identity"] = "identity_mismatch" if title else "identity_unconfirmed"
        return []
    if record.get("tax_code") and published_tax and str(record["tax_code"]) not in published_tax:
        if diagnostics is not None:
            diagnostics["identity"] = "identity_mismatch"
        return []
    legal_names = re.findall(r"(?im)^\s*(?:tên pháp lý|legal name)\s*:\s*([^\n]+)", "\n".join(parser.text))
    if kind in {"registry", "public directory"} and record.get("legal_name") and legal_names and (
        normalize(record["legal_name"]) not in {normalize(name) for name in legal_names}
    ):
        return []
    if kind in {"indexed social", "recruitment", "franchise reporting"}:
        if not branch:
            return []
        field = {"indexed social": "indexed_business_post", "recruitment": "recruitment",
                 "franchise reporting": "franchise_announcement"}[kind]
        titled = title or str(record.get("title") or "")
        return [dict(field=field, value=titled, source_url=url, source_type=kind,
                     evidence=titled, purpose="Public business information", role="D", branch="branch",
                     level="D", status="source-stated", identity_signals="brand; street address",
                     publication_date=None, retrieved_at=now_iso(), verified_at=None, phone_type=None)]
    if diagnostics is not None:
        diagnostics["identity"] = "branch_match" if branch else "branch_unconfirmed"
    seeded = host_of(url) == host_of(seed_website(record)) or kind == "official social"
    if not seeded and branch and kind == "official":
        seeded = any(
            brand_name(str(item.get("name") or "")) == brand
            and host_of(clean_url(item.get("url"))) == host_of(url)
            and isinstance(item.get("address"), dict)
            and normalize(item["address"].get("streetAddress")) == street
            for item in parser.schema
        )
    published = next((value[:10] for value in parser.dates
                      if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.*)?", value)), None)
    if published:
        try:
            published = date.fromisoformat(published).isoformat()
        except ValueError:
            published = None
    rows = []
    retrieved_at = now_iso()

    def add(field, value, evidence, purpose="", role="D", status="verified", phone_type=None):
        direct = field in DIRECT_FIELDS
        if direct and role.startswith("B") and not re.search(
            r"contact|liên hệ|email|hotline|điện thoại|inquiries", evidence, re.I
        ):
            role, purpose = "D", ""
        level = ("A" if direct and branch and role in {"A1", "A2"} else
                 "B" if direct and role in {"B1", "B2"} else "C") if status == "verified" else "D"
        identity = [signal for verified, signal in (
            (brand_matches, "name/brand"), (branch, "street address"),
            (seeded, "official outbound link" if kind == "official social" else "official domain"),
            (record.get("tax_code") in published_tax, "tax code"),
        ) if verified]
        rows.append(dict(field=field, value=value, source_url=url, source_type=kind, phone_type=phone_type,
                         publication_date=published, retrieved_at=retrieved_at,
                         verified_at=retrieved_at if status == "verified" else None, evidence=evidence[:350],
                         purpose=purpose, role=role, branch="branch" if branch else "brand",
                         level=level, status=status, identity_signals="; ".join(identity)))

    if kind in {"registry", "official", "official social", "public reporting", "association", "event directory"} and (
        branch or (kind == "registry" and exact_legal_id) or (kind == "official" and seeded)
    ) and not EXCLUDED_CONTACT.search(title + " " + url):
        for chunk in parser.text:
            if EXCLUDED_CONTACT.search(chunk):
                continue
            for role, label in PUBLIC_ROLE_LABELS.items():
                if role == "store_manager" and not branch:
                    continue
                match = re.fullmatch(rf"(?:{label})\s*:\s*([^\W\d_](?:[^\W\d_]|[ .'’\-]){{1,89}})",
                                     chunk.strip(), re.I)
                if match and 2 <= len(match[1].split()) <= 8:
                    add("business_role", f"{role}: {match[1]}", chunk, "Published role only", role)
                    break
    if kind in {"registry", "public directory"}:
        if not (branch or (kind == "registry" and exact_legal_id)):
            return rows
        for field, label, pattern in (
            ("tax_code", r"mã số thuế|tax code", r"\d{10}(?:-\d{3})?"),
            ("legal_name", r"tên pháp lý|tên doanh nghiệp|legal name", r"[^\n]{3,180}"),
            ("registered_activity", r"ngành nghề chính|registered activity", r"[^\n]{3,180}"),
        ):
            match = re.search(rf"(?im)^\s*(?:{label})\s*:\s*({pattern})\s*$",
                              "\n".join(parser.text))
            if match:
                add(field, match[1], match[0], status="verified" if kind == "registry" else "source-stated")
        return rows

    if not (branch or (kind == "official" and seeded)):
        return rows
    for field, pattern in ACTIVITY.items():
        if re.search(pattern, title, re.I) and (
                not published or date.fromisoformat(published) >= date.today() - timedelta(days=365)):
            add(field, title, title)
    if kind in {"association", "event directory"} and branch:
        add("industry_reference", title, title, "Public business reference", status="source-stated")
    if kind not in {"official", "official social"} or not seeded or EXCLUDED_CONTACT.search(title + " " + url):
        return rows
    if kind == "official":
        add("website", urlunsplit(urlsplit(url)._replace(path="", query="", fragment="")), title)
    else:
        field = {"facebook": "facebook", "zalo": "zalo_oa"}.get(source_platform(url, kind), "social")
        add(field, url, title)
    for chunk in parser.text:
        tax = re.search(r"(?:Mã số thuế|Số ĐKKD|Tax code)\s*:\s*(\d{10}(?:-\d{3})?)\b", chunk, re.I)
        if tax:
            add("tax_code", tax[1], tax[0], status="source-stated")
        if branch and re.fullmatch(r"(?:Công ty (?:TNHH|cổ phần)|Hộ kinh doanh)\s+.{3,150}", chunk, re.I):
            add("legal_name", chunk, chunk, status="source-stated")
    for href, label in parser.link_labels:
        link = clean_url(urljoin(url, href))
        if not link:
            continue
        host, path = host_of(link), urlsplit(link).path.strip("/")
        if not path or path.split("/")[0] in {
            "share", "sharer", "sharer.php", "login", "plugins", "profile.php", "people", "groups", "events"
        }:
            continue
        branded_profile = len(brand.replace(" ", "")) >= 5 and brand.replace(" ", "") in normalize(
            path.split("/")[0]
        ).replace(" ", "")
        if host == "facebook.com" and (branded_profile or re.search(
            r"official|chính thức|cửa hàng|business", label, re.I
        )):
            add("facebook", link, f"{title} links to {link}")
        elif host == "oa.zalo.me" or (
            host == "zalo.me" and re.search(r"zalo\s*oa|official account", label, re.I)
            and not re.fullmatch(r"\+?\d{8,12}", path)
        ):
            add("zalo_oa", link, f"{title} publishes an official account link")
        elif host == "zalo.me" and re.search(
            r"zalo.{0,24}(?:business|cửa hàng|cskh|đặt bàn|nhượng quyền|hợp tác)", label, re.I
        ):
            add("zalo", link, f"{title} publishes {link}", "Public business link")
        elif host in SOCIAL_HOSTS - {"zalo.me", "oa.zalo.me", "facebook.com"} and branded_profile:
            add("social", link, f"{title} links to {link}")

    # Role and contact must be stated together in the same short text block.
    mailbox = r"(?:info|contact|hello|support|sales|marketing|booking|franchise|partner|office|cs[kk]h|lienhe|admin)(?:[._+-].*)?"
    brand_slug = "".join(brand.split()[:3])
    for chunk in parser.text:
        if len(chunk) > 350 or EXCLUDED_CONTACT.search(chunk):
            continue
        role_text = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+", "", chunk)
        role = next((code for code, pattern in ROLE_RULES if re.search(pattern, role_text, re.I)), "D")
        business = role != "D" or re.search(
            r"hotline|business|cửa hàng|liên hệ|contact|điện thoại|email", chunk, re.I
        )
        if not business:
            continue
        phones = re.findall(r"(?<!\d)(?:(?:\+?84|0)(?:[ .()-]*\d){8,10}|(?:1800|1900)(?:[ .()-]*\d){4,6})(?!\d)", chunk)
        emails = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", chunk)
        if role != "D" and (len(set(phones)) > 1 or len(set(emails)) > 1):
            role = "D"
        for value in phones:
            phone = business_phone(value)
            if phone and (role not in {"A1", "A2"} or branch):
                add("phone", phone[0], chunk, PURPOSES[role], role, phone_type=phone[1])
        for value in emails:
            # Generic business mailboxes; a named individual's address is left out.
            local = value.split("@")[0]
            brand_mailbox = (len(brand_slug) >= 5 and normalize(local).replace(" ", "").startswith(brand_slug)
                             and re.match(r"\s*(?:e-?mail|liên hệ)\s*:", chunk, re.I))
            if (re.fullmatch(mailbox, local, re.I) or brand_mailbox) and (role not in {"A1", "A2"} or branch):
                add("emails", value.lower(), chunk, PURPOSES[role], role)
    for href, label in parser.link_labels:
        if EXCLUDED_CONTACT.search(label):
            continue
        if href.lower().startswith("mailto:"):
            email = urlsplit(href).path.lower()
            if (re.search(r"business|contact|liên hệ|nhượng quyền|hợp tác|chăm sóc khách hàng", label, re.I)
                and re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", email)
                and re.fullmatch(mailbox, email.split("@")[0], re.I)):
                if not any(row["field"] == "emails" and row["value"] == email for row in rows):
                    add("emails", email, f"{title} publishes a business mail link", PURPOSES["D"])
        if href.lower().startswith("tel:") and re.search(
                r"hotline|store|cửa hàng|business|booking|đặt bàn|customer service|cskh", label, re.I
        ) and not re.search(r"personal|cá nhân|recruit|tuyển dụng", label, re.I):
            phone = business_phone(href[4:])
            if phone and not any(row["field"] == "phone" and row["value"] == phone[0] for row in rows):
                role = next((code for code, pattern in ROLE_RULES if re.search(pattern, label, re.I)), "D")
                if role not in {"A1", "A2"} or branch:
                    add("phone", phone[0], label, PURPOSES[role], role, phone_type=phone[1])
    return rows


class ResearchQueue:
    def __init__(self, path, master=None):
        self.path = path
        self.master = master
        self._engine_inventory = {}
        self.enrichment = EnrichmentQueue(path)
        with _connect(path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS research_jobs (
                    merchant_id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL,
                    payload TEXT NOT NULL, created REAL NOT NULL, finished REAL,
                    attempts INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS research_pending ON research_jobs(status, created);
                CREATE INDEX IF NOT EXISTS research_finished ON research_jobs(finished);
                CREATE TABLE IF NOT EXISTS research_aliases (
                    source_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_evidence (
                    merchant_id TEXT, field TEXT, value TEXT, source_url TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(merchant_id, field, value, source_url)
                );
                CREATE TABLE IF NOT EXISTS research_cache (
                    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, fetched_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_engine_health (
                    endpoint TEXT, engine TEXT, ok INTEGER NOT NULL DEFAULT 0,
                    failed INTEGER NOT NULL DEFAULT 0, latency REAL NOT NULL DEFAULT 0,
                    useful INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0,
                    retry_at REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(endpoint,engine)
                );
                CREATE TABLE IF NOT EXISTS research_provider_cooldown (
                    endpoint TEXT PRIMARY KEY, retry_at REAL NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_source_coverage (
                    merchant_id TEXT, url TEXT, platform TEXT NOT NULL, status TEXT NOT NULL,
                    details TEXT NOT NULL, updated TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(merchant_id,url)
                );
                CREATE INDEX IF NOT EXISTS research_coverage_platform ON research_source_coverage(platform,status);
                CREATE TABLE IF NOT EXISTS research_query_diagnostics (
                    id INTEGER PRIMARY KEY, merchant_id TEXT NOT NULL, query TEXT NOT NULL,
                    status TEXT NOT NULL, requests INTEGER NOT NULL, cache_hits INTEGER NOT NULL,
                    useful INTEGER NOT NULL, discovered INTEGER NOT NULL, checked_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS research_query_merchant ON research_query_diagnostics(merchant_id,id);
                CREATE TABLE IF NOT EXISTS research_source_pause (
                    host TEXT PRIMARY KEY, retry_at REAL NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_history (
                    id INTEGER PRIMARY KEY, created REAL NOT NULL, merchant_id TEXT, message TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_reviews (
                    id INTEGER PRIMARY KEY,
                    merchant_id TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
                    action TEXT NOT NULL, reviewer TEXT NOT NULL, provenance TEXT NOT NULL,
                    reviewed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS research_review_contact
                    ON research_reviews(merchant_id,field,value,id DESC);
                CREATE VIEW IF NOT EXISTS research_business_contacts AS SELECT * FROM research_evidence
                    WHERE field IN ('phone','emails','website','facebook','zalo','zalo_oa','social');
            """)

    def existing_merchants(self):
        if self.master is not None:
            return self.master.records(research=True)
        with _connect(self.path) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM enrichment_tasks")]

    def enqueue(self, records, quantity, mode, selection="all", *, sources=None):
        if mode not in MODES or quantity < 1:
            raise ValueError("Choose a research mode and a positive quantity.")
        added = 0
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for record in records:
                if added >= quantity:
                    break
                if not record.get("title") or selection == "missing" and all(
                        record.get(key) for key in ("phone", "website", "emails", "facebook", "zalo")):
                    continue
                key = _stable_merchant_key(record)
                source_ids = [f"{field}:{str(record[field]).strip()}"
                              for field in ("place_id", "data_id", "cid", "osm_id") if record.get(field)]
                master_key = f"master:{record['_master_id']}" if record.get("_master_id") is not None else None
                if master_key:
                    source_ids.append(master_key)
                canonical = {row[0] for alias in source_ids for row in db.execute(
                    "SELECT merchant_id FROM research_aliases WHERE source_id=?", (alias,)
                )}
                if len(canonical) > 1:
                    continue
                if len(canonical) == 1:
                    key = canonical.pop()
                elif master_key:
                    prior_key = self.master.research_key(record["_master_id"]) if self.master is not None else None
                    if prior_key and db.execute("SELECT 1 FROM research_jobs WHERE merchant_id=?", (prior_key,)).fetchone():
                        key = prior_key
                    elif not db.execute("SELECT 1 FROM research_jobs WHERE merchant_id=?", (key,)).fetchone():
                        key = master_key
                old = db.execute("SELECT mode,status,finished,payload FROM research_jobs WHERE merchant_id=?", (key,)).fetchone()
                follow_up = selection == "needs BD follow-up"
                if follow_up and not db.execute("""SELECT 1 FROM research_reviews r WHERE r.merchant_id=?
                    AND r.action IN ('Wrong contact','Outdated contact','Requires further verification')
                    AND r.id=(SELECT max(id) FROM research_reviews WHERE merchant_id=r.merchant_id
                              AND field=r.field AND value=r.value) LIMIT 1""", (key,)).fetchone():
                    continue
                db.executemany("INSERT OR IGNORE INTO research_aliases VALUES (?,?)",
                               ((alias, key) for alias in source_ids))
                if old and (old[1] in {"running", "pending"} or not follow_up and (
                    old[1] != "done" or selection == "unresearched" or (
                    RANK[old[0]] >= RANK[mode] and (old[2] or 0) >= time.time() - RESEARCH_FRESH_SECONDS
                    and (sources is None or (
                        json.loads(old[3]).get("_research_version") == 3
                        and set(sources) <= set(json.loads(old[3]).get("_research_sources", ()))
                    ))
                ))):
                    continue
                if sources is not None:
                    record = dict(record, _research_sources=sorted(set(sources) & SOURCE_LABELS.keys()),
                                  _research_version=3)
                db.execute("""INSERT INTO research_jobs(merchant_id,mode,status,payload,created)
                    VALUES (?,?,'pending',?,?) ON CONFLICT(merchant_id) DO UPDATE SET
                    mode=excluded.mode,status='pending',payload=excluded.payload,created=excluded.created,
                    finished=NULL,seconds=0,failures=0,blocked=0""",
                    (key, mode, json.dumps({field: record[field] for field in JOB_FIELDS if field in record},
                                           ensure_ascii=False, default=str), time.time()))
                added += 1
        return added

    def log(self, message, merchant_id=None):
        with _connect(self.path) as db:
            db.execute("INSERT INTO research_history(created,merchant_id,message) VALUES (?,?,?)",
                       (time.time(), merchant_id, " ".join(message.split())[:350]))

    def cached(self, key, load, progress=None):
        with _connect(self.path) as db:
            row = db.execute("SELECT payload FROM research_cache WHERE cache_key=? AND fetched_at>=?",
                             (key, time.time() - CACHE_SECONDS)).fetchone()
        if row:
            if progress is not None:
                progress["cache_hits"] = progress.get("cache_hits", 0) + 1
            return json.loads(row[0])
        if progress is not None:
            progress["cache_misses"] = progress.get("cache_misses", 0) + 1
        result = load()
        with _connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO research_cache VALUES (?,?,?)",
                       (key, json.dumps(result, ensure_ascii=False), time.time()))
        return result

    def claim(self):
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT j.merchant_id,j.mode,j.payload FROM research_jobs j
                WHERE j.status='pending' ORDER BY EXISTS (
                    SELECT 1 FROM research_reviews r WHERE r.merchant_id=j.merchant_id
                    AND r.action IN ('Wrong contact','Outdated contact','Requires further verification')
                    AND r.id=(SELECT max(id) FROM research_reviews WHERE merchant_id=r.merchant_id
                              AND field=r.field AND value=r.value)
                ) DESC, j.created LIMIT 1""").fetchone()
            if row:
                db.execute("UPDATE research_jobs SET status='running',attempts=attempts+1 WHERE merchant_id=?",
                           (row[0],))
        return row

    def save_evidence(self, key, rows):
        rank = {"S": 4, "A": 3, "B": 2, "C": 1, "D": 0}
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for row in rows:
                identity = key, row["field"], row["value"], row["source_url"]
                previous = db.execute("""SELECT payload FROM research_evidence
                    WHERE merchant_id=? AND field=? AND value=? AND source_url=?""", identity).fetchone()
                if previous:
                    prior = json.loads(previous[0])
                    prior_rank = rank[contact_level(prior)]
                    if prior.get("status") == "verified" and "level" not in prior:
                        if prior.get("role") in {"A1", "A2"} and prior.get("branch") == "branch":
                            prior_rank = max(prior_rank, rank["A"])
                        elif prior.get("role") in {"B1", "B2"}:
                            prior_rank = max(prior_rank, rank["B"])
                    if prior_rank > rank[contact_level(row)]:
                        continue
                db.execute("INSERT OR REPLACE INTO research_evidence VALUES (?,?,?,?,?)",
                           (*identity, json.dumps(row, ensure_ascii=False)))

    def review_contact(self, key, field, value, action, reviewer, provenance):
        reviewer, provenance = reviewer.strip(), provenance.strip()
        if field not in DIRECT_FIELDS | {"zalo", "zalo_oa"} or action not in REVIEW_ACTIONS:
            raise ValueError("Choose a supported BD review action and business contact.")
        if not reviewer or not provenance:
            raise ValueError("Enter the reviewer and confirmation source or reason.")
        if REVIEW_ACTIONS[action] and field not in DIRECT_FIELDS:
            raise ValueError("Owner, manager and partnership confirmation requires a business phone or mailbox.")
        if action == "Official hotline only" and field != "phone":
            raise ValueError("An official hotline review requires a phone number.")
        with _connect(self.path) as db:
            if field == "phone" and (phone := business_phone(value)):
                value = phone[0]
            evidence = db.execute(f"""SELECT payload FROM research_evidence e WHERE merchant_id=? AND field=?
                AND ({REVIEW_VALUE_SQL})=?""", (key, field, value)).fetchall()
            if not evidence or (REVIEW_ACTIONS[action] and not any(
                json.loads(item[0]).get("status") == "verified" for item in evidence
            )):
                raise ValueError("A confirmation requires existing verified public business evidence.")
            db.execute("""INSERT INTO research_reviews(merchant_id,field,value,action,reviewer,provenance,reviewed_at)
                       VALUES (?,?,?,?,?,?,?)""", (key, field, value, action, reviewer[:120], provenance[:500], now_iso()))

    def _source_status(self, key, url, kind, status, detail="", *, attempted=False):
        with _connect(self.path) as db:
            db.execute("""INSERT INTO research_source_coverage VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(merchant_id,url) DO UPDATE SET
                    platform=excluded.platform,status=excluded.status,details=excluded.details,
                    updated=excluded.updated,attempts=attempts+excluded.attempts
                WHERE excluded.status != 'discovered'""",
                (key, url, source_platform(url, kind), status, detail[:300], now_iso(), int(attempted)))

    def source_coverage(self, key=None):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            condition = "WHERE merchant_id=?" if key is not None else ""
            return [dict(row) for row in db.execute(
                f"SELECT * FROM research_source_coverage {condition} ORDER BY merchant_id,updated,url",
                (key,) if key is not None else (),
            )]

    def _query_result(self, key, query, status, progress, previous, useful=0, discovered=0):
        requests, hits = previous
        with _connect(self.path) as db:
            db.execute("INSERT INTO research_query_diagnostics(merchant_id,query,status,requests,"
                       "cache_hits,useful,discovered,checked_at) VALUES (?,?,?,?,?,?,?,?)",
                       (key, query, status, progress.get("provider_http_requests", 0) - requests,
                        progress.get("provider_cache_hits", 0) - hits, useful, discovered, now_iso()))

    def query_diagnostics(self, key):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT query,status,requests,cache_hits,useful,discovered FROM research_query_diagnostics "
                "WHERE merchant_id=? ORDER BY id", (key,)
            )]

    def _source_pause(self, host, reason=None):
        with _connect(self.path) as db:
            if reason is not None:
                db.execute("""INSERT INTO research_source_pause VALUES (?,?,?)
                    ON CONFLICT(host) DO UPDATE SET retry_at=max(retry_at,excluded.retry_at),
                    reason=excluded.reason""", (host, time.time() + 3600, reason[:300]))
                return reason
            row = db.execute("SELECT reason FROM research_source_pause WHERE host=? AND retry_at>?",
                             (host, time.time())).fetchone()
            return row[0] if row else ""

    def jobs(self, *, completed=False):
        with _connect(self.path) as db:
            return [(key, mode, status, json.loads(payload), seconds, failures, blocked)
                    for key, mode, status, payload, seconds, failures, blocked in db.execute(
                "SELECT merchant_id,mode,status,payload,seconds,failures,blocked FROM research_jobs "
                + ("WHERE status='done' " if completed else "") + "ORDER BY created")]

    def evidence(self):
        with _connect(self.path) as db:
            rows = db.execute(f"""SELECT e.merchant_id,e.payload,r.action,r.reviewer,r.provenance,r.reviewed_at
                FROM research_evidence e LEFT JOIN research_reviews r ON r.id=(
                    SELECT max(id) FROM research_reviews WHERE merchant_id=e.merchant_id
                    AND field=e.field AND value=({REVIEW_VALUE_SQL})
                ) ORDER BY e.merchant_id,e.field,e.value""")
            evidence = []
            for key, payload, action, reviewer, provenance, at in rows:
                row = dict(json.loads(payload), merchant_id=key)
                row["level"] = contact_level(row)
                if action:
                    role = REVIEW_ACTIONS[action]
                    level = "S" if role in {"A1", "A2"} else "B" if role == "B1" else "C" if role else "D"
                    row.update(review_action=action, reviewer=reviewer, review_provenance=provenance,
                               reviewed_at=at, level=level,
                               status="verified" if role else "review_required")
                    if role:
                        row.update(role=role, purpose="Official hotline" if role == "C1" else PURPOSES[role])
                evidence.append(row)
            return evidence

    def dashboard(self):
        with _connect(self.path) as db:
            counts = dict(db.execute("SELECT status,COUNT(*) FROM research_jobs GROUP BY status"))
            metrics = db.execute("SELECT SUM(seconds),SUM(failures),SUM(blocked) FROM research_jobs").fetchone()
            logs = db.execute("SELECT created,message FROM research_history ORDER BY id DESC LIMIT 50").fetchall()
        return counts, tuple(value or 0 for value in metrics), list(reversed(logs))

    def engine_inventory(self, endpoint):
        cached = self._engine_inventory.get(endpoint)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
        config_url = endpoint.removesuffix("/search") + "/config"
        with build_opener(_SameHostRedirectHandler()).open(config_url, timeout=4) as response:
            payload = response.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024:
            raise ValueError("Cấu hình SearXNG vượt 1 MB.")
        config = json.loads(payload)
        if not isinstance(config, dict) or not isinstance(config.get("engines"), list):
            raise ValueError("SearXNG không công bố danh sách engine.")
        engines = sorted({item["name"] for item in config["engines"]
                          if isinstance(item, dict) and item.get("enabled")
                          and isinstance(item.get("name"), str) and "," not in item["name"]
                          and {"general", "web"}.issubset(item.get("categories") or ())})
        if not engines:
            raise EnrichmentError("SearXNG chưa bật engine tìm kiếm web tổng quát.")
        with _connect(self.path) as db:
            db.executemany("INSERT OR IGNORE INTO research_engine_health(endpoint,engine) VALUES (?,?)",
                           [(endpoint, engine) for engine in engines])
        self._engine_inventory[endpoint] = (time.monotonic() + 300, engines)
        return engines

    def engine_health(self, endpoint):
        with _connect(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM research_engine_health WHERE endpoint=? ORDER BY engine", (endpoint,)
            )]

    def _engine_counter(self, endpoint, engine, *, latency=0, useful=0, hit=False, error=""):
        retry = 0
        if error:
            restricted = re.search(r"captcha|denied|refus|forbidden|429|rate|limit|too many requests|blocked|suspend|403|401",
                                   error, re.I)
            retry = time.time() + (3600 if restricted else 120)
        with _connect(self.path) as db:
            db.execute("""UPDATE research_engine_health SET ok=ok+?,failed=failed+?,
                latency=CASE WHEN ? THEN latency ELSE ? END,useful=useful+?,hits=hits+?,
                retry_at=CASE WHEN ? THEN retry_at ELSE ? END,reason=CASE WHEN ? THEN reason ELSE ? END
                WHERE endpoint=? AND engine=?""",
                (int(not error and not hit), int(bool(error)), hit, latency, useful, hit,
                 hit, retry, hit, error[:350], endpoint, engine))

    def _request_search(self, endpoint, query, stop, progress=None, *, engine):
        with _connect(self.path) as db:
            cooldown = db.execute(
                "SELECT reason FROM research_provider_cooldown WHERE endpoint=? AND retry_at>?",
                (endpoint, time.time()),
            ).fetchone()
        if cooldown:
            raise SourceBlocked(cooldown[0])
        req = Request(endpoint + "?" + urlencode({"q": query, "format": "json", "engines": engine}),
                      headers={"User-Agent": "SOLASO-Merchant-Research/1.0"})
        try:
            for attempt in range(2):
                self.enrichment.wait_for_host(urlsplit(endpoint).hostname, 2, stop)
                if progress is not None:
                    progress["provider_http_requests"] = progress.get("provider_http_requests", 0) + 1
                try:
                    with build_opener(_SameHostRedirectHandler()).open(req, timeout=8) as response:
                        payload = response.read(1024 * 1024 + 1)
                    break
                except (URLError, TimeoutError) as exc:
                    transient = (exc.code in {502, 504} if isinstance(exc, HTTPError)
                                 else isinstance(getattr(exc, "reason", exc), TimeoutError))
                    if attempt or not transient or stop.wait(1):
                        raise
        except HTTPError as exc:
            if exc.code not in {401, 403, 429, 503}:
                raise
            value = exc.headers.get("Retry-After", "")
            try:
                delay = int(value) if value.isdecimal() else parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                delay = 0
            reason = f"SearXNG HTTP {exc.code}. Nguồn tạm ngừng theo giới hạn truy cập."
            with _connect(self.path) as db:
                db.execute("INSERT OR REPLACE INTO research_provider_cooldown VALUES (?,?,?)",
                           (endpoint, time.time() + max(60, delay), reason))
            raise SourceBlocked(reason) from exc
        if len(payload) > 1024 * 1024:
            raise ValueError("Phản hồi SearXNG vượt 1 MB.")
        data = json.loads(payload)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("SearXNG không trả về danh sách kết quả JSON.")
        issues = [": ".join(map(str, issue)) if isinstance(issue, (list, tuple)) else str(issue)
                  for issue in data.get("unresponsive_engines", [])][:10]
        engines = sorted({str(engine) for item in data["results"] if isinstance(item, dict)
                          for engine in item.get("engines", [])})
        if progress is not None:
            progress.update(provider_engines=engines, provider_issues=issues)
        if issues:
            raise EnrichmentError("SearXNG: " + "; ".join(issues))
        if engines and engine not in engines:
            raise EnrichmentError(f"SearXNG không trả kết quả từ engine yêu cầu: {engine}")
        return list(dict.fromkeys(
            url for item in data["results"][:10]
            if isinstance(item, dict) and (url := clean_url(item.get("url")))
        ))

    def _search_engine(self, endpoint, engine, query, stop, progress, *, probe=False, relevant=None):
        def request():
            started = time.monotonic()
            try:
                links = self._request_search(endpoint, query, stop, progress, engine=engine)
            except (OSError, ValueError, EnrichmentError) as exc:
                if not stop.is_set():
                    self._engine_counter(endpoint, engine, latency=time.monotonic() - started, error=str(exc))
                    progress["provider_failures"] = progress.get("provider_failures", 0) + 1
                raise
            self._engine_counter(endpoint, engine, latency=time.monotonic() - started,
                                 useful=sum(bool(relevant(link)) for link in links) if relevant else 0)
            progress["provider_completed"] = progress.get("provider_completed", 0) + 1
            return links

        if probe:
            return request()
        metrics = {}
        links = self.cached(f"search:v2:{endpoint}:{engine}:{query}", request, metrics)
        if metrics.get("cache_hits"):
            self._engine_counter(endpoint, engine, hit=True)
        for key, count in metrics.items():
            name = f"provider_{key}"
            progress[name] = progress.get(name, 0) + count
        return links

    def search(self, endpoint, query, stop, progress=None, *, probe=False, relevant=None):
        endpoint = provider_endpoint(endpoint)
        if progress is None:
            progress = {}
        engines = self.engine_inventory(endpoint)
        health = {row["engine"]: row for row in self.engine_health(endpoint)}
        links, okay, issues = {}, [], []
        usable = 0
        for engine in engines:
            if stop.is_set():
                break
            row = health[engine]
            cooling = row["retry_at"] > time.time()
            if cooling:
                issues.append(f'{engine}: {row["reason"]}')
                if probe:
                    continue
                key = f"search:v2:{endpoint}:{engine}:{query}"
                with _connect(self.path) as db:
                    cached = db.execute("SELECT payload FROM research_cache WHERE cache_key=? AND fetched_at>=?",
                                        (key, time.time() - CACHE_SECONDS)).fetchone()
                if cached is None:
                    continue
                results = json.loads(cached[0])
                self._engine_counter(endpoint, engine, hit=True)
                progress["provider_cache_hits"] = progress.get("provider_cache_hits", 0) + 1
            else:
                try:
                    results = self._search_engine(endpoint, engine, query, stop, progress, probe=probe, relevant=relevant)
                except SourceBlocked:
                    raise
                except (OSError, ValueError, EnrichmentError) as exc:
                    issues.append(f"{engine}: {exc}")
                    continue
            usable += 1
            if not cooling:
                okay.append(engine)
            for link in results:
                parts = urlsplit(link)
                params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                          if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}]
                identity = (host_of(link), parts.port, parts.path.rstrip("/"), tuple(sorted(params)))
                links.setdefault(identity, link)
            if not probe and usable >= 2:
                break
        progress.update(provider_engines=okay, provider_issues=issues)
        if not usable and not stop.is_set():
            raise EnrichmentError("Không có engine khả dụng. " + "; ".join(issues))
        return list(links.values())

    def provider_health(self, endpoint):
        status = {}
        self.search(endpoint, "SearXNG", threading.Event(), status, probe=True)
        return status

    def _read_business_image(self, record, url, fetcher, stop):
        final, data = fetcher.fetch_business_image(url, self.enrichment, stop)
        text = ocr_business_text(data)
        # OCR is review evidence only. Do not persist recognized phone numbers or private text.
        if not re.search(r"franchise|partner|hotline|business|contact|nhượng quyền|liên hệ", text, re.I):
            return []
        return [dict(field="business_image", value=final, source_url=final, source_type="image",
                     evidence="Ảnh có tín hiệu liên hệ kinh doanh, cần đối chiếu thủ công.",
                     purpose="OCR review", role="D", branch="unknown", status="review_required",
                     publication_date=None, retrieved_at=now_iso(), verified_at=None, phone_type=None)]

    def research_one(self, key, mode, record, stop, fetcher, denied, pages, progress, busy):
        query_count, page_count = MODES[mode]
        name = str(record["title"])
        selected = set(record.get("_research_sources", DEFAULT_SOURCES))
        registry = set(os.environ.get("SOLASO_REGISTRY_HOSTS", "").casefold().split())
        news = set(os.environ.get("SOLASO_RESEARCH_HOSTS", "").casefold().split())
        directories = set(os.environ.get("SOLASO_DIRECTORY_HOSTS", "").casefold().split())
        recruitment = set(os.environ.get("SOLASO_RECRUITMENT_HOSTS", "").casefold().split())
        franchise = set(os.environ.get("SOLASO_FRANCHISE_HOSTS", "").casefold().split())
        associations = set(os.environ.get("SOLASO_ASSOCIATION_HOSTS", "").casefold().split())
        events = set(os.environ.get("SOLASO_EVENT_HOSTS", "").casefold().split())
        endpoint = configured_provider()
        if endpoint:
            try:
                endpoint = provider_endpoint(endpoint)
            except (ValueError, EnrichmentError) as exc:
                progress["provider_status"] = f"Cấu hình SearXNG không hợp lệ: {exc}"
                endpoint = ""
        seed = seed_website(record)
        if host_of(seed) in SOCIAL_HOSTS:
            seed = ""
        brand_slug = brand_name(name).replace(" ", "")

        def source_kind(url):
            host = host_of(url)
            if not host:
                return ""
            if host in SOCIAL_PLATFORMS:
                slug = urlsplit(url).path.strip("/").split("/")[0].lstrip("@")
                token = normalize(slug).replace(" ", "")
                matched = len(token) >= 5 and (token.startswith(brand_slug) or
                          any(token == "".join(brand_name(name).split()[:count])
                              for count in range(1, len(brand_name(name).split()) + 1)))
                return "indexed social" if matched and slug not in {"share", "login", "groups", "people", "profile.php"} else ""
            if host in SOCIAL_HOSTS:
                return ""
            if host in registry:
                return "registry"
            if host in recruitment:
                return "recruitment"
            if host in franchise:
                return "franchise reporting"
            if host in news:
                return "public reporting"
            if host in directories:
                return "public directory"
            if host in associations:
                return "association"
            if host in events:
                return "event directory"
            if (host == host_of(seed) or matches_brand_host(name, host)
                    or (len(brand_slug) >= 5 and brand_slug in host.split(".")[0])):
                return "official"
            return ""

        candidates = [(seed, "official")] if seed and "website" in selected else []
        for field in ("facebook", "instagram", "tiktok", "zalo_oa"):
            url = clean_url(record.get(field))
            if url and source_platform(url, "indexed social") in selected and source_kind(url):
                candidates.append((url, "indexed social"))
        failures = blocked = 0
        planned = list(research_queries(name, record.get("address"), selected))[:query_count]
        if planned and (not endpoint or endpoint in denied):
            self._query_result(key, "", "source_unavailable", {}, (0, 0))
        remaining_topics = iter(planned)
        queries_run = 0
        query_keys = set()
        seen = set()
        accepted = []
        successes = 0
        while len(seen) < page_count:
            if stop.is_set() or busy():
                break
            force_discovery = (mode == "Maximum Research" and (seen or not seed) and queries_run < len(planned))
            topic = (next(remaining_topics, None) if (not candidates or force_discovery)
                     and endpoint and endpoint not in denied else None)
            if topic:
                queries_run += 1
                previous = (progress.get("provider_http_requests", 0), progress.get("provider_cache_hits", 0))
                topic_key = " ".join(topic.casefold().split())
                if topic_key in query_keys:
                    self._query_result(key, topic, "duplicate", progress, previous)
                    continue
                query_keys.add(topic_key)
                progress["source"] = "SearXNG"
                try:
                    links = self.search(endpoint, topic, stop, progress, relevant=lambda url: bool(
                        (kind := source_kind(url)) and source_platform(url, kind) in selected))
                    provider_status = ("SearXNG dùng kết quả lưu sẵn trong thời gian chờ."
                                       if not progress.get("provider_engines") and progress.get("provider_issues")
                                       else "SearXNG đang hoạt động.")
                    progress.update(search_errors=0, provider_status=provider_status)
                except (OSError, ValueError, EnrichmentError) as exc:
                    failures += 1
                    code = getattr(exc, "code", None)
                    if code in {401, 403, 429} or isinstance(exc, SourceBlocked):
                        denied.add(endpoint)
                        blocked += 1
                    progress["search_errors"] = progress.get("search_errors", 0) + 1
                    if progress["search_errors"] >= 2:
                        denied.add(endpoint)
                    progress["provider_status"] = f"SearXNG gặp lỗi: {exc}"
                    self.log(f"SearXNG: {exc}", key)
                    self._query_result(key, topic, source_failure_kind(exc, provider=True), progress, previous)
                    if candidates:
                        denied.add(endpoint)
                        continue
                    break
                found_candidates = [(url, kind) for url in links if (kind := source_kind(url))
                                    and source_platform(url, kind) in selected]
                candidates.extend(found_candidates)
                candidates.sort(key=lambda item: (
                    {"official": 0, "official social": 0, "image": 2, "registry": 2, "franchise reporting": 2,
                     "indexed social": 3, "recruitment": 4, "public reporting": 4,
                     "public directory": 5, "association": 4, "event directory": 4}[item[1]]
                    + int(item[1] == "official" and host_of(item[0]) != host_of(seed)),
                    not bool(re.search(r"contact|lien-he|nhuong-quyen|franchise|doi-tac", item[0], re.I)),
                ))
                discovered = progress.setdefault("provider_discovered", set())
                new_urls = len({url for url, _ in found_candidates if url != seed and url not in discovered})
                self._query_result(key, topic, "results" if found_candidates else "no_result", progress,
                                   previous, len({url for url, _ in found_candidates}), new_urls)
                for url, kind in found_candidates:
                    if url != seed and url not in discovered:
                        self.log(f"URL ứng viên | {url}", key)
                        self._source_status(key, url, kind, "discovered")
                        discovered.add(url)
                continue
            if not candidates:
                break
            url, kind = candidates.pop(0)
            host = host_of(url)
            if url in seen:
                continue
            pause = "Nguồn tạm dừng trong phiên" if host in denied else self._source_pause(host)
            if pause:
                self._source_status(key, url, kind, "paused", pause)
                continue
            if source_platform(url, kind) not in selected:
                continue
            seen.add(url)
            progress["source"] = url
            self.log(f"{name} | {url}", key)
            try:
                from_pages = url in pages
                def extract():
                    if kind == "image":
                        return self._read_business_image(record, url, fetcher, stop), [], [], 0, {}
                    if url not in pages:
                        pages[url] = fetcher.fetch(url, self.enrichment, stop)
                        if len(pages) > 16:
                            pages.pop(next(iter(pages)))
                    final, body = pages[url]
                    if kind in {"official social", "indexed social"} and (
                        re.search(r"/(?:login|signin|auth)(?:/|$)", urlsplit(final).path, re.I)
                        or re.search(r"<title[^>]*>\s*(?:log\s*in|sign\s*in|đăng nhập)", body, re.I)
                    ):
                        raise SourceBlocked("Nguồn yêu cầu đăng nhập.")
                    audit = {}
                    rows = findings(record, final, body, kind, audit)
                    parser = ResearchParser()
                    parser.feed(body)
                    rejected = sum(bool(re.search(r"\d[\s.()-]*\d[\s.()-]*\d|[\w.+-]+@", block))
                                   for block in parser.text if kind == "recruitment" or EXCLUDED_CONTACT.search(block))
                    links = []
                    if kind == "official" and (rows or (seed and host_of(final) == host_of(seed))):
                        for href in parser.links:
                            link = clean_url(urljoin(final, href))
                            if (link and host_of(link) == host_of(final)
                                    and re.search(r"contact|lien-he|nhuong-quyen|franchise|tuyen-dung|khai-truong|doi-tac|khuyen-mai|promot|tin-tuc|news", link, re.I)):
                                links.append(link)
                    prioritized = sorted(dict.fromkeys(links), key=lambda link: not bool(
                        re.search(r"contact|lien-he|nhuong-quyen|franchise|doi-tac", link, re.I)
                    ))
                    images = []
                    if "image" in selected and kind == "official" and rows:
                        for source, alt in parser.business_images:
                            image_url = clean_url(urljoin(final, source))
                            if image_url and host_of(image_url) == host_of(final) and CONTACT_PATH.search(normalize(alt).replace(" ", "-")):
                                images.append(image_url)
                    if kind == "official" and any(row["field"] == "website" and row["status"] == "verified" for row in rows):
                        for href, label in parser.link_labels:
                            link = clean_url(urljoin(final, href))
                            if link and host_of(link) != host_of(final) and (
                                category := source_kind(link)
                            ) in {"recruitment", "registry", "public reporting", "franchise reporting",
                                  "public directory", "association", "event directory"}:
                                if label.strip() and source_platform(link, category) in selected:
                                    prioritized.append(link)
                    return rows, prioritized[:page_count], images[:1], rejected, audit

                identity = json.dumps([name, record.get("address"), record.get("website"),
                                       record.get("tax_code")], ensure_ascii=False)
                misses = progress.get("cache_misses", 0)
                found, follow, images, rejected, audit = self.cached(
                    f"evidence:v7:{key}:{identity}:{kind}:{url}:{'image' in selected}", extract, progress)
                cache_used = from_pages or progress.get("cache_misses", 0) == misses
                found = [dict(row, branch_id=str(record.get("_master_id") or key)
                              if row["branch"] == "branch" else "") for row in found]
                for row in found:
                    row["source_platform"] = source_platform(row["source_url"], kind)
                direct = any(row["field"] in DIRECT_FIELDS and contact_level(row) != "D" for row in found)
                outcome = "qualifying_contact" if direct else audit.get("identity", "identity_unconfirmed")
                if not direct and outcome in {"branch_match", "branch_unconfirmed"}:
                    outcome = "no_qualifying_contact"
                self._source_status(key, url, kind, "evidence" if found else "unverified",
                                    f"{'Cache · ' if cache_used else ''}{outcome} · Đoạn liên hệ bị loại: {rejected}",
                                    attempted=not cache_used)
                if not found:
                    progress.setdefault("unverified_source_urls", set()).add(url)
                    self.log(f"Chưa đủ bằng chứng | {url}", key)
                self.save_evidence(key, found)
                successes += bool(found)
                accepted.extend(found)
                qualifying = [row for row in accepted if row["field"] in DIRECT_FIELDS
                              and contact_level(row) in {"S", "A", "B"}]
                independent = any(
                    owner["role"] in {"A1", "A2"} and partner["role"] in {"B1", "B2"}
                    and host_of(owner["source_url"]) != host_of(partner["source_url"])
                    and (owner["field"], owner["value"]) != (partner["field"], partner["value"])
                    for owner in qualifying for partner in qualifying
                )
                if sufficient_evidence(mode, accepted) and (mode != "Maximum Research" or
                        not endpoint or independent):
                    break
                followed = [(link, (source_kind(link) or kind) if host_of(link) != host else kind) for link in follow]
                for link, category in followed + [(link, "image") for link in images]:
                    if link not in seen and source_platform(link, category) in selected:
                        self._source_status(key, link, category, "discovered")
                        candidates.append((link, category))
                if kind == "official" and mode != "Quick Search":
                    for row in found:
                        if row["field"] not in {"facebook", "zalo_oa", "social"} or contact_level(row) == "D":
                            continue
                        link = clean_url(row["value"])
                        if link and host_of(link) in SOCIAL_PLATFORMS:
                            candidates = [(item, category) for item, category in candidates if item != link]
                            if source_platform(link, "official social") in selected:
                                self._source_status(key, link, "official social", "discovered")
                                candidates.append((link, "official social"))
            except (OSError, ValueError, EnrichmentError) as exc:
                restriction = isinstance(exc, (SourceBlocked, SourceDisallowed))
                if isinstance(exc, SourceBlocked):
                    self._source_pause(host, str(exc))
                if kind != "image" or restriction:
                    denied.add(host)
                self._source_status(key, url, kind, "blocked" if restriction else "failed",
                                    f"{source_failure_kind(exc)} · {exc}",
                                    attempted=True)
                failures += 1
                blocked += isinstance(exc, (SourceBlocked, SourceDisallowed))
                self.log(f"{host}: {exc}", key)
        return failures, blocked, successes

    def run(self, stop, progress, *, fetcher=None, busy=lambda: False, resource_check=None):
        if not WORKER_LOCK.acquire(blocking=False):
            raise RuntimeError("Deep Search đã có worker đang chạy.")
        lease = None
        try:
            lease = SourceLease(Path(self.path).with_name(Path(self.path).name + ".research.lock"))
            if self.master is not None and not stop.is_set():
                try:
                    self.master.sync_research(self.path)
                except (sqlite3.Error, OSError) as exc:
                    self.log(f"Merchant catalog sync is pending: {exc}")
            fetcher = fetcher or PublicWebsiteFetcher()
            denied, pages = set(), {}
            process = psutil.Process()
            process.cpu_percent()
            with _connect(self.path) as db:
                db.execute("UPDATE research_jobs SET status='pending' WHERE status='running'")
            while not stop.is_set() and not progress.get("pause_requested"):
                if busy():
                    progress["source"] = "Đã tạm dừng."
                    break
                reason = (research_pressure(self.path, progress) if resource_check is None
                          else "" if resource_check() else "Đang chờ tài nguyên.")
                progress["wait_reason"] = reason
                if reason:
                    stop.wait(3)
                    continue
                job = self.claim()
                if not job:
                    progress["source"] = "Đã xử lý hết hàng đợi."
                    break
                key, mode, payload = job
                record = json.loads(payload)
                progress.update(merchant=record["title"], source="Đang chuẩn bị nguồn")
                started = time.monotonic()
                failures, blocked, successes = self.research_one(
                    key, mode, record, stop, fetcher, denied, pages, progress, busy
                )
                status = "pending" if stop.is_set() or busy() else (
                    "done" if successes else "failed" if failures else "unavailable"
                )
                elapsed = time.monotonic() - started
                write_started = time.monotonic()
                with _connect(self.path) as db:
                    db.execute("""UPDATE research_jobs SET status=?,finished=?,seconds=seconds+?,
                        failures=failures+?,blocked=blocked+? WHERE merchant_id=?""",
                        (status, time.time(), elapsed, failures, blocked, key))
                self.log(f"{record['title']} | {status} | {elapsed:.2f}s", key)
                if self.master is not None and status != "pending":
                    try:
                        self.master.sync_research(self.path, key)
                    except (sqlite3.Error, OSError) as exc:
                        self.log(f"Merchant catalog sync is pending: {exc}", key)
                progress["cpu"] = process.cpu_percent()
                progress["peak_ram"] = max(progress.get("peak_ram", 0), process.memory_info().rss)
                progress["write_seconds"] = time.monotonic() - write_started
                if status == "pending":
                    break
            if progress.get("pause_requested"):
                progress["source"] = "Đã tạm dừng sau doanh nghiệp hiện tại."
        finally:
            progress["merchant"] = ""
            if lease is not None:
                lease.close()
            WORKER_LOCK.release()

    def retry_failed(self):
        with _connect(self.path) as db:
            db.execute("UPDATE research_jobs SET status='pending' WHERE status IN ('failed','unavailable')")
