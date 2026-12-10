"""Run one small Overpass F&B benchmark with Python 3.12 and openpyxl."""

import argparse
import json
import sys
from pathlib import Path
from time import perf_counter, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from openpyxl import Workbook
from grid_scan import point_in_bounds


ENDPOINT = "https://overpass-api.de/api/interpreter"
ASIA_ENDPOINT = "https://ovp.dresel.systems/api-as/interpreter"
# Central District 1, Ho Chi Minh City, near Ben Thanh Market.
DEFAULT_BBOX = (10.770, 106.696, 10.775, 106.702)
CATEGORIES = {
    "amenity": "restaurant|cafe|fast_food|bar|pub|biergarten|food_court|ice_cream",
    "shop": "bakery|beverages|tea|coffee|bubble_tea|confectionery|pastry|deli|ice_cream|juice",
}
SOCIAL = ("facebook", "instagram", "tiktok", "zalo", "youtube", "twitter", "x",
          "linkedin", "whatsapp", "telegram", "mastodon", "threads")
CONTACTS = ("phone", "website", "email", "social_links")
COLUMNS = ("osm_id", "name", "category", "address", "latitude", "longitude", *CONTACTS)
ATTRIBUTION = {
    "attribution": "© OpenStreetMap contributors",
    "license": "Open Database License (ODbL) 1.0",
    "license_url": "https://www.openstreetmap.org/copyright",
}


def fetch(bbox, endpoint):
    bounds = ",".join(map(str, bbox))
    selectors = "".join(
        f'nwr["{key}"~"^({values})$"]({bounds});' for key, values in CATEGORIES.items()
    )
    query = f"[out:json][timeout:20][maxsize:33554432];({selectors});out center;"
    request = Request(
        f"{endpoint}?{urlencode({'data': query})}",
        headers={"User-Agent": "GoogleMapsScanner-OSM-Discovery-Test/1.0",
                 "Accept": "application/json"},
    )
    started = perf_counter()
    with urlopen(request, timeout=35) as response:
        payload = json.load(response)
    elapsed = perf_counter() - started
    if payload.get("remark"):
        raise ValueError(f"Overpass reported: {payload['remark']}")
    return payload["elements"], elapsed, payload.get("osm3s", {}).get("timestamp_osm_base")


def tagged_values(tags, *keys):
    return list(dict.fromkeys(
        value.strip()
        for key in keys
        for value in tags.get(key, "").split(";")
        if value.strip()
    ))


def merchant(element):
    tags = element["tags"]
    location = element.get("center", element)
    address = tags.get("addr:full") or ", ".join(filter(None, (
        " ".join(filter(None, (tags.get("addr:housenumber"), tags.get("addr:street")))),
        tags.get("addr:place"), tags.get("addr:suburb"), tags.get("addr:district"),
        tags.get("addr:city"), tags.get("addr:postcode"),
    )))
    social_values = tagged_values(
        tags, *(key for platform in SOCIAL for key in (f"contact:{platform}", platform))
    )
    return {
        "osm_id": f"{element['type']}/{element['id']}",
        "name": tags.get("name") or tags.get("name:vi") or tags.get("brand"),
        "category": "; ".join(
            f"{key}={tags[key]}" for key, values in CATEGORIES.items()
            if tags.get(key) in values.split("|")
        ),
        "address": address or None,
        "latitude": location["lat"],
        "longitude": location["lon"],
        "phone": "; ".join(tagged_values(tags, "contact:phone", "phone")) or None,
        "website": "; ".join(tagged_values(tags, "contact:website", "website")) or None,
        "email": "; ".join(tagged_values(tags, "contact:email", "email")) or None,
        "social_links": [
            value for value in social_values
            if urlsplit(value).scheme in ("https", "http") and urlsplit(value).hostname
        ],
    }


