"""Local HCMC boundary catalog and user-triggered OpenStreetMap road lookup."""

import json
import os
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from shapely.geometry import LineString, mapping
from shapely.ops import unary_union

from location_geometry import bounds, polygon

from scripts.maintenance.project_paths import ProjectPaths

ROOT = ProjectPaths().root
CACHE = (ProjectPaths(ROOT).resolve_database("location") if ProjectPaths(ROOT).configuration().get(
    "databases", {}).get("location") else ROOT / "location_cache.sqlite3")
HISTORY = "geoBoundaries / OCHA ROAP, Government of Viet Nam · 2020 · CC BY 3.0 IGO"
CURRENT = "tinhthanhpho.com · CC BY 4.0"
OSM = "© OpenStreetMap contributors · ODbL · Overpass"
DISTRICTS = (*[f"Quận {n}" for n in range(1, 13)], "Bình Tân", "Bình Thạnh", "Gò Vấp",
             "Phú Nhuận", "Tân Bình", "Tân Phú", "Thủ Đức")
RURAL = ("Bình Chánh", "Cần Giờ", "Củ Chi", "Hóc Môn", "Nhà Bè")
SEEDS = ("Phan Xích Long", "Nguyễn Kiệm")


def normalized(value):
    clean = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in clean if not unicodedata.combining(c))))


def connect(path=CACHE):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS locations (
        id TEXT PRIMARY KEY, name TEXT, normalized TEXT, kind TEXT, status TEXT, parent TEXT,
        geometry TEXT, bbox TEXT, centroid TEXT, source TEXT, retrieved TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS location_names ON locations(kind, normalized, parent)")
    return db


def save(db, key, name, kind, status, parent, geom, source):
    west, south, east, north = geom.bounds
    when = datetime.now(timezone.utc).isoformat()
    db.execute("INSERT OR REPLACE INTO locations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (key, name, normalized(name), kind, status, parent, json.dumps(mapping(geom)),
                json.dumps((south, west, north, east)), json.dumps(mapping(geom.centroid)), source, when))


