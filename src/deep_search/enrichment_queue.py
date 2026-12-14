import hashlib
import html
import ipaddress
import json
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.robotparser import RobotFileParser


USER_AGENT = "SOLASO-MerchantEnrichment/1.0"
MAX_PAGE_BYTES = 1_000_000
REQUEST_TIMEOUT_SECONDS = 12
DEFAULT_HOST_DELAY_SECONDS = 2.0
MOBILE_PREFIXES = frozenset(
    {
        "032", "033", "034", "035", "036", "037", "038", "039",
        "052", "056", "058", "059", "070", "076", "077", "078",
        "079", "081", "082", "083", "084", "085", "086", "088",
        "089", "090", "091", "092", "093", "094", "096", "097",
        "098", "099",
    }
)
SOCIAL_HOSTS = {
    "facebook": ("facebook.com",),
    "instagram": ("instagram.com",),
    "tiktok": ("tiktok.com",),
    "linkedin": ("linkedin.com",),
    "youtube": ("youtube.com", "youtu.be"),
    "x": ("x.com", "twitter.com"),
    "zalo": ("zalo.me", "zaloapp.com"),
    "other_social": (
        "threads.net",
        "t.me",
        "telegram.me",
        "whatsapp.com",
        "wa.me",
        "pinterest.com",
        "line.me",
    ),
}
SOCIAL_FIELDS = tuple(SOCIAL_HOSTS)
MISSING_FIELD_SOURCES = {
    "phone": ("phone",),
    "phone_type": ("phone_type",),
    "zalo": ("zalo",),
    "website": ("website",),
    "email": ("emails", "email"),
    "hotline": ("hotline",),
    **{field: (field,) for field in SOCIAL_FIELDS},
}
CAPTCHA_PATTERN = re.compile(
    r"captcha|unusual traffic|automated queries|verify (?:that )?you are human",
    re.IGNORECASE,
)
_ACTIVE_ENRICHMENT_DATABASES = set()
_ACTIVE_ENRICHMENT_LOCK = threading.Lock()


class EnrichmentError(RuntimeError):
    pass


class SourceBlocked(EnrichmentError):
    pass


class SourceDisallowed(EnrichmentError):
    pass


def _present(value):
    return value is not None and bool(str(value).strip())


@contextmanager
def _connect(path):
    connection = sqlite3.connect(path, timeout=30)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _normalize_phone(value):
    if not _present(value):
        return None
    digits = re.sub(r"\D", "", str(value))
    if digits.startswith("0084"):
        digits = digits[2:]
    if digits.startswith("84"):
        local = "0" + digits[2:]
    elif digits.startswith("0"):
        local = digits
    else:
        return None
    if len(local) == 10 and local[:3] in MOBILE_PREFIXES:
        phone_type = "Di động"
    elif local.startswith("02") and len(local) in {10, 11}:
        phone_type = "Cố định"
    else:
        return None
    return f"+84{local[1:]}", phone_type, local


def _stable_merchant_key(record):
    for field in ("place_id", "data_id", "cid", "link"):
        value = str(record.get(field) or "").strip()
        if value:
            identity = f"{field}:{value}"
            break
    else:
        title = re.sub(r"\s+", " ", str(record.get("title") or "").strip()).casefold()
        address = re.sub(r"\s+", " ", str(record.get("address") or "").strip()).casefold()
        latitude = str(record.get("latitude") or "").strip()
        longitude = str(record.get("longitude") or "").strip()
        identity = f"fallback:{title}|{address}|{latitude}|{longitude}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _missing_fields(record):
    missing = []
    for destination, sources in MISSING_FIELD_SOURCES.items():
        if not any(_present(record.get(source)) for source in sources):
            missing.append(destination)
    return tuple(missing)


