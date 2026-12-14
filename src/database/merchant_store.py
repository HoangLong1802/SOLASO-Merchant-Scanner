"""Local merchant catalog. Research evidence and the query cache retain their existing stores."""

import csv
import hashlib
import json
import math
import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from enrichment_queue import _normalize_phone, _stable_merchant_key
from location_search import normalized
from location_geometry import bounds, covers

CONTACTS = {"phone", "phone_type", "hotline", "zalo", "zalo_oa", "website", "emails", "facebook"}
FIELDS = CONTACTS | {
    "title", "address", "latitude", "longitude", "category", "place_id", "cid", "data_id", "osm_id",
    "link", "url", "status", "rating", "review_rating", "review_count", "reviews", "description", "open_hours",
    "instagram", "linkedin", "tiktok", "youtube", "x", "source", "_enrichment_sources",
    "_enrichment_evidence", "_enrichment_checked_at", "emails_other",
}
MASTER_FIELDS = ("_master_id", *sorted(FIELDS), "first_seen", "last_seen", "last_updated",
                 "research_status", "researched_at", "verified_zalo")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def present(value):
    return value is not None and bool(str(value).strip())


def coordinates(record):
    try:
        lat, lon = float(record["latitude"]), float(record["longitude"])
    except (TypeError, ValueError, KeyError):
        return None, None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else (None, None)


def identities(record):
    result = {}
    for key in ("place_id", "data_id", "cid", "osm_id"):
        if present(record.get(key)):
            value = str(record[key]).strip()
            result[key] = value if key == "place_id" else value.casefold()
    return result


def phone_key(record):
    phone = _normalize_phone(record.get("phone"))
    return phone[2] if phone else ""


def nearby(lat, lon, row, meters):
    if lat is None or row["lat"] is None:
        return False
    return math.hypot((lat - row["lat"]) * 111_195,
                      (lon - row["lon"]) * 111_195 * math.cos(math.radians(lat))) <= meters