def cell_snapshot(path, bounds, target_bounds=None):
    """Fetch one exact cell on demand and cache the ODbL snapshot separately."""
    target_bounds = tuple(target_bounds or bounds)
    if path.is_file():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if (tuple(cached["bbox"]) == tuple(bounds)
                and tuple(cached.get("target_bbox", ())) == target_bounds
                and time() - cached["fetched_at"] < 86400):
            return cached
    elements, elapsed, osm_timestamp = fetch(bounds, ASIA_ENDPOINT)
    records = {}
    inside = 0
    outside_target = 0
    for element in elements:
        row = merchant(element)
        point = row["latitude"], row["longitude"]
        if not point_in_bounds(*point, target_bounds):
            outside_target += 1
        if point_in_bounds(*point, bounds) and point_in_bounds(*point, target_bounds):
            inside += 1
            records[row["osm_id"]] = row
    snapshot = {
        **ATTRIBUTION,
        "bbox": list(bounds),
        "target_bbox": list(target_bounds),
        "osm_timestamp": osm_timestamp,
        "source": "Overpass",
        "fetched_at": time(),
        "raw": len(elements),
        "inside_cell": inside,
        "outside_cell": len(elements) - inside,
        "outside_target": outside_target,
        "duplicates": inside - len(records),
        "elapsed_seconds": elapsed,
        "merchants": list(records.values()),
    }
    temporary_path = path.with_suffix(".json.tmp")
    temporary_path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    temporary_path.replace(path)
    return snapshot


def write_exports(records, metadata):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Merchants"
    sheet.append(COLUMNS)
    for record in records:
        sheet.append([record[key] if key != "social_links" else
                      "; ".join(record[key]) or None for key in COLUMNS])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    info = workbook.create_sheet("Source and benchmark")
    for key, value in metadata.items():
        info.append([key, json.dumps(value, ensure_ascii=False)
                     if isinstance(value, (dict, list, tuple)) else value])
    info["B3"].hyperlink = ATTRIBUTION["license_url"]
    workbook.save("osm_test.xlsx")
    Path("osm_test.json").write_text(
        json.dumps({"metadata": metadata, "merchants": records}, ensure_ascii=False, indent=2)
        + "\n", encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bbox", nargs=4, type=float, default=DEFAULT_BBOX,
                        metavar=("SOUTH", "WEST", "NORTH", "EAST"))
    parser.add_argument("--endpoint", default=ENDPOINT, help="Overpass interpreter URL")
    args = parser.parse_args()
    south, west, north, east = args.bbox
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180
            and north - south <= 0.02 and east - west <= 0.02):
        parser.error("Use a valid small bbox spanning at most 0.02° per axis.")

    started = perf_counter()
    try:
        elements, fetch_seconds, osm_timestamp = fetch(args.bbox, args.endpoint)
    except HTTPError as error:
        retry_after = error.headers.get("Retry-After")
        detail = f". Retry-After: {retry_after}" if retry_after else ""
        print(f"Overpass returned HTTP {error.code}{detail}", file=sys.stderr)
        return 1
    except (URLError, TimeoutError, ValueError, KeyError) as error:
        print(f"Overpass request failed: {error}", file=sys.stderr)
        return 1

    unique = {}
    for element in elements:
        record = merchant(element)
        unique[record["osm_id"]] = record
    records = list(unique.values())
    contact_counts = {key: sum(bool(record[key]) for record in records) for key in CONTACTS}
    contact_counts["any_contact"] = sum(
        any(record[key] for key in CONTACTS) for record in records
    )
    metadata = {
        **ATTRIBUTION,
        "bbox_south_west_north_east": args.bbox,
        "endpoint": args.endpoint,
        "osm_timestamp": osm_timestamp,
        "unique_merchants": len(records),
        "deduplication": "OSM element type and ID",
        "contact_counts": contact_counts,
        "contact_percent": {
            key: round(100 * count / len(records), 1) if records else None
            for key, count in contact_counts.items()
        },
        "overpass_seconds": round(fetch_seconds, 3),
        "fetch_and_process_seconds": round(perf_counter() - started, 3),
    }
    write_exports(records, metadata)
    print(json.dumps({**metadata, "total_seconds": round(perf_counter() - started, 3)},
                     ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