def _request_signature(record, fields):
    relevant = {
        "fields": fields,
        "website": str(record.get("website") or "").strip(),
        "phone": str(record.get("phone") or "").strip(),
        "zalo": str(record.get("zalo") or "").strip(),
    }
    return hashlib.sha256(
        json.dumps(relevant, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.text = []
        self._ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth += 1
        if tag == "a":
            href = attrs.get("href")
            if href:
                self.links.append(href.strip())

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data):
        if not self._ignored_depth and data.strip():
            self.text.append(data.strip())


def _host_matches(host, domain):
    return host == domain or host.endswith("." + domain)


def _validate_public_https_url(url):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise EnrichmentError("Chỉ chấp nhận website HTTPS công khai.")
    try:
        addresses = {
            ipaddress.ip_address(result[4][0])
            for result in socket.getaddrinfo(
                parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM
            )
        }
    except OSError as exc:
        raise EnrichmentError(f"Không phân giải được website: {exc}") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise EnrichmentError("Website trỏ tới địa chỉ mạng không công khai.")
    return parsed


class _SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        old = urllib.parse.urlsplit(request.full_url)
        new = urllib.parse.urlsplit(new_url)
        if old.hostname != new.hostname:
            raise EnrichmentError("Từ chối chuyển hướng sang website khác.")
        _validate_public_https_url(new_url)
        return super().redirect_request(
            request, response, code, message, headers, new_url
        )


class PublicWebsiteFetcher:
    def __init__(self):
        self._opener = urllib.request.build_opener(_SameHostRedirectHandler())
        self._robots_cache = {}

    def _request(
        self,
        url,
        queue,
        stop_event,
        max_bytes,
        delay=DEFAULT_HOST_DELAY_SECONDS,
    ):
        parsed = _validate_public_https_url(url)
        queue.wait_for_host(parsed.hostname, delay, stop_event)
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            },
        )
        try:
            with self._opener.open(
                request, timeout=REQUEST_TIMEOUT_SECONDS
            ) as response:
                if response.status in {403, 429}:
                    raise SourceBlocked(
                        f"Website refused access with HTTP {response.status}."
                    )
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise EnrichmentError("Trang vượt quá giới hạn đọc 1 MB.")
                return (
                    response.geturl(),
                    response.headers.get("Content-Type", ""),
                    body,
                )
        except urllib.error.HTTPError as exc:
            if exc.code in {403, 429}:
                raise SourceBlocked(
                    f"Website refused access with HTTP {exc.code}."
                ) from exc
            raise EnrichmentError(f"Website trả HTTP {exc.code}.") from exc
        except urllib.error.URLError as exc:
            raise EnrichmentError(f"Không đọc được website: {exc.reason}") from exc

    def _robots(self, website, queue, stop_event):
        parsed = urllib.parse.urlsplit(website)
        origin = f"https://{parsed.netloc}"
        robots_url = origin + "/robots.txt"
        if robots_url in self._robots_cache:
            return self._robots_cache[robots_url]
        try:
            _, _, body = self._request(
                robots_url, queue, stop_event, max_bytes=100_000
            )
        except EnrichmentError as exc:
            if "HTTP 404" in str(exc):
                parser = RobotFileParser()
                parser.set_url(robots_url)
                parser.parse([])
                self._robots_cache[robots_url] = parser
                return parser
            raise
        try:
            text = body.decode("utf-8", errors="replace")
        except UnicodeDecodeError as exc:
            raise EnrichmentError("robots.txt không đọc được.") from exc
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(text.splitlines())
        self._robots_cache[robots_url] = parser
        return parser

    def fetch(self, website, queue, stop_event):
        parsed = _validate_public_https_url(website)
        parser = self._robots(website, queue, stop_event)
        if not parser.can_fetch(USER_AGENT, website):
            raise SourceDisallowed("robots.txt không cho phép đọc trang này.")
        delay = parser.crawl_delay(USER_AGENT) or DEFAULT_HOST_DELAY_SECONDS
        final_url, content_type, body = self._request(
            website,
            queue,
            stop_event,
            max_bytes=MAX_PAGE_BYTES,
            delay=delay,
        )
        if "html" not in content_type.casefold():
            raise EnrichmentError("Nguồn không trả về HTML.")
        text = body.decode("utf-8", errors="replace")
        if CAPTCHA_PATTERN.search(text):
            raise SourceBlocked("Trang yêu cầu CAPTCHA hoặc xác minh truy cập.")
        return final_url, text


    def fetch_business_image(self, url, queue, stop_event):
        _validate_public_https_url(url)
        parser = self._robots(url, queue, stop_event)
        if not parser.can_fetch(USER_AGENT, url):
            raise SourceDisallowed("robots.txt không cho phép tải ảnh.")
        final, mime, data = self._request(
            url, queue, stop_event, max_bytes=1024 * 1024,
            delay=parser.crawl_delay(USER_AGENT) or DEFAULT_HOST_DELAY_SECONDS,
        )
        if mime.split(";", 1)[0].lower() not in {"image/png", "image/jpeg"}:
            raise EnrichmentError("OCR chỉ đọc ảnh PNG hoặc JPEG công khai.")
        return final, data


