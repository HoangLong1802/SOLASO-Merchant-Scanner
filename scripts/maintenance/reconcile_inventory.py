"""Use the existing manifest to reconcile historical files without production writes."""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

from migration_inventory import ROOT, runtime, json_file
from project_paths import ProjectPaths

sys.path.insert(0, str(ROOT))
from adaptive_grid import polygon
from merchant_store import MerchantStore, coordinates, identities, normalized
from recovery import RAW_NAME, inspect_raw


class ReadOnlyMerchantStore(MerchantStore):
    def __init__(self, db):
        self.db = db

    @contextmanager
    def connect(self):
        yield self.db


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def audit(manifest, evidence_folder):
    _, live = runtime()
    reports = []
    candidates = []
    protected = []
    evidence_folder.mkdir(parents=True, exist_ok=True)
    master_path = ProjectPaths(ROOT).resolve_database("merchants")
    if not master_path.is_relative_to(ROOT):
        raise ValueError("Merchant database resolves outside the project.")
    with closing(sqlite3.connect(master_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        master = ReadOnlyMerchantStore(db)
        baseline = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("merchants", "observations")}
        for entry in manifest["sessions"]:
            session = entry["id"]
            folder = (ROOT / session).resolve()
            if folder.parent != ROOT or not folder.name.startswith("merchant_grid_"):
                raise ValueError("Invalid session path in inventory")
            payload = json_file(folder / "checkpoint.json")
            report = {"id": session, "prior_classification": entry["classification"],
                      "checkpoint_status": payload.get("status"), "active_cell": payload.get("active_cell_id"),
                      "stored_pid": (payload.get("process_identity") or {}).get("pid"),
                      "queue_snapshot": entry["queue"], "files": []}
            completion = json_file(folder / "recovery_manifest.json")
            try:
                bounds = tuple(payload["region_bounds"])
                if len(bounds) != 4:
                    raise ValueError("Invalid bounds")
                shape = polygon(payload["region_geometry"]) if payload.get("region_geometry") else None
            except (KeyError, ValueError, TypeError):
                bounds, shape = None, None
            for raw_name in entry["raw_file_names"]:
                if not RAW_NAME.fullmatch(raw_name):
                    report["files"].append({"path": str(raw_name), "status": "unresolved_invalid_reference"})
                    continue
                path = folder / raw_name
                item = {"path": str(path.relative_to(ROOT))}
                report["files"].append(item)
                if path.resolve().parent != folder or not path.is_file() or bounds is None:
                    item["status"] = "unresolved_missing_file_or_bounds"
                    continue
                if session in live and path.name.startswith(payload.get("active_cell_id") or path.name):
                    item["status"] = "unresolved_active_writer"
                    continue
                try:
                    initial = checksum(path)
                    batch, rows = inspect_raw(path, master, session, bounds, shape)
                    if checksum(path) != initial:
                        item["status"] = "unresolved_changed_during_read"
                        continue
                except (OSError, ValueError, sqlite3.Error) as exc:
                    item.update(status="unresolved_error", reason=str(exc))
                    continue
                counts = Counter(row["outcome"] for row in rows)
                items = []
                for row in rows:
                    if row["outcome"] == "database_pending":
                        data = row["record"]
                        merchant, ambiguous = master._match(
                            db, data, identities(data), normalized(str(data.get("title") or "")),
                            normalized(str(data.get("address") or "")), *coordinates(data))
                        status = "ambiguous_identity" if ambiguous else "matched_existing_merchant" if merchant else "no_existing_match"
                        items.append({"session": session, "path": item["path"], "line": row["line"],
                                      "index": row["index"], "batch": batch, "sha256": initial,
                                      "identity_status": status, "matched_merchant_id": merchant})
                if raw_name == "R063C073.csv" and session == "merchant_grid__b2pfttv":
                    copy = evidence_folder / (initial + ".csv")
                    if not copy.exists():
                        original = path.read_bytes()
                        if hashlib.sha256(original).hexdigest() != initial:
                            item["status"] = "unresolved_changed_during_preservation"
                            continue
                        with copy.open("xb") as stream:
                            stream.write(original)
                            stream.flush()
                            os.fsync(stream.fileno())
                    if checksum(copy) != initial:
                        raise ValueError("Preserved file checksum mismatch")
                    protected.append({"source": item["path"], "copy": str(copy.relative_to(ROOT)), "sha256": initial})
                candidates.extend(items)
                item.update(status="classified", sha256=initial, dispositions=dict(counts),
                            lacking_events=len(items), identity=dict(Counter(row["identity_status"] for row in items)))
            classified = [f for f in report["files"] if f["status"] == "classified"]
            dispositions = Counter()
            for item in classified:
                dispositions.update(item["dispositions"])
            report["dispositions"] = dict(dispositions)
            if session in live:
                status = "active"
            elif payload.get("status") in {"stopped", "paused", "interrupted", "timeout", "failed", "blocked"}:
                status = "stopped_or_interrupted_checkpoint"
            elif payload.get("status") == "running":
                status = "running_checkpoint_without_live_gosom"
            elif completion.get("status") == "COMPLETED_VERIFIED" and len(classified) == len(report["files"]) and not dispositions["database_pending"]:
                status = "verified_completed"
            else:
                status = "unresolved_session_state"
            report["classification"] = status
            reports.append(report)
    return {"baseline": baseline, "sessions": reports, "recovery_candidates": candidates, "preserved_sources": protected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "data/migration") or output.suffix != ".json" or output.exists():
        parser.error("Use a new JSON file under data/migration.")
    data = audit(json_file(args.inventory), output.parent / "preserved")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
    files = [item for session in data["sessions"] for item in session["files"]]
    print(json.dumps({"files": dict(Counter(item["status"] for item in files)),
                      "sessions": dict(Counter(item["classification"] for item in data["sessions"])),
                      "baseline": data["baseline"],
                      "candidates": dict(Counter(item["identity_status"] for item in data["recovery_candidates"])),
                      "protected": len(data["preserved_sources"])}))


if __name__ == "__main__":
    main()
