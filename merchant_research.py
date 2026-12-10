"""Resumable public-source merchant research on the enrichment SQLite database."""

import json
import os
import re
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener

import psutil

from convert import SOURCE_FIELDS
from enrichment_queue import (
    EnrichmentError, EnrichmentQueue, PublicWebsiteFetcher, SourceBlocked, SourceDisallowed,
    _PageParser, _SameHostRedirectHandler, _connect, _normalize_phone, _stable_merchant_key,
    _validate_public_https_url,
)


MODES = {"Quick Search": (1, 1), "Deep Search": (3, 4), "Maximum Research": (5, 8)}
RANK = {mode: index for index, mode in enumerate(MODES, 1)}
CACHE_SECONDS = 24 * 3600
CONTACT_FIELDS = {"phone", "emails", "website", "facebook", "zalo", "zalo_oa", "social"}
JOB_FIELDS = set(SOURCE_FIELDS.values()) | {
    "place_id", "data_id", "cid", "phone_type", "zalo", "emails_other", "hotline",
    "facebook", "instagram", "linkedin", "tiktok", "youtube", "x",
    "status", "_geo_cell", "_grid_cell", "_enrichment_checked_at", "_enrichment_sources",
}
PURPOSES = {
    "A1": "Published owner business contact", "A2": "Authorized management",
    "B1": "Partnership or franchise", "B2": "Business development or marketing",
    "C1": "Store contact", "C2": "Booking or customer service", "D": "Unknown",
}
ROLE_RULES = (
    ("A1", r"owner.{0,20}business contact|liên hệ công việc.{0,20}chủ (?:quán|doanh nghiệp)"),
    ("A2", r"authorized manager|quản lý được ủy quyền"),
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
}
SOCIAL_HOSTS = {"facebook.com", "zalo.me", "oa.zalo.me", "instagram.com", "tiktok.com",
                "youtube.com", "linkedin.com"}
WORKER_LOCK = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(value):
    text = unicodedata.normalize("NFD", str(value or "").casefold()).replace("đ", "d")
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c))))


def brand_name(value):
    return normalize(re.split(r"\s+[-–|•·]\s+", value or "")[0])


def scanner_busy():
    return any((item.info["name"] or "").casefold() == "google-maps-scraper.exe"
               for item in psutil.process_iter(["name"]))


def resources_available():
    memory = psutil.virtual_memory()
    return memory.available >= max(2 * 1024**3, memory.total * .12) and psutil.cpu_percent() < 95


def clean_url(value):
    try:
        parts = urlsplit(str(value or "").strip())
        host = parts.hostname or ""
        if parts.scheme == "https" and host and not parts.username and not parts.password:
            return urlunsplit(parts._replace(fragment=""))
    except ValueError:
        pass
    return ""