def _extract_website_findings(website, page_html):
    parser = _PageParser()
    parser.feed(page_html)
    visible_text = html.unescape(" ".join(parser.text))
    values = {}
    evidence = {}
    email_matches = sorted(
        {
            address.lower()
            for address in re.findall(
                r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
                visible_text,
            )
        }
    )
    email_matches.extend(
        sorted(
            {
                urllib.parse.unquote(urllib.parse.urlsplit(href).path).lower()
                for href in parser.links
                if urllib.parse.urlsplit(href).scheme.casefold() == "mailto"
                and re.fullmatch(
                    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
                    urllib.parse.unquote(
                        urllib.parse.urlsplit(href).path
                    ),
                )
            }
        )
    )
    email_matches = sorted(set(email_matches))
    if email_matches:
        values["emails"] = "; ".join(email_matches)
        evidence["email"] = website

    phones = []
    for href in parser.links:
        parsed_href = urllib.parse.urlsplit(href)
        if parsed_href.scheme.casefold() == "tel":
            phones.append(parsed_href.path)
    phones.extend(
        re.findall(r"(?:\+?84|0)(?:[\s().-]*\d){8,10}", visible_text)
    )
    normalized_phones = []
    for candidate in phones:
        normalized = _normalize_phone(candidate)
        if normalized and normalized[0] not in normalized_phones:
            normalized_phones.append(normalized[0])
    if normalized_phones:
        values["hotline"] = normalized_phones[0]
        evidence["hotline"] = website
        values["phone"] = normalized_phones[0]
        evidence["phone"] = website
        phone_type = _normalize_phone(normalized_phones[0])[1]
        values["phone_type"] = phone_type
        evidence["phone_type"] = website

    for href in parser.links:
        absolute = urllib.parse.urljoin(website, href)
        host = (urllib.parse.urlsplit(absolute).hostname or "").casefold()
        for field, domains in SOCIAL_HOSTS.items():
            if any(_host_matches(host, domain) for domain in domains):
                if field == "zalo":
                    values[field] = absolute
                elif field not in values:
                    values[field] = absolute
                evidence[field] = website
    return values, evidence


def enrich_record(record, fetcher, queue, stop_event):
    fields = _missing_fields(record)
    values = {}
    evidence = {}
    notes = []
    existing_phone = _normalize_phone(record.get("phone"))
    if existing_phone:
        values["phone_type"] = existing_phone[1]
        evidence["phone_type"] = "Source phone classified by Vietnamese numbering plan."
        if existing_phone[1] == "Di động" and not _present(record.get("zalo")):
            values["zalo"] = f"https://zalo.me/{existing_phone[2]}"
            evidence["zalo"] = (
                "Generated from source mobile number; potential link, unverified."
            )

    website = str(record.get("website") or "").strip()
    if website and not stop_event.is_set():
        cached = queue.cached_website(website)
        if cached:
            final_url = cached["final_url"]
            page_values = cached["findings"]["values"]
            page_evidence = cached["findings"]["evidence"]
        else:
            final_url, page_html = fetcher.fetch(website, queue, stop_event)
            page_values, page_evidence = _extract_website_findings(
                final_url, page_html
            )
            queue.cache_website(
                website, final_url, page_values, page_evidence
            )
        for field, value in page_values.items():
            sources = MISSING_FIELD_SOURCES.get(field, (field,))
            if any(_present(record.get(source)) for source in sources):
                continue
            if field not in values:
                values[field] = value
                evidence[field] = final_url
        notes.append(
            "Read one public page from the URL already present in the source; "
            "merchant ownership was not independently verified."
        )
        for field, source in page_evidence.items():
            if field in evidence and evidence[field] == final_url:
                continue
            if field in values and field not in evidence:
                evidence[field] = source
    elif not website:
        notes.append(
            "No source website URL was available; no search engine or paid API "
            "was used to discover one."
        )

    mobile = _normalize_phone(
        values.get("phone") or record.get("phone")
    )
    if mobile and mobile[1] == "Di động" and not _present(record.get("zalo")):
        values.setdefault("zalo", f"https://zalo.me/{mobile[2]}")
        evidence.setdefault(
            "zalo",
            "Generated from source mobile number; potential link, unverified.",
        )
    return {
        "values": values,
        "evidence": evidence,
        "notes": notes,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_url": website or "",
        "missing_fields": fields,
    }


