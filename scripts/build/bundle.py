"""Build a portable runtime from the validated 64-bit build interpreter."""

import hashlib
import importlib.metadata as metadata
import json
import platform
import shutil
import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def dependencies(requirements):
    declared = [Requirement(line) for line in requirements.read_text().splitlines() if line.strip()]
    pending = [req for req in declared if not req.marker or req.marker.evaluate()]
    selected = {}
    handled = set()
    while pending:
        req = pending.pop()
        name = canonicalize_name(req.name)
        dist = metadata.distribution(name)
        if not req.specifier.contains(dist.version):
            raise RuntimeError(f"{req} is required, installed {dist.version}")
        selected[name] = dist
        extras = frozenset(req.extras) | {""}
        key = (name, extras)
        if key in handled:
            continue
        handled.add(key)
        for spec in dist.requires or ():
            child = Requirement(spec)
            if not child.marker or any(child.marker.evaluate({"extra": extra}) for extra in extras):
                pending.append(child)
    return selected


def ignore(_path, names):
    return set(names) & {"__pycache__", ".agents", "tests", "test", "idlelib", "tkinter", "ensurepip", "site-packages"}


def build(root, dest):
    manifest = json.loads((root / "scripts/build/build_manifest.json").read_text())
    if platform.machine() != manifest["architecture"] or sys.version_info[:2] != (3, 12):
        raise RuntimeError("Python 3.12 AMD64 required.")
    system = dest / "System"
    runtime = system / "Python"
    app = system / "App"
    runtime.mkdir(parents=True)
    base = Path(sys.base_prefix)
    for source in [base / "python.exe", base / "LICENSE.txt", *base.glob("*.dll")]:
        shutil.copy2(source, runtime)
    (runtime / "python312._pth").write_text("DLLs\nLib\nLib/site-packages\n../App\n", encoding="ascii")
    for folder in ("DLLs", "Lib"):
        shutil.copytree(base / folder, runtime / folder, ignore=ignore)
    deps = dependencies(root / "requirements.txt")
    lock = "".join(f"{name}=={deps[name].version}\n" for name in sorted(deps))
    lock_path = root / "scripts/build/requirements.lock"
    if lock_path.is_file() and lock != lock_path.read_text(encoding="ascii"):
        raise RuntimeError("Build environment differs from scripts/build/requirements.lock.")
    (system / "requirements.lock").write_text(lock, encoding="ascii", newline="\n")
    site = runtime / "Lib/site-packages"
    for dist in deps.values():
        for item in dist.files:
            if ".." in item.parts or ignore(None, item.parts) or item.suffix in {".pyc", ".pth"}:
                continue
            source = Path(dist.locate_file(item))
            if source.is_file():
                target = site / item
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    for relative in manifest["resources"]:
        target = app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)
    shutil.copytree(root / "src", app / "src", ignore=ignore)
    shutil.copy2(root / "scripts/build/launcher.py", app)
    shutil.copy2(root / "scripts/build/desktop.py", app)
    for folder in ("Data", "Exports", "Logs", "Settings", "Backups"):
        (dest / folder).mkdir()
    (dest / "Settings/config.json").write_text(
        '{\n  "port": 8501,\n  "workspace": "",\n  "searxng": "http://127.0.0.1:8080"\n}\n', encoding="ascii")
    manifest["python"] = platform.python_version()
    manifest["requirements_sha256"] = hashlib.sha256(lock.encode()).hexdigest()
    (system / "version.json").write_text(json.dumps(manifest, indent=2), encoding="ascii")
    shutil.copy2(root / "scripts/build/HUONG_DAN.md", dest)
    shutil.copy2(root / "scripts/build/create_shortcut.ps1", dest)


def checksum(dest):
    with (dest / "SHA256SUMS.txt").open("w", encoding="utf-8", newline="\n") as output:
        for file in sorted(dest.rglob("*")):
            relative = file.relative_to(dest)
            if not file.is_file() or relative.parts[0] in {"Settings", "SHA256SUMS.txt"}:
                continue
            with file.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            output.write(f"{digest} *{relative.as_posix()}\n")


if __name__ == "__main__":
    if sys.argv[1] == "--checksum":
        checksum(Path(sys.argv[2]))
    else:
        build(Path(sys.argv[1]), Path(sys.argv[2]))
