"""Read-only inventory. This command never moves a file or modifies SQLite."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
CODE = {
    "discovery": {"adaptive_grid", "grid_scan", "scan_history", "local_osm"},
    "deep_search": {"merchant_research", "merchant_research_ui", "enrichment_queue", "enrich"},
    "community": {"community_research", "community_research_ui"},
    "recovery": {"recovery", "recovery_ui"},
    "database": {"merchant_store", "merchant_database_ui"},
    "location": {"location_geometry", "location_search", "location_selector", "map_viewport"},
    "export": {"excel_format", "convert"},
    "core": {"scan_resources"},
}
RESERVED = {"app.py", "start.ps1", "AGENTS.md", "README.md", "requirements.txt", ".gitignore"}
RECOVERY_FILES = {"failed_cells.csv", "failed_queries.csv", "failed_records.csv", "failed_exports.csv",
                  "incomplete_records.csv", "retry_queue.csv", "recovered_records.csv", "recovery_manifest.json"}


def json_file(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def database_counts(path, tables, *, statuses=False):
    if not path.is_file():
        return {"status": "missing"}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", timeout=0.4, uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            names = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            result = {"status": "read_only", "tables": {
                name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in tables if name in names
            }}
            if statuses and "cells" in names:
                result["cells"] = dict(db.execute("SELECT status,count(*) FROM cells GROUP BY status"))
            return result
    except sqlite3.Error as exc:
        return {"status": "unavailable", "reason": str(exc)}


def runtime():
    found = []
    active_sessions = set()
    for process in psutil.process_iter(["pid", "name"]):
        name = (process.info["name"] or "").casefold()
        if not any(token in name for token in ("python", "gosom", "scraper", "streamlit")):
            continue
        try:
            args = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            if "scraper" in name or "gosom" in name:
                found.append({"pid": process.pid, "kind": "unverified_gosom"})
            continue
        if "scraper" in name or "gosom" in name:
            folders = [Path(value).parent.name for value in args
                       if Path(value).suffix.lower() == ".csv" and Path(value).parent.name.startswith("merchant_grid_")]
            active_sessions.update(folders)
            found.append({"pid": process.pid, "kind": "gosom", "sessions": sorted(set(folders))})
        elif any("streamlit" in arg.casefold() for arg in args):
            found.append({"pid": process.pid, "kind": "streamlit"})
        elif any(Path(arg).name in {"enrich.py", "merchant_research.py"} for arg in args):
            found.append({"pid": process.pid, "kind": "enrichment_or_research"})
    return found, active_sessions


def session(folder, live):
    data = json_file(folder / "checkpoint.json")
    report = json_file(folder / "recovery_manifest.json")
    queue = database_counts(folder / "cells.sqlite3", ("cells",), statuses=True)
    recovery = database_counts(folder / "recovery.sqlite3", ("recovery_items", "raw_sources", "raw_dispositions"))
    files = [item for item in folder.iterdir() if item.is_file()]
    raw = [item for item in files if item.name.startswith("R") and item.suffix.lower() == ".csv"]
    state = data.get("status")
    if folder.name in live:
        kind = "active"
    elif report.get("status") == "COMPLETED_VERIFIED" and state == "complete":
        kind = "completed_reconciled"
    elif state in {"failed", "blocked", "timeout"}:
        kind = "failed"
    elif state in {"interrupted", "paused", "stopped"} or (state == "running" and data.get("active_cell_id")):
        kind = "interrupted_or_stale"
    elif not data and raw:
        kind = "unprocessed"
    else:
        kind = "unknown"
    return {
        "id": folder.name, "classification": kind, "checkpoint_status": state,
        "active_cell": data.get("active_cell_id"), "date": data.get("started"),
        "location": data.get("location"), "keywords": data.get("queries"), "bounds": data.get("region_bounds"),
        "queue": queue, "recovery": recovery, "reconciliation_status": report.get("status"),
        "export_exists": (folder / "verified_merchants.xlsx").is_file(),
        "raw_count": len(raw), "raw_file_names": sorted(item.name for item in raw),
        "partial_cell_files": sorted(item.name for item in raw
                                     if data.get("active_cell_id") and item.name.startswith(data["active_cell_id"])),
        "recovery_artifacts": sorted(item.name for item in files if item.name in RECOVERY_FILES),
        "file_count": len(files), "size_bytes": sum(item.stat().st_size for item in files),
        "stored_queue_reference": data.get("queue_path"), "stored_session_reference": data.get("run_dir"),
        "database_status": "row-level audit required unless already reconciled",
    }


def proposed(path):
    relative = path.relative_to(ROOT)
    name = path.name
    if name in RESERVED:
        return "entry_point", relative
    if relative.parts[0] == "tests" or name.startswith("test_") or name == "simple_test.py":
        return "test", Path("tests") / name
    if path.suffix.lower() == ".py":
        bucket = next((key for key, stems in CODE.items() if path.stem in stems), "core")
        return "source", Path("src") / bucket / name
    if name == "template.xlsx":
        return "template", Path("assets/templates") / name
    if path.suffix.lower() == ".exe":
        return "executable", Path("services/gosom") / name
    if any(name.endswith(ext) for ext in ("-wal", "-shm", "-journal")):
        return "database_sidecar", Path("data/database") / name
    if path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
        return "database", Path("data/database") / name
    if path.suffix.lower() in {".csv", ".xlsx", ".xls"}:
        lowered = name.casefold()
        if lowered in {"merchants_master.csv", "business_contacts.csv", "merchant_observations.csv"}:
            kind = "exports/master"
        elif "deep_search" in lowered or "decision_maker" in lowered:
            kind = "exports/deep_search"
        elif "grid" in lowered:
            kind = "exports/discovery"
        else:
            kind = "data/imports"
        return "data_or_export", Path(kind) / name
    if path.suffix.lower() in {".ps1", ".bat"}:
        bucket = "setup" if "setup" in name else "startup" if name.startswith(("start", "run")) else "maintenance"
        return "script", Path("scripts") / bucket / name
    if path.suffix.lower() == ".md":
        return "documentation", Path("docs") / name
    if relative.parts[0] == "logs":
        return "log_or_runtime", relative
    if relative.parts[0] in {"services", "data"}:
        return "managed_local_data", relative
    return "review", relative


def manifest_entry(path, *, active=False):
    kind, destination = proposed(path)
    relative = path.relative_to(ROOT)
    checksum = None
    reason = "deferred_live_data_or_not_read_in_full"
    if kind in {"source", "documentation", "script", "entry_point", "test"} and path.stat().st_size <= 1024 * 1024:
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        reason = None
    return {"old_path": str(relative), "proposed_path": str(destination), "classification": kind,
            "ownership": "checkout" if kind in {"source","documentation","script","entry_point","test"} else "local_runtime",
            "size_bytes": path.stat().st_size, "sha256": checksum, "checksum_status": reason,
            "status": "keep" if destination == relative else "deferred_active_runtime" if active else "proposed"}


def inventory():
    processes, live = runtime()
    folders = sorted(ROOT.glob("merchant_grid_*"))
    sessions = [session(path, live) for path in folders if path.is_dir()]
    entries = [manifest_entry(path, active=bool(processes)) for path in ROOT.iterdir()
               if path.is_file() and not path.name.startswith(".env")]
    for relative in ("tests", "logs", "data", "services/searxng"):
        directory = ROOT / relative
        if directory.is_dir():
            entries.extend(manifest_entry(path, active=bool(processes)) for path in directory.iterdir()
                           if path.is_file() and path.name not in {"settings.yml", "searxng_endpoint.txt"}
                           and not path.name.startswith(".env"))
    entries.extend({
        "old_path": item["id"], "proposed_path": str(Path("archive") /
        ("completed_sessions" if item["classification"] == "completed_reconciled" else "legacy") / item["id"]),
        "classification": item["classification"], "ownership": "scan_session", "size_bytes": item["size_bytes"],
        "sha256": None, "checksum_status": "requires_idle_full_tree_verification",
        "status": "deferred_active_runtime" if processes else "proposed",
    } for item in sessions)
    databases = {
        str(path.relative_to(ROOT)): database_counts(path, tables) for path, tables in (
            (ROOT / "data/merchants.db", ("merchants", "aliases", "observations", "scans")),
            (ROOT / "enrichment.sqlite3", ("research_jobs", "research_evidence", "research_reviews", "community_contacts")),
            (ROOT / "scan_history.sqlite3", ("completed_queries", "merchant_keys")),
            (ROOT / "local_osm.sqlite3", ("pois", "osm_merchants")),
        )
    }
    git = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    return {"created": datetime.now().astimezone().isoformat(), "root": str(ROOT), "migration": "inventory_only",
            "processes": processes, "git_changes": git.stdout.splitlines(), "databases": databases,
            "session_totals": dict(Counter(item["classification"] for item in sessions)),
            "sessions": sessions, "manifest": entries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "data") or output.suffix != ".json":
        parser.error("Choose a new JSON path under the ignored project data directory.")
    report = inventory()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print(json.dumps({"output": str(output), "sessions": report["session_totals"],
                      "manifest_entries": len(report["manifest"]), "processes": report["processes"],
                      "databases": report["databases"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