class EnrichmentQueue:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _connect(self.path) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS enrichment_tasks (
                    merchant_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    request_signature TEXT NOT NULL,
                    missing_fields TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    result TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            connection.execute(
                "CREATE INDEX IF NOT EXISTS enrichment_tasks_status "
                "ON enrichment_tasks(status, created_at)"
            )
            connection.execute("""
                CREATE TABLE IF NOT EXISTS host_requests (
                    host TEXT PRIMARY KEY,
                    last_request REAL NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS website_cache (
                    url_key TEXT PRIMARY KEY,
                    source_url TEXT NOT NULL,
                    final_url TEXT NOT NULL,
                    findings TEXT NOT NULL,
                    checked_at TEXT NOT NULL
                )
            """)

    def enqueue(self, records):
        added = 0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with _connect(self.path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            for record in records:
                fields = _missing_fields(record)
                if not fields:
                    continue
                merchant_key = _stable_merchant_key(record)
                signature = _request_signature(record, fields)
                payload = json.dumps(
                    record, ensure_ascii=False, sort_keys=True, default=str
                )
                existing = connection.execute(
                    "SELECT request_signature, status FROM enrichment_tasks "
                    "WHERE merchant_key = ?",
                    (merchant_key,),
                ).fetchone()
                if existing and existing[0] == signature:
                    continue
                if existing:
                    connection.execute(
                        """
                        UPDATE enrichment_tasks
                        SET status = 'pending', request_signature = ?,
                            missing_fields = ?, payload = ?, result = NULL,
                            error = '', attempts = 0, updated_at = ?
                        WHERE merchant_key = ?
                        """,
                        (
                            signature,
                            json.dumps(fields),
                            payload,
                            now,
                            merchant_key,
                        ),
                    )
                else:
                    connection.execute(
                        """
                        INSERT INTO enrichment_tasks (
                            merchant_key, status, request_signature,
                            missing_fields, payload, created_at, updated_at
                        ) VALUES (?, 'pending', ?, ?, ?, ?, ?)
                        """,
                        (
                            merchant_key,
                            signature,
                            json.dumps(fields),
                            payload,
                            now,
                            now,
                        ),
                    )
                    added += 1
        return added

    def counts(self):
        with _connect(self.path) as connection:
            rows = list(
                connection.execute(
                    "SELECT status, COUNT(*) FROM enrichment_tasks GROUP BY status"
                )
            )
        return dict(rows)

    def wait_for_host(self, host, delay, stop_event):
        delay = max(float(delay), DEFAULT_HOST_DELAY_SECONDS)
        while not stop_event.is_set():
            with _connect(self.path) as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT last_request FROM host_requests WHERE host = ?",
                    (host,),
                ).fetchone()
                now = time.time()
                wait_seconds = (
                    max(0.0, delay - (now - row[0])) if row else 0.0
                )
                if wait_seconds == 0:
                    connection.execute(
                        """
                        INSERT INTO host_requests(host, last_request)
                        VALUES (?, ?)
                        ON CONFLICT(host) DO UPDATE SET last_request = excluded.last_request
                        """,
                        (host, now),
                    )
                    return
            stop_event.wait(min(wait_seconds, 0.5))
        raise EnrichmentError("Enrichment stopped before the next request.")

    def _claim(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with _connect(self.path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT merchant_key, payload FROM enrichment_tasks "
                "WHERE status = 'pending' ORDER BY created_at, merchant_key LIMIT 1"
            ).fetchone()
            if not row:
                return None
            merchant_key, payload = row
            connection.execute(
                """
                UPDATE enrichment_tasks
                SET status = 'running', attempts = attempts + 1, updated_at = ?
                WHERE merchant_key = ? AND status = 'pending'
                """,
                (now, merchant_key),
            )
        return merchant_key, json.loads(payload)

    @staticmethod
    def _website_key(website):
        parsed = urllib.parse.urlsplit(website.strip())
        normalized = urllib.parse.urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", "")
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def cached_website(self, website):
        url_key = self._website_key(website)
        with _connect(self.path) as connection:
            row = connection.execute(
                "SELECT final_url, findings, checked_at FROM website_cache "
                "WHERE url_key = ?",
                (url_key,),
            ).fetchone()
        if not row:
            return None
        return {
            "final_url": row[0],
            "findings": json.loads(row[1]),
            "checked_at": row[2],
        }

    def cache_website(self, website, final_url, values, evidence):
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        findings = json.dumps(
            {"values": values, "evidence": evidence},
            ensure_ascii=False,
            sort_keys=True,
        )
        with _connect(self.path) as connection:
            connection.execute(
                """
                INSERT INTO website_cache (
                    url_key, source_url, final_url, findings, checked_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(url_key) DO UPDATE SET
                    final_url = excluded.final_url,
                    findings = excluded.findings,
                    checked_at = excluded.checked_at
                """,
                (
                    self._website_key(website),
                    website,
                    final_url,
                    findings,
                    checked_at,
                ),
            )

    def _finish(self, merchant_key, status, result=None, error=""):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with _connect(self.path) as connection:
            connection.execute(
                """
                UPDATE enrichment_tasks
                SET status = ?, result = ?, error = ?, updated_at = ?
                WHERE merchant_key = ?
                """,
                (
                    status,
                    json.dumps(result, ensure_ascii=False) if result else None,
                    error,
                    now,
                    merchant_key,
                ),
            )

    def run_one(self, fetcher, stop_event):
        if stop_event.is_set():
            return "stopped"
        claimed = self._claim()
        if not claimed:
            return "empty"
        merchant_key, record = claimed
        try:
            result = enrich_record(record, fetcher, self, stop_event)
        except SourceBlocked as exc:
            self._finish(merchant_key, "blocked", error=str(exc))
            return "blocked"
        except SourceDisallowed as exc:
            self._finish(merchant_key, "skipped", error=str(exc))
            return "skipped"
        except EnrichmentError as exc:
            if stop_event.is_set():
                self._finish(
                    merchant_key, "pending", error="Stopped by user."
                )
                return "stopped"
            self._finish(merchant_key, "failed", error=str(exc))
            return "failed"
        if stop_event.is_set():
            self._finish(merchant_key, "pending", error="Stopped by user.")
            return "stopped"
        self._finish(merchant_key, "done", result=result)
        return "done"

    def run(self, fetcher=None, stop_event=None):
        fetcher = fetcher or PublicWebsiteFetcher()
        stop_event = stop_event or threading.Event()
        while not stop_event.is_set():
            outcome = self.run_one(fetcher, stop_event)
            if outcome in {"empty", "stopped", "blocked"}:
                break

    def run_exclusive(self, fetcher=None, stop_event=None):
        database_key = str(self.path.resolve())
        with _ACTIVE_ENRICHMENT_LOCK:
            if database_key in _ACTIVE_ENRICHMENT_DATABASES:
                raise RuntimeError("Enrichment worker is already running.")
            _ACTIVE_ENRICHMENT_DATABASES.add(database_key)
        try:
            self.resume_interrupted()
            self.run(fetcher, stop_event)
        finally:
            with _ACTIVE_ENRICHMENT_LOCK:
                _ACTIVE_ENRICHMENT_DATABASES.discard(database_key)

    def retry_failed(self):
        with _connect(self.path) as connection:
            connection.execute(
                "UPDATE enrichment_tasks SET status = 'pending', error = '' "
                "WHERE status = 'failed'"
            )

    def resume_interrupted(self):
        with _connect(self.path) as connection:
            connection.execute(
                "UPDATE enrichment_tasks SET status = 'pending', error = '' "
                "WHERE status = 'running'"
            )

    def results(self, records):
        keys = {_stable_merchant_key(record) for record in records}
        if not keys:
            return {}
        found = {}
        with _connect(self.path) as connection:
            key_list = list(keys)
            for offset in range(0, len(key_list), 500):
                batch = key_list[offset : offset + 500]
                marks = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"SELECT merchant_key, result FROM enrichment_tasks "
                    f"WHERE status = 'done' AND result IS NOT NULL "
                    f"AND merchant_key IN ({marks})",
                    batch,
                )
                for key, result in rows:
                    found[key] = json.loads(result)
        return found

    def apply_results(self, records):
        results = self.results(records)
        for record in records:
            result = results.get(_stable_merchant_key(record))
            if not result:
                continue
            for field, value in result.get("values", {}).items():
                if field in MISSING_FIELD_SOURCES and any(
                    _present(record.get(source))
                    for source in MISSING_FIELD_SOURCES[field]
                ):
                    continue
                if not _present(record.get(field)) and _present(value):
                    record[field] = value
            record["_enrichment_checked_at"] = result.get("checked_at", "")
            record["_enrichment_sources"] = result.get("source_url", "")
            record["_enrichment_evidence"] = json.dumps(
                result.get("evidence", {}), ensure_ascii=False
            )
            record["_enrichment_notes"] = "; ".join(result.get("notes", []))
        return records
