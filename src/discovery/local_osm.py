"""Import a bounded OSM discovery snapshot and query it offline via SQLite R*Tree."""

import argparse
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from osm_discovery_test import ATTRIBUTION


DEFAULT_INDEX = Path(__file__).with_name("local_osm.sqlite3")


def bbox(values):
    if len(values) != 4:
        raise ValueError("Expected south, west, north, east.")
    south, west, north, east = map(float, values)
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("Invalid bounding box.")
    return south, west, north, east


def import_snapshot(source, index=DEFAULT_INDEX):
    source, index = Path(source), Path(index)
    if source.resolve() == index.resolve():
        raise ValueError("Pass a separate SQLite index path.")
    data = source.read_bytes()
    fingerprint = hashlib.sha256(data).hexdigest()
    payload = json.loads(data)
    metadata = payload.get("metadata", payload)
    bounds = bbox(metadata.get("bbox_south_west_north_east") or metadata["bbox"])
    metadata = {
        **ATTRIBUTION, "bounds": bounds, "osm_timestamp": metadata.get("osm_timestamp"),
        "endpoint": metadata.get("endpoint"), "filename": source.name,
        "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with closing(sqlite3.connect(index)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS osm_snapshots (
                fingerprint TEXT PRIMARY KEY, metadata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS osm_poi (
                id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, osm_id TEXT NOT NULL,
                name TEXT, category TEXT, address TEXT, latitude REAL NOT NULL,
                longitude REAL NOT NULL, phone TEXT, website TEXT, email TEXT, social_links TEXT,
                UNIQUE(fingerprint, osm_id)
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS osm_rtree USING rtree(
                id, min_lat, max_lat, min_lon, max_lon
            );
            CREATE TRIGGER IF NOT EXISTS osm_poi_insert AFTER INSERT ON osm_poi BEGIN
                INSERT INTO osm_rtree VALUES (
                    new.id, new.latitude, new.latitude, new.longitude, new.longitude
                );
            END;
        """)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM osm_snapshots WHERE fingerprint=?", (fingerprint,)).fetchone():
            return {"unchanged": True, "fingerprint": fingerprint}
        db.execute("INSERT INTO osm_snapshots VALUES (?,?)", (fingerprint, json.dumps(metadata)))

        def rows():
            for record in payload["merchants"]:
                latitude, longitude = float(record["latitude"]), float(record["longitude"])
                if not record.get("osm_id") or not all(map(math.isfinite, (latitude, longitude))):
                    raise ValueError("OSM records require a source ID and valid coordinates.")
                if not (bounds[0] <= latitude <= bounds[2] and bounds[1] <= longitude <= bounds[3]):
                    continue
                yield (fingerprint, record["osm_id"], record.get("name"), record.get("category"),
                       record.get("address"), latitude, longitude, record.get("phone"),
                       record.get("website"), record.get("email"), json.dumps(record.get("social_links") or []))

        inserted = db.executemany("""
            INSERT INTO osm_poi(fingerprint,osm_id,name,category,address,latitude,longitude,
                                phone,website,email,social_links) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(fingerprint,osm_id) DO NOTHING
        """, rows()).rowcount
        return {"unchanged": False, "fingerprint": fingerprint, "imported": inserted}


def query(index, bounds):
    south, west, north, east = bounds = bbox(bounds)
    with closing(sqlite3.connect(Path(index).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        snapshots = [dict(json.loads(row["metadata"]), fingerprint=row["fingerprint"])
                     for row in db.execute("SELECT fingerprint,metadata FROM osm_snapshots")]
        overlapping = [item for item in snapshots if item["bounds"][0] <= north
                       and item["bounds"][2] >= south and item["bounds"][1] <= east
                       and item["bounds"][3] >= west]
        latest = {}
        for item in sorted(overlapping, key=lambda row: (
                row.get("osm_timestamp") or "", row["imported_at"], row["fingerprint"]), reverse=True):
            latest.setdefault(tuple(item["bounds"]), item)
        records = {}
        for source in latest.values():
            for row in db.execute("""
                SELECT p.osm_id,p.name,p.category,p.address,p.latitude,p.longitude,
                       p.phone,p.website,p.email,p.social_links
                FROM osm_rtree r CROSS JOIN osm_poi p ON p.id=r.id
                WHERE r.min_lat<=? AND r.max_lat>=? AND r.min_lon<=? AND r.max_lon>=?
                  AND p.latitude BETWEEN ? AND ? AND p.longitude BETWEEN ? AND ?
                  AND p.fingerprint=?
            """, (north, south, east, west, south, north, west, east, source["fingerprint"])):
                item = dict(row)
                item["social_links"] = json.loads(item["social_links"])
                records.setdefault(item["osm_id"], item)
    return {"sources": list(latest.values()), "merchants": list(records.values()),
            "snapshot_contains_bbox": any(
                s[0] <= south and s[1] <= west and s[2] >= north and s[3] >= east for s in latest
            )}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_INDEX)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("import").add_argument("source", type=Path)
    sub.add_parser("query").add_argument("bbox", nargs=4, type=float)
    args = parser.parse_args()
    result = import_snapshot(args.source, args.db) if args.action == "import" else query(args.db, args.bbox)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
