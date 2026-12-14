"""Resolve development and explicitly selected portable runtime paths."""

import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

DATABASES = {
    "merchants": "data/merchants.db", "enrichment": "enrichment.sqlite3",
    "history": "scan_history.sqlite3", "osm": "local_osm.sqlite3", "location": "location_cache.sqlite3",
}
LAYOUT = {
    "sessions": "data/sessions", "raw": "data/raw", "recovery": "data/recovery", "cache": "data/cache",
    "imports": "data/imports", "exports": "exports", "logs": "logs", "runtime": "runtime",
    "templates": "assets/templates", "gosom": "services/gosom", "backups": "backups",
}


class ProjectPaths:
    def __init__(self, root=None):
        self.root = Path(root or os.environ.get("SOLASO_WORKSPACE") or Path(__file__).resolve().parents[2]).resolve()

    def inside(self, relative):
        target = (self.root / relative).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Path is outside the project.")
        return target

    def directory(self, kind):
        if os.environ.get("SOLASO_WORKSPACE") and self.root == Path(os.environ["SOLASO_WORKSPACE"]).resolve():
            override = os.environ.get(f"SOLASO_DIRECTORY_{kind.upper()}")
            if override:
                return Path(override).resolve()
        return self.inside(LAYOUT[kind])

    def configuration(self):
        marker = self.inside("data/migration/active_paths.json")
        if marker.is_file():
            state = json.loads(marker.read_text(encoding="utf-8"))
            if state.get("activated") is True:
                return state
        return {}

    def configured_file(self, name, legacy):
        if name in {"gosom", "template"} and os.environ.get("SOLASO_WORKSPACE") and self.root == Path(os.environ["SOLASO_WORKSPACE"]).resolve():
            bundled = os.environ.get(f"SOLASO_RESOURCE_{name.upper()}")
            if bundled:
                selected = Path(bundled).resolve(strict=True)
                if not selected.is_file():
                    raise FileNotFoundError(selected)
                return selected
        path = self.configuration().get("files", {}).get(name)
        selected = self.inside(path or legacy)
        if path and not selected.is_file():
            raise FileNotFoundError(selected)
        return selected

    def session_checkpoints(self):
        for path in self.root.glob("merchant_grid_*/checkpoint.json"):
            if self.valid_session(path.parent):
                yield path
        for path in self.directory("sessions").glob("*/*/checkpoint.json"):
            if self.valid_session(path.parent):
                yield path

    def valid_session(self, path):
        path = Path(path).resolve()
        if path.parent == self.root and re.fullmatch(r"merchant_grid_[A-Za-z0-9_]+", path.name):
            return True
        return (path.parent.parent == self.directory("sessions")
                and bool(re.fullmatch(r"\d{4}-\d{2}", path.parent.name))
                and bool(re.fullmatch(r"\d{8}_\d{6}_[A-Za-z0-9_-]+", path.name)))

    def resolve_database(self, name):
        legacy = self.inside(DATABASES[name])
        mapping = self.configuration().get("databases", {})
        if name in mapping:
            legacy = self.inside(mapping[name])
        if not legacy.is_file():
            raise FileNotFoundError(f"Existing SQLite database is required: {legacy}")
        return legacy

    def resolve_legacy_session(self, name):
        if not re.fullmatch(r"merchant_grid_[A-Za-z0-9_]+", name):
            raise ValueError("Invalid legacy session ID.")
        origin = self.inside(name)
        if not (origin / "checkpoint.json").is_file():
            raise FileNotFoundError(origin)
        return origin

    def new_session_path(self, when: datetime, city, area, category, session_id):
        def slug(value):
            ascii_text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
            return re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_text).strip("-_")[:36] or "unknown"

        if not re.fullmatch(r"[a-zA-Z0-9]{8,32}", session_id):
            raise ValueError("Use a stable unique session ID.")
        name = "_".join((when.strftime("%Y%m%d_%H%M%S"), slug(city), slug(area), slug(category), session_id))
        return self.directory("sessions") / when.strftime("%Y-%m") / name
