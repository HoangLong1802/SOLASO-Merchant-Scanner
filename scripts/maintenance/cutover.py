"""Dry-run by default. Execute only in a maintenance window. Never moves originals."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from uuid import uuid4

import psutil

if __package__:
    from .migration_inventory import runtime
    from .project_paths import DATABASES, ProjectPaths
else:
    from migration_inventory import runtime
    from project_paths import DATABASES, ProjectPaths


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assert_idle(paths):
    processes, _ = runtime()
    if processes:
        raise RuntimeError(f"Production workers still present: {processes}")
    listeners = {entry.laddr.port for entry in psutil.net_connections(kind="tcp")
                 if entry.status == psutil.CONN_LISTEN and entry.laddr}
    if listeners & {8501, 8502}:
        raise RuntimeError("A Streamlit listener is active.")
    # Existing locks only. Never truncate or unlink them.
    lock_files = list(paths.root.glob("merchant_grid_*/scheduler.lock"))
    lock_files += list(paths.directory("sessions").glob("*/*/scheduler.lock"))
    lock_files += [paths.inside("data/source_worker.lock"), paths.inside("enrichment.sqlite3.research.lock"),
                   paths.inside("data/database/enrichment.sqlite3.research.lock")]
    return [path for path in lock_files if path.is_file()]


@contextmanager
def maintenance_window(paths):
    import msvcrt
    with ExitStack() as stack:
        locks = assert_idle(paths)
        for lock in locks:
            stream = stack.enter_context(lock.open("r+b"))
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError(f"Production lock still held: {lock}") from exc
        assert_idle(paths)
        yield


def sqlite_fingerprint(db):
    integrity = db.execute("PRAGMA integrity_check").fetchall()
    if integrity != [("ok",)]:
        raise RuntimeError(f"SQLite integrity check failed: {integrity[:3]}")
    tables = [row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    counts = {name: db.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
              for name in tables}
    digest = hashlib.sha256()
    for line in db.iterdump():
        digest.update(line.encode("utf-8") + b"\n")
    return {"counts": counts, "sha256_logical": digest.hexdigest()}


def backup_sqlite(source, destination):
    source, destination = source.resolve(), destination.resolve()
    if source == destination or not source.is_file():
        raise ValueError("The SQLite source must exist and differ from the backup.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.part")
    with closing(sqlite3.connect(source.as_uri() + "?mode=rw", uri=True, timeout=0.3)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        baseline = sqlite_fingerprint(guard)
        if destination.is_file():
            with closing(sqlite3.connect(destination.as_uri() + "?mode=ro", uri=True)) as target:
                if sqlite_fingerprint(target) != baseline:
                    raise RuntimeError("Existing backup differs from this source. Use a new batch.")
            return baseline
        with temporary.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, closing(
                sqlite3.connect(temporary)
            ) as target:
                src.backup(target, pages=256)
                if sqlite_fingerprint(target) != baseline:
                    raise RuntimeError("SQLite backup verification failed.")
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return baseline


def verified_copy(source, destination):
    expected = sha256(source)
    if destination.is_file():
        if sha256(destination) != expected:
            raise RuntimeError(f"Existing staged file differs: {destination}")
        return expected
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.part")
    try:
        with temporary.open("xb") as out, source.open("rb") as src:
            shutil.copyfileobj(src, out, length=1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if sha256(temporary) != expected or sha256(source) != expected:
            raise RuntimeError(f"Source changed during copy: {source}")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return expected


def write_json_atomic(path, data):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def pilot_plan(paths, session, batch):
    if not batch or not batch.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Invalid batch ID.")
    origin = paths.resolve_legacy_session(session)
    backup = paths.inside(f"backups/migration/{batch}")
    target = paths.inside(f"archive/legacy/{session}")
    dbs = {}
    configured = paths.configuration().get("databases", {})
    for name, key in (("merchants", "merchants"), ("research", "enrichment"),
                      ("history", "history"), ("osm", "osm"), ("location", "location")):
        try:
            dbs[name] = paths.resolve_database(key)
        except FileNotFoundError:
            if key in configured or key == "merchants":
                raise
    if "merchants" not in dbs:
        raise RuntimeError("Existing merchant database is required.")
    return origin, backup, target, dbs


def stage_pilot(paths, session, batch, *, execute=False, backup_only=False):
    origin, backup, target, dbs = pilot_plan(paths, session, batch)
    audit = {"origin": str(origin), "backups": str(backup), "staging": str(target),
             "databases": {key: str(value) for key, value in dbs.items()},
             "status": "dry_run", "runtime_activation": False}
    if not execute:
        return audit
    with maintenance_window(paths):
        verified = {key: backup_sqlite(value, backup / (key + ".sqlite3")) for key, value in dbs.items()}
        audit["verified_database_baseline"] = verified
        audit["files"] = {}
        if not backup_only:
            target.mkdir(parents=True, exist_ok=True)
        for source in sorted(origin.iterdir()):
            if not source.is_file() or source.name.endswith((".lock", "-wal", "-shm", "-journal", ".tmp")):
                continue
            if source.resolve().parent != origin:
                raise RuntimeError(f"Refuse redirected source: {source}")
            if source.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
                backup_sqlite(source, backup / "session" / source.name)
                if not backup_only:
                    verified_copy(backup / "session" / source.name, target / source.name)
            elif source.name == "checkpoint.json":
                (backup / "session").mkdir(parents=True, exist_ok=True)
                verified_copy(source, backup / "session" / source.name)
                if not backup_only:
                    verified_copy(source, target / source.name)
            elif not backup_only:
                audit["files"][source.name] = verified_copy(source, target / source.name)
        audit["status"] = "backed_up" if backup_only else "staged_not_activated"
        report = backup / ("backup.json" if backup_only else "stage.json")
        if not report.exists():
            write_json_atomic(report, audit)
    return audit


def rollback(paths, batch, *, execute=False):
    marker = paths.inside("data/migration/active_paths.json")
    if not batch or not batch.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Invalid batch ID.")
    result = {"activation": str(marker), "status": "dry_run" if not execute else "already_inactive"}
    if not execute or not marker.is_file():
        return result
    with maintenance_window(paths):
        state = json.loads(marker.read_text(encoding="utf-8"))
        if state.get("activated") is not True:
            return result
        # Do not switch away from a destination that acquired writes after activation.
        for key, value in state["databases"].items():
            with closing(sqlite3.connect(paths.inside(value).as_uri() + "?mode=ro", uri=True)) as staged, closing(
                sqlite3.connect(paths.inside(DATABASES[key]).as_uri() + "?mode=ro", uri=True)
            ) as original:
                if sqlite_fingerprint(staged) != sqlite_fingerprint(original):
                    raise RuntimeError("Database copies differ; reconcile post-cutover data before rollback.")
        saved = paths.inside(f"backups/migration/{batch}/active_paths.before_rollback.json")
        saved.parent.mkdir(parents=True, exist_ok=True)
        verified_copy(marker, saved)
        write_json_atomic(marker, {"activated": False, "rollback_batch": batch})
        result["status"] = "legacy_resolver_selected"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "stage", "rollback"))
    parser.add_argument("--session", default="merchant_grid__b2pfttv")
    parser.add_argument("--batch", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Requires all production workers idle.")
    mode.add_argument("--dry-run", action="store_true", help="Plan only (default).")
    args = parser.parse_args()
    paths = ProjectPaths()
    try:
        result = (rollback(paths, args.batch, execute=args.execute) if args.action == "rollback" else
                  stage_pilot(paths, args.session, args.batch, execute=args.execute, backup_only=args.action == "backup"))
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