class MerchantStore:
    def __init__(self, path, *, export_dir=None):
        self.path = Path(path)
        self.export_dir = Path(export_dir) if export_dir is not None else None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        (self.path.parent / "backups").mkdir(exist_ok=True)
        with self.connect() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] < 3:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS merchants (
                        id INTEGER PRIMARY KEY, name_key TEXT, address_key TEXT, lat REAL, lon REAL,
                        phone_key TEXT, payload TEXT NOT NULL, verified TEXT NOT NULL DEFAULT '{}',
                        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, last_updated TEXT NOT NULL,
                        research_status TEXT, researched_at REAL, has_phone INTEGER NOT NULL,
                        verified_zalo INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS merchant_address ON merchants(name_key,address_key);
                    CREATE INDEX IF NOT EXISTS merchant_geo ON merchants(name_key,lat,lon);
                    CREATE INDEX IF NOT EXISTS merchant_seen ON merchants(first_seen);
                    CREATE INDEX IF NOT EXISTS merchant_updated ON merchants(last_updated DESC,id);
                    CREATE INDEX IF NOT EXISTS merchant_contact ON merchants(has_phone,verified_zalo);
                    CREATE INDEX IF NOT EXISTS merchant_research ON merchants(research_status,researched_at);
                    CREATE TABLE IF NOT EXISTS aliases (
                        kind TEXT, value TEXT, merchant_id INTEGER REFERENCES merchants(id),
                        PRIMARY KEY(kind,value)
                    );
                    CREATE INDEX IF NOT EXISTS aliases_merchant ON aliases(merchant_id,kind);
                    CREATE TABLE IF NOT EXISTS conflicts (
                        merchant_id INTEGER REFERENCES merchants(id), field TEXT, existing TEXT, incoming TEXT,
                        source TEXT, observed TEXT, PRIMARY KEY(merchant_id,field,existing,incoming,source)
                    );
                    CREATE TABLE IF NOT EXISTS scans (
                        id TEXT PRIMARY KEY, location TEXT, geometry TEXT, keywords TEXT, fingerprint TEXT,
                        source TEXT, started TEXT, ended TEXT, status TEXT, error TEXT, seconds REAL
                    );
                    CREATE TABLE IF NOT EXISTS observations (
                        event TEXT PRIMARY KEY, scan_id TEXT, source TEXT, merchant_id INTEGER REFERENCES merchants(id),
                        outcome TEXT, observed TEXT
                    );
                    CREATE INDEX IF NOT EXISTS scan_observations ON observations(scan_id,outcome,merchant_id);
                    CREATE INDEX IF NOT EXISTS merchant_observations ON observations(merchant_id,scan_id);
                    CREATE TABLE IF NOT EXISTS research_synced (
                        research_id TEXT PRIMARY KEY, finished REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS research_links (
                        research_id TEXT PRIMARY KEY, merchant_id INTEGER NOT NULL REFERENCES merchants(id)
                    );
                    CREATE INDEX IF NOT EXISTS research_links_merchant ON research_links(merchant_id);
                    PRAGMA user_version=3;
                """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri(), timeout=10, uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def _match(self, db, record, ids, name, address, lat, lon):
        exact = {row[0] for kind, value in ids.items() for row in db.execute(
            "SELECT merchant_id FROM aliases WHERE kind=? AND value=?", (kind, value))}
        if exact:
            return (next(iter(exact)), ()) if len(exact) == 1 else (None, tuple(sorted(exact)))
        if not name:
            return None, ()
        candidates = {}
        if address:
            candidates.update((row["id"], row) for row in db.execute(
                "SELECT * FROM merchants WHERE name_key=? AND address_key=?", (name, address)))
        if lat is not None:
            candidates.update((row["id"], row) for row in db.execute(
                "SELECT * FROM merchants WHERE name_key=? AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                (name, lat - .0003, lat + .0003, lon - .0003, lon + .0003)))
        accepted = []
        phone = phone_key(record)
        for key, row in candidates.items():
            same_address = bool(address and address == row["address_key"])
            if address and row["address_key"] and not same_address:
                continue
            if same_address and lat is not None and row["lat"] is not None and not nearby(lat, lon, row, 65):
                continue
            # A shared phone is corroboration only and never yields candidates alone.
            if not same_address and not nearby(lat, lon, row, 12 if phone and phone == row["phone_key"] else 5):
                continue
            if any(kind in ids and ids[kind] != value for kind, value in db.execute(
                "SELECT kind,value FROM aliases WHERE merchant_id=?", (key,)
            )):
                continue
            accepted.append(key)
        return (accepted[0], ()) if len(accepted) == 1 else (None, tuple(sorted(accepted)))

    @staticmethod
    def _conflict(db, key, field, existing, incoming, source, at):
        db.execute("INSERT OR IGNORE INTO conflicts VALUES (?,?,?,?,?,?)",
                   (key, field, encoded(existing), encoded(incoming), source, at))

    def _merge(self, db, key, incoming, source, at, verified=None, research=None):
        row = db.execute("SELECT * FROM merchants WHERE id=?", (key,)).fetchone()
        data, trust = json.loads(row["payload"]), json.loads(row["verified"])
        before = encoded([data, trust])
        for field, value in incoming.items():
            if not present(value):
                continue
            old = data.get(field)
            same = str(old).strip().casefold() == str(value).strip().casefold()
            if field in {"title", "address"} and present(old):
                same = normalized(str(old)) == normalized(str(value))
            if field == "phone" and not same:
                a, b = _normalize_phone(old), _normalize_phone(value)
                same = bool(a and b and a[2] == b[2])
            proof = (verified or {}).get(field)
            if not present(old) or (proof and field not in trust and not same):
                if present(old):
                    self._conflict(db, key, field, old, value, source, at)
                data[field] = value
                if proof:
                    trust[field] = proof
            elif same and proof:
                trust.setdefault(field, proof)
            elif not same and field in CONTACTS | {"title", "address", "latitude", "longitude"}:
                self._conflict(db, key, field, old, value, source, at)
        if "phone" in (verified or {}) and data.get("phone") == incoming.get("phone"):
            phone = _normalize_phone(data["phone"])
            if phone:
                data["phone_type"] = phone[1]
        if trust:
            previous = data.get("_enrichment_evidence", {})
            if isinstance(previous, str):
                try:
                    previous = json.loads(previous)
                except ValueError:
                    previous = {}
            data["_enrichment_evidence"] = encoded({**(previous if isinstance(previous, dict) else {}), **trust})
        changed = before != encoded([data, trust])
        lat, lon = coordinates(data)
        research_status, researched_at = research or (row["research_status"], row["researched_at"])
        db.execute("""UPDATE merchants SET name_key=?,address_key=?,lat=?,lon=?,phone_key=?,payload=?,
            verified=?,last_seen=?,last_updated=?,research_status=?,researched_at=?,has_phone=?,verified_zalo=? WHERE id=?""",
            (normalized(str(data.get("title") or "")), normalized(str(data.get("address") or "")),
             lat, lon, phone_key(data), encoded(data), encoded(trust), row["last_seen"] if research else max(at, row["last_seen"]),
             now() if changed or research else row["last_updated"], research_status, researched_at,
             int(present(data.get("phone")) or present(data.get("hotline"))),
             int(bool(set(trust) & {"zalo", "zalo_oa"})), key))
        return changed

    def _ingest(self, db, record, source, event, scan_id, at):
        previous = db.execute("SELECT merchant_id FROM observations WHERE event=?", (event,)).fetchone()
        if previous:
            return previous[0], "replayed"
        record = {field: value for field, value in record.items() if field in FIELDS and present(value)}
        if not record.get("title"):
            return None, "skipped"
        record.setdefault("source", source)
        name = normalized(str(record["title"]))
        address = normalized(str(record.get("address") or ""))
        lat, lon = coordinates(record)
        if lat is None:
            record.pop("latitude", None)
            record.pop("longitude", None)
        ids = identities(record)
        key, ambiguous = self._match(db, record, ids, name, address, lat, lon)
        if key is None and not ambiguous:
            key = db.execute("""INSERT INTO merchants(name_key,address_key,lat,lon,phone_key,payload,
                first_seen,last_seen,last_updated,has_phone) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (name, address, lat, lon, phone_key(record), encoded(record), at, at, at,
                 int(present(record.get("phone")) or present(record.get("hotline"))))).lastrowid
            outcome = "new"
        elif ambiguous:
            for candidate in ambiguous:
                self._conflict(db, candidate, "identity", ambiguous, record, source, at)
            outcome = "review"
        else:
            outcome = "updated" if self._merge(db, key, record, source, at) else "duplicate"
        if key is not None:
            merge_aliases = dict(ids)
            merge_aliases["research_key"] = _stable_merchant_key(record)
            for kind, value in merge_aliases.items():
                if kind in ids:
                    stored = {row[0] for row in db.execute(
                        "SELECT value FROM aliases WHERE merchant_id=? AND kind=?", (key, kind))}
                    if stored and value not in stored:
                        self._conflict(db, key, kind, sorted(stored), value, source, at)
                        continue
                db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", (kind, value, key))
        db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?)", (event, scan_id, source, key, outcome, at))
        return key, outcome

    def ingest(self, records, *, source, batch, scan_id=None, start_index=0, keep=None, observed_at=None,
               indexed=None):
        counts = dict.fromkeys(("new", "updated", "duplicate", "review", "replayed", "skipped"), 0)
        at = observed_at or now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for index, record in indexed if indexed is not None else enumerate(records, start_index):
                if keep is not None and not keep(record):
                    continue
                event = digest((batch, index, {k: v for k, v in record.items() if k in FIELDS}))
                _, outcome = self._ingest(db, record, source, event, scan_id, at)
                counts[outcome] += 1
        return counts

    def observed_events(self, events):
        result = {}
        keys = list(events)
        with self.connect() as db:
            for start in range(0, len(keys), 500):
                part = keys[start:start + 500]
                for event, merchant, outcome in db.execute(
                    f"SELECT event,merchant_id,outcome FROM observations WHERE event IN ({','.join('?' for _ in part)})",
                    part,
                ):
                    result[event] = (merchant, outcome)
        return result

    def session_records(self, run_id):
        with self.connect() as db:
            for (payload,) in db.execute("""SELECT payload FROM merchants WHERE id IN (
                SELECT DISTINCT merchant_id FROM observations WHERE scan_id=?
                AND outcome IN ('new','updated','duplicate')) ORDER BY id""", (run_id,)):
                yield json.loads(payload)

    def save_scan(self, scan):
        run_id = Path(scan["run_dir"]).name
        geometry = scan.get("region_geometry") or {"bbox": scan.get("region_bounds")}
        location = scan.get("location") or {}
        queries = scan["queries"]
        fingerprint = digest([geometry, queries, scan.get("cell_size_m"), scan.get("depth"), "Gosom"])
        with self.connect() as db:
            db.execute("""INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                ended=excluded.ended,status=excluded.status,error=excluded.error,seconds=excluded.seconds""",
                (run_id, encoded(location), encoded(geometry), encoded(queries), fingerprint, "Gosom",
                 scan["started"], scan.get("ended"), scan["status"], scan.get("error", ""),
                 scan.get("elapsed_seconds")))

    def link_records(self, records):
        with self.connect() as db:
            for record in records:
                if record.get("_master_id") is not None:
                    yield record
                    continue
                key, _ = self._match(db, record, identities(record),
                                     normalized(str(record.get("title") or "")),
                                     normalized(str(record.get("address") or "")), *coordinates(record))
                if key is not None:
                    payload = db.execute("SELECT payload FROM merchants WHERE id=?", (key,)).fetchone()[0]
                    yield {**record, **json.loads(payload), "_master_id": key}
                else:
                    yield record

    def records(self, *, search="", region="", since="", until="", phone=False, zalo=False, completed=False,
                run_id=None, limit=None, offset=0, research=False, geometry=None):
        conditions, args = [], []
        if search:
            conditions.append("(instr(name_key,?) OR instr(address_key,?) OR instr(phone_key,?))")
            query = normalized(search)
            args.extend([query, query, _normalize_phone(search)[2] if _normalize_phone(search) else query])
        if region:
            conditions.append("""EXISTS (SELECT 1 FROM observations o JOIN scans s ON s.id=o.scan_id
                WHERE o.merchant_id=m.id AND instr(lower(s.location),lower(?)))""")
            args.append(region)
        if since:
            conditions.append("first_seen>=?")
            args.append(since)
        if until:
            conditions.append("substr(first_seen,1,10)<=?")
            args.append(until)
        if run_id:
            conditions.append("id IN (SELECT merchant_id FROM observations WHERE scan_id=? AND outcome='new')")
            args.append(run_id)
        for enabled, clause in [(phone, "has_phone=1"), (zalo, "verified_zalo=1"), (completed, "research_status='done'")]:
            if enabled:
                conditions.append(clause)
        if geometry is not None:
            south, west, north, east = bounds(geometry)
            conditions.append("lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?")
            args.extend((south, north, west, east))
        sql = "SELECT * FROM merchants m" + (" WHERE " + " AND ".join(conditions) if conditions else "")
        order = """research_status IS NOT NULL, research_status='done',
            has_phone + verified_zalo + (json_extract(payload,'$.website') IS NOT NULL)
            + (json_extract(payload,'$.emails') IS NOT NULL) + (json_extract(payload,'$.facebook') IS NOT NULL),
            first_seen, id""" if research else "last_updated DESC,id"
        sql += f" ORDER BY {order}"
        if limit is not None and geometry is None:
            sql += " LIMIT ? OFFSET ?"
            args.extend((limit, offset))
        with self.connect() as db:
            count = 0
            for row in db.execute(sql, args):
                if geometry is not None:
                    if not covers(geometry, row["lat"], row["lon"]):
                        continue
                    count += 1
                    if count <= offset:
                        continue
                    if limit is not None and count > limit + offset:
                        break
                yield {**json.loads(row["payload"]), "_master_id": row["id"], "first_seen": row["first_seen"],
                       "last_seen": row["last_seen"], "last_updated": row["last_updated"],
                       "research_status": row["research_status"], "researched_at": row["researched_at"],
                       "verified_zalo": bool(row["verified_zalo"])}

    def scan_history(self, limit=None):
        query = """SELECT s.*,count(DISTINCT CASE WHEN o.outcome='new' THEN o.merchant_id END) AS new_count,
            count(CASE WHEN o.outcome IN ('duplicate','updated') THEN 1 END) AS duplicate_count,
            count(DISTINCT CASE WHEN o.outcome='updated' THEN o.merchant_id END) AS updated_count
            FROM scans s LEFT JOIN observations o ON o.scan_id=s.id GROUP BY s.id ORDER BY s.started DESC"""
        with self.connect() as db:
            yield from (dict(row) for row in db.execute(query + (" LIMIT ?" if limit else ""), (limit,) if limit else ()))

    def summary(self, run_id=None):
        with self.connect() as db:
            totals = dict(db.execute("""SELECT count(*) total, coalesce(sum(has_phone),0) phones,
                coalesce(sum(verified_zalo),0) zalo, coalesce(sum(research_status='done'),0) completed,
                max(last_updated) latest FROM merchants""").fetchone())
            totals.update(dict(db.execute("""SELECT
                count(DISTINCT CASE WHEN outcome='new' THEN merchant_id END) new,
                count(CASE WHEN outcome IN ('duplicate','updated') THEN 1 END) duplicates,
                count(DISTINCT CASE WHEN outcome='updated' THEN merchant_id END) updated
                FROM observations WHERE scan_id=?""", (run_id,)).fetchone()))
            return totals

    def new_in_scan(self, run_id):
        with self.connect() as db:
            return db.execute("""SELECT count(DISTINCT merchant_id) FROM observations
                WHERE scan_id=? AND outcome='new'""", (run_id,)).fetchone()[0]

    def backup(self, *related_paths):
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}"
        target = folder / f"merchants-{stamp}.db"
        with self.connect() as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
        for path in map(Path, related_paths):
            if path.is_file():
                target_related = folder / f"{path.stem}-{stamp}.db"
                with (closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source,
                      closing(sqlite3.connect(target_related)) as destination):
                    source.backup(destination)
        return target

    def sync_research(self, research_path, research_id=None):
        if not Path(research_path).is_file():
            return
        with self.connect() as db:
            db.execute("ATTACH DATABASE ? AS research", (Path(research_path).resolve().as_uri() + "?mode=ro",))
            if not db.execute("SELECT 1 FROM research.sqlite_master WHERE name='research_jobs'").fetchone():
                return
            has_reviews = bool(db.execute(
                "SELECT 1 FROM research.sqlite_master WHERE name='research_reviews'"
            ).fetchone())
            db.execute("BEGIN IMMEDIATE")
            criteria = " AND j.merchant_id=?" if research_id else ""
            rows = db.execute("""SELECT j.* FROM research.research_jobs j
                LEFT JOIN research_synced s ON j.merchant_id=s.research_id
                WHERE j.finished IS NOT NULL AND j.status IN ('done','failed','unavailable')
                AND (s.finished IS NULL OR s.finished<j.finished)""" + criteria + " ORDER BY j.finished",
                (research_id,) if research_id else ())
            for job in rows:
                record = json.loads(job["payload"])
                key = record.get("_master_id")
                if key is not None and not db.execute("SELECT 1 FROM merchants WHERE id=?", (key,)).fetchone():
                    key = None
                if key is None:
                    key, _ = self._ingest(db, record, "Deep Search",
                                          digest(("research", job["merchant_id"])), None, now())
                if key is None:
                    db.execute("INSERT OR REPLACE INTO research_synced VALUES (?,?)",
                               (job["merchant_id"], job["finished"]))
                    continue
                values, proofs = {}, {}
                if job["status"] == "done":
                    review_filter = """ AND NOT EXISTS (
                        SELECT 1 FROM research.research_reviews r WHERE r.merchant_id=e.merchant_id
                        AND r.field=e.field AND r.value=(CASE WHEN e.field='phone' AND e.value LIKE '+84%'
                            THEN '0' || substr(e.value,4) ELSE e.value END)
                        AND r.action IN ('Wrong contact','Outdated contact','Requires further verification')
                        AND r.id=(SELECT max(id) FROM research.research_reviews WHERE merchant_id=r.merchant_id
                                  AND field=r.field AND value=r.value)
                    )""" if has_reviews else ""
                    for row in db.execute("""SELECT e.field,e.value,e.source_url,e.payload
                        FROM research.research_evidence e WHERE e.merchant_id=?""" + review_filter +
                        " ORDER BY e.source_url,e.value", (job["merchant_id"],)):
                        field = row["field"]
                        proof = json.loads(row["payload"])
                        if field not in CONTACTS or proof.get("status") != "verified" or not row["source_url"]:
                            continue
                        if field in {"phone", "emails"} and proof.get("branch") == "brand":
                            continue
                        if field in values and values[field] != row["value"]:
                            self._conflict(db, key, field, values[field], row["value"], "Deep Search", now())
                        values.setdefault(field, row["value"])
                        proofs.setdefault(field, row["source_url"])
                self._merge(db, key, values, "Deep Search", now(), proofs, (job["status"], job["finished"]))
                db.execute("INSERT OR REPLACE INTO research_synced VALUES (?,?)",
                           (job["merchant_id"], job["finished"]))
                db.execute("INSERT OR REPLACE INTO research_links VALUES (?,?)", (job["merchant_id"], key))

    def research_key(self, merchant_id):
        with self.connect() as db:
            match = db.execute("""SELECT l.research_id FROM research_links l JOIN research_synced s USING(research_id)
                WHERE l.merchant_id=? ORDER BY s.finished DESC LIMIT 1""", (merchant_id,)).fetchone()
            return match[0] if match else None

    def export(self, research_path=None):
        folder = self.export_dir or self.path.parent
        folder.mkdir(parents=True, exist_ok=True)
        atomic_csv(folder / "merchants_master.csv", MASTER_FIELDS, self.records())
        atomic_csv(folder / "scan_history.csv",
                   ("id", "location", "geometry", "keywords", "fingerprint", "source", "started", "ended",
                    "status", "error", "seconds", "new_count", "duplicate_count", "updated_count"),
                   self.scan_history())
        if research_path:
            folder = self.export_dir.parent / "deep_search" if self.export_dir else folder
            folder.mkdir(parents=True, exist_ok=True)
            for filename, table, fields in [
                ("research_results.csv", "research_jobs",
                 ("merchant_id", "mode", "status", "created", "finished", "attempts", "seconds", "failures", "blocked", "payload")),
                ("business_contacts.csv", "research_business_contacts",
                 ("merchant_id", "field", "value", "source_url", "payload")),
            ]:
                rows = ()
                if Path(research_path).is_file():
                    with closing(sqlite3.connect(Path(research_path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                            db.row_factory = sqlite3.Row
                            atomic_csv(folder / filename, fields, (dict(row) for row in db.execute(f"SELECT * FROM {table}")))
                            continue
                atomic_csv(folder / filename, fields, rows)


def atomic_csv(path, fields, records):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False,
                                         mode="w", encoding="utf-8-sig", newline="") as output:
            temporary = Path(output.name)
            writer = csv.DictWriter(output, fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(records)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
