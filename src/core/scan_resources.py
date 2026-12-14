"""Resource policy and bounded local filtering for Discovery."""

import json
import os
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import psutil
from shapely import intersects_xy, prepare


MODES = ("Automatic", "Eco", "Balanced", "Performance")
GIB = 1024 ** 3
MIN_PARALLEL_ROWS = 2048
PROFILES = {"Eco": (1, 70), "Balanced": (2, 85), "Performance": (4, 92), "Automatic": (4, 85)}


@lru_cache(maxsize=1)
def hardware():
    cpu = platform.processor() or platform.machine()
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return {"cpu": cpu, "physical": psutil.cpu_count(logical=False) or 1,
            "logical": psutil.cpu_count() or 1, "ram": psutil.virtual_memory().total}


def reserve_bytes(total):
    return min(12 * GIB, total // 4)


def snapshot(path):
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(os.fspath(path))
    return {"total_ram": memory.total, "available_ram": memory.available,
            "cpu": psutil.cpu_percent(interval=None), "disk_free": disk.free, "disk_total": disk.total}


def passive_health():
    browsers = {"chrome.exe", "msedge.exe", "chromium.exe", "chrome-headless-shell.exe", "firefox.exe"}
    processes = list(psutil.process_iter(["name"], ad_value=""))
    stats = psutil.net_if_stats()
    network = any(interface.isup and name.casefold() != "lo" and not name.casefold().startswith("loopback")
                  for name, interface in stats.items())
    return len(processes), sum((p.info.get("name") or "").casefold() in browsers for p in processes), network


def workload_pressure(mode, resources):
    _, cpu_limit = PROFILES.get(mode, PROFILES["Automatic"])
    floor = min(10 * GIB, max(2 * GIB, resources["disk_total"] // 50))
    if resources["disk_free"] < floor:
        return "Dung lượng đĩa còn thấp."
    if resources["available_ram"] < reserve_bytes(resources["total_ram"]):
        return "RAM khả dụng xuống dưới mức dự trữ."
    if resources["cpu"] >= cpu_limit:
        return "CPU đạt ngưỡng của chế độ hiện tại."
    return ""


def calibrated_workers(root, filename="scan_calibration.json"):
    try:
        profile = json.loads((Path(root) / "data" / filename).read_text(encoding="utf-8"))
        count = int(profile["workers"])
        if profile["hardware"] == hardware() and count in (1, 2, 4):
            return count
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return 1


def local_worker_count(mode, resources, rows, calibrated=1, write_latency=0.0):
    ceiling, cpu_limit = PROFILES.get(mode, PROFILES["Automatic"])
    if mode == "Automatic":
        ceiling = min(ceiling, calibrated)
    if rows < MIN_PARALLEL_ROWS or workload_pressure(mode, resources) or write_latency >= 0.5:
        return 1
    if resources["cpu"] > cpu_limit - 20:
        ceiling = min(ceiling, 2)
    return max(1, min(ceiling, hardware()["physical"], rows // MIN_PARALLEL_ROWS))


def eligible_indices(rows, bounds, geometry, workers=1, *, offset=0):
    """Parallelize only local Shapely point tests, preserving original row order."""
    south, west, north, east = bounds
    indices, latitudes, longitudes = [], [], []
    for index, record in enumerate(rows, offset):
        try:
            lat, lon = float(record["latitude"]), float(record["longitude"])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if south <= lat <= north and west <= lon <= east:
            indices.append(index)
            latitudes.append(lat)
            longitudes.append(lon)
    if geometry is None or not indices:
        return indices
    prepare(geometry)
    xs, ys = np.asarray(longitudes), np.asarray(latitudes)
    if workers <= 1 or len(indices) < MIN_PARALLEL_ROWS:
        matches = intersects_xy(geometry, xs, ys)
    else:
        stride = (len(indices) + workers - 1) // workers

        def check(start):
            return intersects_xy(geometry, xs[start:start + stride], ys[start:start + stride])

        with ThreadPoolExecutor(max_workers=workers) as pool:
            matches = np.concatenate(list(pool.map(check, range(0, len(indices), stride))))
    return [index for index, matched in zip(indices, matches) if matched]


class SourceLease:
    """Nonblocking interprocess lease. The OS releases it if the app exits."""

    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("a+b")
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise

    def close(self):
        if not self.file.closed:
            self.file.close()