def host_of(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def seed_website(record):
    value = str(record.get("website") or "").strip()
    if value.lower().startswith("http://"):
        value = "https://" + value[7:]
    return clean_url(value)


class ResearchParser(_PageParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.in_title = False
        self.dates = []
        self.anchor = None
        self.link_labels = []

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        attrs = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"].strip(), [])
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

    def handle_data(self, data):
        super().handle_data(data)
        if self.in_title:
            self.title.append(data)
        if self.anchor:
            self.anchor[1].append(data.strip())


def findings(record, url, html, kind):
    parser = ResearchParser()
    parser.feed(html)
    title = " ".join(parser.title).strip()[:300]
    text = normalize(" ".join(parser.text))
    brand = brand_name(record.get("title"))
    street = normalize(str(record.get("address") or "").split(",")[0])
    branch = bool(re.match(r"\d", street) and len(street.split()) >= 3 and f" {street} " in f" {text} ")
    if not brand or not (
        f" {brand} " in f" {normalize(title)} " or (kind == "official" and f" {brand} " in f" {text} ")
    ):
        return []
    seeded = host_of(url) == host_of(seed_website(record))
    published = next((value[:10] for value in parser.dates
                      if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.*)?", value)), None)
    if published:
        try:
            published = date.fromisoformat(published).isoformat()
        except ValueError:
            published = None
    rows = []

    def add(field, value, evidence, purpose="", role="D", status="verified"):
        rows.append(dict(field=field, value=value, source_url=url, source_type=kind,
                         publication_date=published, verified_at=now_iso(), evidence=evidence[:350],
                         purpose=purpose, role=role, branch="branch" if branch else "brand",
                         status=status))

    if kind == "registry":
        if not branch:
            return rows
        for field, label, pattern in (
            ("tax_code", r"mã số thuế|tax code", r"\d{10}(?:-\d{3})?"),
            ("legal_name", r"tên pháp lý|tên doanh nghiệp|legal name", r"[^\n]{3,180}"),
            ("registered_activity", r"ngành nghề chính|registered activity", r"[^\n]{3,180}"),
        ):
            match = re.search(rf"(?im)^\s*(?:{label})\s*:\s*({pattern})\s*$",
                              "\n".join(parser.text))
            if match:
                add(field, match[1], match[0])
        return rows

    if not (branch or (kind == "official" and seeded)):
        return rows
    for field, pattern in ACTIVITY.items():
        if re.search(pattern, title, re.I) and (
                not published or date.fromisoformat(published) >= date.today() - timedelta(days=365)):
            add(field, title, title)
    if kind != "official" or re.search(ACTIVITY["recruitment"], title + " " + url, re.I):
        return rows
    add("website", urlunsplit(urlsplit(url)._replace(path="", query="", fragment="")), title)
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
        if host == "facebook.com":
            add("facebook", link, f"{title} links to {link}")
        elif host == "oa.zalo.me" or (
            host == "zalo.me" and re.search(r"zalo\s*oa|official account", label, re.I)
            and not re.fullmatch(r"\+?\d{8,12}", path)
        ):
            add("zalo_oa", link, f"{title} publishes an official account link")
        elif host == "zalo.me" and (
            not re.fullmatch(r"\+?\d{8,12}", path)
            or re.search(r"zalo.{0,24}(?:business|cửa hàng|cskh|đặt bàn|nhượng quyền)", label, re.I)
        ):
            add("zalo", link, f"{title} publishes {link}", "Public business link")
        elif host in SOCIAL_HOSTS - {"zalo.me"}:
            add("social", link, f"{title} links to {link}")

    # Role and contact must be stated together in the same short text block.
    mailbox = r"(?:info|contact|hello|support|sales|marketing|booking|franchise|partner|office|cs[kk]h|lienhe|admin)(?:[._+-].*)?"
    brand_slug = "".join(brand.split()[:3])
    for chunk in parser.text:
        if len(chunk) > 350 or re.search(r"personal|cá nhân|ứng viên|tuyển dụng|recruit|whatsapp cá nhân", chunk, re.I):
            continue
        role_text = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+", "", chunk)
        role = next((code for code, pattern in ROLE_RULES if re.search(pattern, role_text, re.I)), "D")
        business = role != "D" or re.search(
            r"hotline|business|cửa hàng|liên hệ|contact|điện thoại|email", chunk, re.I
        )
        if not business:
            continue
        for value in re.findall(r"(?:\+?84|0)(?:[ .()-]*\d){8,10}(?!\d)", chunk):
            phone = _normalize_phone(value)
            if phone and (role not in {"A1", "A2"} or branch):
                add("phone", phone[0], chunk, PURPOSES[role], role)
        for value in re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", chunk):
            # Generic business mailboxes; a named individual's address is left out.
            local = value.split("@")[0]
            brand_mailbox = (len(brand_slug) >= 5 and normalize(local).replace(" ", "").startswith(brand_slug)
                             and re.match(r"\s*(?:e-?mail|liên hệ)\s*:", chunk, re.I))
            if (re.fullmatch(mailbox, local, re.I) or brand_mailbox) and (role not in {"A1", "A2"} or branch):
                add("emails", value.lower(), chunk, PURPOSES[role], role)
    for href, label in parser.link_labels:
        if href.lower().startswith("mailto:"):
            email = urlsplit(href).path.lower()
            if re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", email) and re.fullmatch(mailbox, email.split("@")[0], re.I):
                if not any(row["field"] == "emails" and row["value"] == email for row in rows):
                    add("emails", email, f"{title} publishes a business mail link", PURPOSES["D"])
        if href.lower().startswith("tel:") and re.search(
                r"hotline|store|cửa hàng|business|booking|đặt bàn|customer service|cskh", label, re.I
        ) and not re.search(r"personal|cá nhân|recruit|tuyển dụng", label, re.I):
            phone = _normalize_phone(href[4:])
            if phone and not any(row["field"] == "phone" and row["value"] == phone[0] for row in rows):
                role = next((code for code, pattern in ROLE_RULES if re.search(pattern, label, re.I)), "D")
                if role not in {"A1", "A2"} or branch:
                    add("phone", phone[0], label, PURPOSES[role], role)
    return rows


class ResearchQueue:
    def __init__(self, path):
        self.path = path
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
                CREATE TABLE IF NOT EXISTS research_history (
                    id INTEGER PRIMARY KEY, created REAL NOT NULL, merchant_id TEXT, message TEXT NOT NULL
                );
                CREATE VIEW IF NOT EXISTS research_business_contacts AS SELECT * FROM research_evidence
                    WHERE field IN ('phone','emails','website','facebook','zalo','zalo_oa','social');
            """)

    def existing_merchants(self):
        with _connect(self.path) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM enrichment_tasks")]

    def enqueue(self, records, quantity, mode, selection="all"):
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
                              for field in ("place_id", "data_id", "cid") if record.get(field)]
                canonical = {row[0] for alias in source_ids for row in db.execute(
                    "SELECT merchant_id FROM research_aliases WHERE source_id=?", (alias,)
                )}
                if len(canonical) == 1:
                    key = canonical.pop()
                old = db.execute("SELECT mode,status FROM research_jobs WHERE merchant_id=?", (key,)).fetchone()
                if old or not canonical:
                    db.executemany("INSERT OR IGNORE INTO research_aliases VALUES (?,?)",
                                   ((alias, key) for alias in source_ids))
                if old and (old[1] != "done" or selection == "unresearched" or RANK[old[0]] >= RANK[mode]):
                    continue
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

    def cached(self, key, load):
        with _connect(self.path) as db:
            row = db.execute("SELECT payload FROM research_cache WHERE cache_key=? AND fetched_at>=?",
                             (key, time.time() - CACHE_SECONDS)).fetchone()
        if row:
            return json.loads(row[0])
        result = load()
        with _connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO research_cache VALUES (?,?,?)",
                       (key, json.dumps(result, ensure_ascii=False), time.time()))
        return result

    def claim(self):
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT merchant_id,mode,payload FROM research_jobs
                WHERE status='pending' ORDER BY created LIMIT 1""").fetchone()
            if row:
                db.execute("UPDATE research_jobs SET status='running',attempts=attempts+1 WHERE merchant_id=?",
                           (row[0],))
        return row

    def save_evidence(self, key, rows):
        with _connect(self.path) as db:
            db.executemany("INSERT OR REPLACE INTO research_evidence VALUES (?,?,?,?,?)", (
                (key, row["field"], row["value"], row["source_url"], json.dumps(row, ensure_ascii=False))
                for row in rows
            ))

    def jobs(self, *, completed=False):
        with _connect(self.path) as db:
            return [(key, mode, status, json.loads(payload), seconds, failures, blocked)
                    for key, mode, status, payload, seconds, failures, blocked in db.execute(
                "SELECT merchant_id,mode,status,payload,seconds,failures,blocked FROM research_jobs "
                + ("WHERE status='done' " if completed else "") + "ORDER BY created")]

    def evidence(self):
        with _connect(self.path) as db:
            return [dict(json.loads(payload), merchant_id=key) for key, payload in db.execute(
                "SELECT merchant_id,payload FROM research_evidence ORDER BY merchant_id,field,value")]

    def dashboard(self):
        with _connect(self.path) as db:
            counts = dict(db.execute("SELECT status,COUNT(*) FROM research_jobs GROUP BY status"))
            metrics = db.execute("SELECT SUM(seconds),SUM(failures),SUM(blocked) FROM research_jobs").fetchone()
            logs = db.execute("SELECT created,message FROM research_history ORDER BY id DESC LIMIT 50").fetchall()
        return counts, tuple(value or 0 for value in metrics), list(reversed(logs))

    def search(self, endpoint, query, stop):
        parts = urlsplit(endpoint)
        if (parts.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parts.scheme not in {"http", "https"}):
            _validate_public_https_url(endpoint)
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("Configure a SearXNG search endpoint without credentials or query parameters.")

        def request():
            self.enrichment.wait_for_host(parts.hostname, 2, stop)
            req = Request(endpoint + "?" + urlencode({"q": query, "format": "json"}),
                          headers={"User-Agent": "SOLASO-Merchant-Research/1.0"})
            with build_opener(_SameHostRedirectHandler()).open(req, timeout=10) as response:
                payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError("SearXNG response exceeds 1 MB.")
            return list(dict.fromkeys(
                url for item in json.loads(payload).get("results", [])[:10]
                if (url := clean_url(item.get("url")))
            ))

        return self.cached(f"search:{endpoint}:{query}", request)

    def research_one(self, key, mode, record, stop, fetcher, denied, pages, progress, busy):
        query_count, page_count = MODES[mode]
        name = str(record["title"])
        base = f'{name} {record.get("address") or ""}'.strip()
        topics = ("liên hệ website chính thức", "nhượng quyền hợp tác", "khai trương tuyển dụng",
                  "mã số thuế đăng ký doanh nghiệp", "ưu đãi mở rộng")
        registry = set(os.environ.get("SOLASO_REGISTRY_HOSTS", "").casefold().split())
        news = set(os.environ.get("SOLASO_RESEARCH_HOSTS", "").casefold().split())
        endpoint = os.environ.get("SOLASO_SEARXNG_URL", "").strip()
        seed = seed_website(record)
        if host_of(seed) in SOCIAL_HOSTS:
            seed = ""
        candidates = [(seed, "official")] if seed else []
        failures = blocked = 0
        if endpoint and endpoint not in denied:
            for topic in topics[:query_count]:
                if stop.is_set() or busy():
                    break
                progress["source"] = "SearXNG"
                try:
                    links = self.search(endpoint, f"{base} {topic}", stop)
                except (OSError, ValueError, EnrichmentError) as exc:
                    failures += 1
                    code = getattr(exc, "code", None)
                    if code in {401, 403, 429} or isinstance(exc, SourceBlocked):
                        denied.add(endpoint)
                        blocked += 1
                    self.log(f"SearXNG: {exc}", key)
                    break
                brand_slug = brand_name(name).replace(" ", "")
                for url in links:
                    host = host_of(url)
                    if host in SOCIAL_HOSTS or not host:
                        continue
                    if host in registry:
                        candidates.append((url, "registry"))
                    elif host in news:
                        candidates.append((url, "public reporting"))
                    elif host == host_of(seed) or (len(brand_slug) >= 5 and brand_slug in host.split(".")[0]):
                        candidates.append((url, "official"))
        seen = set()
        successes = 0
        while candidates and len(seen) < page_count:
            if stop.is_set() or busy():
                break
            url, kind = candidates.pop(0)
            host = host_of(url)
            if url in seen or host in denied:
                continue
            seen.add(url)
            progress["source"] = url
            self.log(f"{name} | {host}", key)
            try:
                def extract():
                    if url not in pages:
                        pages[url] = fetcher.fetch(url, self.enrichment, stop)
                        if len(pages) > 16:
                            pages.pop(next(iter(pages)))
                    final, body = pages[url]
                    rows = findings(record, final, body, kind)
                    parser = ResearchParser()
                    parser.feed(body)
                    links = []
                    if rows and kind == "official":
                        for href in parser.links:
                            link = clean_url(urljoin(final, href))
                            if (link and host_of(link) == host_of(final)
                                    and re.search(r"contact|lien-he|nhuong-quyen|franchise|tuyen-dung|khai-truong|doi-tac|khuyen-mai|promot|tin-tuc|news", link, re.I)):
                                links.append(link)
                    return rows, list(dict.fromkeys(links))[:page_count]

                identity = json.dumps([name, record.get("address"), record.get("website")], ensure_ascii=False)
                found, follow = self.cached(f"evidence:v1:{key}:{identity}:{kind}:{url}", extract)
                self.save_evidence(key, found)
                successes += 1
                candidates.extend((link, kind) for link in follow)
            except (OSError, ValueError, EnrichmentError) as exc:
                denied.add(host)
                failures += 1
                blocked += isinstance(exc, (SourceBlocked, SourceDisallowed))
                self.log(f"{host}: {exc}", key)
        return failures, blocked, successes

    def run(self, stop, progress, *, fetcher=None, busy=scanner_busy, resource_check=resources_available):
        if not WORKER_LOCK.acquire(blocking=False):
            raise RuntimeError("A Deep Search worker is already running.")
        try:
            fetcher = fetcher or PublicWebsiteFetcher()
            denied, pages = set(), {}
            process = psutil.Process()
            process.cpu_percent()
            with _connect(self.path) as db:
                db.execute("UPDATE research_jobs SET status='pending' WHERE status='running'")
            while not stop.is_set():
                if busy():
                    progress["source"] = "Paused for scanner"
                    break
                if not resource_check():
                    progress["source"] = "Waiting for CPU/RAM availability"
                    stop.wait(3)
                    continue
                job = self.claim()
                if not job:
                    progress["source"] = "Queue complete"
                    break
                key, mode, payload = job
                record = json.loads(payload)
                progress.update(merchant=record["title"], source="Preparing sources")
                started = time.monotonic()
                failures, blocked, successes = self.research_one(
                    key, mode, record, stop, fetcher, denied, pages, progress, busy
                )
                status = "pending" if stop.is_set() or busy() else (
                    "done" if successes else "failed" if failures else "unavailable"
                )
                elapsed = time.monotonic() - started
                with _connect(self.path) as db:
                    db.execute("""UPDATE research_jobs SET status=?,finished=?,seconds=seconds+?,
                        failures=failures+?,blocked=blocked+? WHERE merchant_id=?""",
                        (status, time.time(), elapsed, failures, blocked, key))
                self.log(f"{record['title']} | {status} | {elapsed:.2f}s", key)
                progress["cpu"] = process.cpu_percent()
                progress["peak_ram"] = max(progress.get("peak_ram", 0), process.memory_info().rss)
                if status == "pending":
                    break
        finally:
            progress["merchant"] = ""
            WORKER_LOCK.release()

    def retry_failed(self):
        with _connect(self.path) as db:
            db.execute("UPDATE research_jobs SET status='pending' WHERE status IN ('failed','unavailable')")