def get_json(url, data=None, timeout=45):
    request = Request(url, data=data, headers={"User-Agent": "SOLASO-Merchant-Scanner/1.0 (interactive location lookup)"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def import_boundaries(historical, current, path=CACHE):
    names = {normalized(name): name for name in (*DISTRICTS, *RURAL)}
    old = {}
    for feature in historical["features"]:
        alias = normalized(feature["properties"]["shapeName"])
        if alias not in names:
            continue
        geom = polygon(feature["geometry"])
        point = geom.representative_point()
        if 106.4 < point.x < 107.1 and 10.35 < point.y < 11.2:
            old[names[alias]] = geom
    if set(old) != set(names.values()):
        raise ValueError("Bộ dữ liệu quận/huyện lịch sử không đủ.")
    wards = [(str(item["properties"]["code"]), item["properties"]["name"], polygon(item["geometry"]))
             for item in current["features"]]
    if len(wards) < 100 or len({code for code, _, _ in wards}) != len(wards):
        raise ValueError("Bộ dữ liệu phường/xã hiện hành thiếu hoặc trùng mã.")
    with closing(connect(path)) as db, db:
        for name, geom in old.items():
            save(db, f"district:{normalized(name)}", name, "district", "historical", "city:historic", geom, HISTORY)
        save(db, "district:thanh pho thu duc", "Thành phố Thủ Đức (2021–2025)", "district",
             "historical", "city:historic", unary_union([old[name] for name in ("Quận 2", "Quận 9", "Thủ Đức")]), HISTORY)
        save(db, "city:historic", "Nội thành Hồ Chí Minh (địa giới lịch sử)", "city", "historical",
             "", unary_union([old[name] for name in DISTRICTS]), HISTORY)
        for code, name, geom in wards:
            save(db, f"ward:{code}", name, "ward", "current", "city:expanded", geom, CURRENT)
        save(db, "city:expanded", "Hồ Chí Minh mở rộng", "city", "current", "",
             unary_union([geom for _, _, geom in wards]), CURRENT)


def bootstrap():
    source_dir = ROOT / "cache" / "location_sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    historic = source_dir / "historical.geojson"
    current = source_dir / "current.geojson"
    if not historic.is_file():
        meta = get_json("https://www.geoboundaries.org/api/current/gbOpen/VNM/ADM2/")
        historic.write_text(json.dumps(get_json(meta["gjDownloadURL"])), encoding="utf-8")
    if not current.is_file():
        current.write_text(json.dumps(get_json("https://www.tinhthanhpho.com/data/wards-79.geojson")), encoding="utf-8")
    import_boundaries(json.loads(historic.read_text(encoding="utf-8-sig")),
                      json.loads(current.read_text(encoding="utf-8-sig")))
    old_wards = source_dir / "historical_wards.geojson"
    if old_wards.is_file():
        features = json.loads(old_wards.read_text(encoding="utf-8-sig"))["features"]
        with closing(connect()) as db, db:
            for feature in features:
                properties = feature["properties"]
                parent = f"district:{normalized(properties['district'])}"
                row = db.execute("SELECT geometry FROM locations WHERE id=?", (parent,)).fetchone()
                geom = polygon(feature["geometry"])
                if not row or polygon(json.loads(row["geometry"])).intersection(geom).area < geom.area / 2:
                    raise ValueError(f"Phường lịch sử nằm ngoài quận: {properties['name']}")
                save(db, f"ward:historical:{properties['id']}", properties["name"], "ward",
                     "historical", parent, geom, properties["source"])


def catalog(path=CACHE):
    if not path.is_file():
        return []
    with closing(connect(path)) as db:
        rows = [dict(row) for row in db.execute(
            "SELECT * FROM locations WHERE kind IN ('city','district','ward') ORDER BY name")]
    urban = next((row for row in rows if row["id"] == "city:historic"), None)
    rural = [row for row in rows if row["kind"] == "district" and row["name"] in RURAL]
    if urban and len(rural) == len(RURAL):
        boundary = unary_union([polygon(json.loads(row["geometry"])) for row in (urban, *rural)])
        name = "Toàn TP.HCM (địa giới lịch sử)"
        rows.append({**urban, "id": "city:historic_full", "name": name, "normalized": normalized(name),
                     "bbox": json.dumps(bounds(boundary)), "geometry": json.dumps(mapping(boundary)),
                     "centroid": json.dumps(mapping(boundary.centroid))})
    return rows


def matches(text, rows):
    name = normalized(text)
    if name in {"ho chi minh", "hcm", "tp hcm", "sai gon"}:
        city = [row for row in rows if row.get("kind") == "city"]
        if city:
            return city
    exact = [row for row in rows if name == row["normalized"]]
    if exact:
        return exact
    without_prefix = re.sub(r"^(quan|huyen|phuong|xa|duong|thanh pho|tp) ", "", name)
    return [row for row in rows if without_prefix ==
            re.sub(r"^(quan|huyen|phuong|xa|duong|thanh pho|tp) ", "", row["normalized"])]


def road_labels(path=CACHE):
    if not path.is_file():
        return list(SEEDS)
    with closing(connect(path)) as db:
        return sorted(set(SEEDS) | {row[0] for row in db.execute("SELECT DISTINCT name FROM locations WHERE kind = 'street'")})


def lookup_boundary(text, parent, *, path=CACHE):
    """One explicit geocoder search. Nearby approximate hits are not selectable."""
    name = normalized(text)
    if not name:
        return []
    area = polygon(json.loads(parent["geometry"]))
    south, west, north, east = bounds(area)
    endpoint = os.environ.get("SOLASO_NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
    params = urlencode({"q": f"{text}, {parent['name'].split(' (')[0]}, Việt Nam",
                        "format": "jsonv2", "polygon_geojson": 1, "limit": 8,
                        "viewbox": f"{west},{north},{east},{south}", "bounded": 1,
                        "accept-language": "vi"})
    key = f"{endpoint}:{parent['id']}:{name}"
    with closing(connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS geocoder_cache (key TEXT PRIMARY KEY, retrieved REAL, response TEXT)")
        db.execute("BEGIN IMMEDIATE")
        cached = db.execute("SELECT retrieved,response FROM geocoder_cache WHERE key=?", (key,)).fetchone()
        if cached and time.time() - cached["retrieved"] < 30 * 86400:
            payload = json.loads(cached["response"])
        else:
            last = db.execute("SELECT MAX(retrieved) FROM geocoder_cache WHERE key LIKE ?", (endpoint + "%",)).fetchone()[0]
            if last is not None and time.time() - last < 1.1:
                raise ValueError("Vui lòng đợi ít nhất một giây giữa hai lượt tra địa danh.")
            # Reserve the request slot even when the provider fails.
            db.execute("INSERT OR REPLACE INTO geocoder_cache VALUES (?, ?, ?)",
                       (f"{endpoint}:request-slot", time.time(), "null"))
            db.commit()
            payload = get_json(f"{endpoint}?{params}", timeout=15)
            db.execute("INSERT OR REPLACE INTO geocoder_cache VALUES (?, ?, ?)",
                       (key, time.time(), json.dumps(payload)))
        result = []
        for item in payload:
            label = item.get("name", "")
            if item.get("category") not in {"boundary", "place"} or not matches(
                text, [{"normalized": normalized(label)}]
            ):
                continue
            try:
                geom = polygon(item["geojson"])
            except (KeyError, ValueError):
                continue
            if area.intersection(geom).area < 0.5 * geom.area:
                continue
            key_id = f"nominatim:{item['osm_type']}:{item['osm_id']}"
            save(db, key_id, label, "lookup", "mapped", parent["id"], geom,
                 "© OpenStreetMap contributors · ODbL · Nominatim")
            result.append(dict(db.execute("SELECT * FROM locations WHERE id=?", (key_id,)).fetchone()))
        return result


def road_candidates(text, parent, *, path=CACHE, fetch=get_json):
    name = re.sub(r"^duong ", "", normalized(text))
    if not name or len(name) > 100:
        raise ValueError("Nhập tên đường hợp lệ.")
    with closing(connect(path)) as db, db:
        cached = [dict(row) for row in db.execute(
            "SELECT * FROM locations WHERE kind='street' AND normalized=? AND parent=? ORDER BY id",
            (name, parent["id"]),
        )]
        if cached:
            return cached
        geom = polygon(json.loads(parent["geometry"]))
        south, west, north, east = bounds(geom)
        # A server-side accent-tolerant regex limits the returned OSM ways.
        alphabet = {}
        for char in "abcdefghijklmnopqrstuvwxyzàáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ":
            alphabet.setdefault(normalized(char), []).append(char)
        pattern = "".join(" +" if char == " " else "[" + "".join(alphabet.get(char, char)) + "]" for char in name)
        query = (f'[out:json][timeout:25];way["highway"]["name"~"^({pattern}|Đường {pattern})$",i]'
                 f'({south},{west},{north},{east});out geom;')
        endpoint = os.environ.get("SOLASO_OVERPASS_URL", "https://overpass-api.de/api/interpreter")
        payload = fetch(endpoint, urlencode({"data": query}).encode())
        roads = []
        for item in payload.get("elements", []):
            label = item.get("tags", {}).get("name", "")
            if re.sub(r"^duong ", "", normalized(label)) != name:
                continue
            points = [(pair["lon"], pair["lat"]) for pair in item.get("geometry", [])]
            if len(points) >= 2:
                line = LineString(points)
                if line.intersects(geom):
                    roads.append((item["id"], label, line))
        # Group only connected OSM ways; disconnected same-name roads remain candidates.
        components = []
        for way_id, label, line in roads:
            touching = [group for group in components if any(line.intersects(part[2]) for part in group)]
            components = [group for group in components if group not in touching]
            components.append([(way_id, label, line), *(part for group in touching for part in group)])
        ids = []
        for group in components:
            key = f"street:{parent['id']}:{min(part[0] for part in group)}"
            label = re.sub(r"^Đường ", "", group[0][1], flags=re.I)
            save(db, key, label, "street", "current", parent["id"],
                 unary_union([part[2] for part in group]), OSM)
            ids.append(key)
        return [dict(db.execute("SELECT * FROM locations WHERE id=?", (key,)).fetchone()) for key in sorted(ids)]


if __name__ == "__main__":
    bootstrap()
