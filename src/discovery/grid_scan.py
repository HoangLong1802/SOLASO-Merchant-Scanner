import math
import json
import sqlite3
from contextlib import closing
from pathlib import Path


METERS_PER_LATITUDE_DEGREE = 111_320
FAILURE_STREAK_LIMIT = 3


def cell_failure_reason(status, error="", exit_code=None):
    message = error.casefold()
    if status == "blocked" or any(word in message for word in ("captcha", "403", "429", "access denied")):
        return "source_blocked"
    if status == "timeout":
        if "vượt giới hạn" in message:
            return "cell_deadline"
        if "watchdog" in message:
            return "watchdog_idle"
        if "không có hoạt động job" in message:
            return "gosom_inactivity"
        return "timeout"
    if status != "failed":
        return ""
    if any(word in message for word in ("out of memory", "not enough memory", "memoryerror", "0xc0000017")):
        return "memory"
    if "csv" in message:
        return "invalid_csv"
    return f"process_exit:{exit_code}" if exit_code is not None else "process_start"


def track_cell_failure(state, reason):
    count = state.get("count", 0) + 1 if reason and state.get("reason") == reason else int(bool(reason))
    state.update(reason=reason, count=count)
    return count >= FAILURE_STREAK_LIMIT


def cell_search_view(bounds):
    south, west, north, east = bounds
    latitude, longitude = (south + north) / 2, (west + east) / 2
    scale = max(math.cos(math.radians(latitude)), 0.01)
    span_m = max(north - south, (east - west) * scale) * METERS_PER_LATITUDE_DEGREE
    # Fit the cell with padding in a 512-pixel search viewport.
    zoom = math.floor(math.log2(156543.03 * scale * 512 / (span_m * 1.25)))
    return (latitude, longitude), min(21, max(1, zoom))


class AutoPerformanceManager:
    MIN_AVAILABLE_BYTES = 2 * 1024**3
    RESUME_AVAILABLE_BYTES = 3 * 1024**3
    PAUSE_RATIO = 0.12
    RESUME_RATIO = 0.20
    RECOVERY_SECONDS = 60.0
    PAUSE_CPU_PERCENT = 95
    RESUME_CPU_PERCENT = 85

    @classmethod
    def thresholds(cls, total_bytes):
        if total_bytes <= 0:
            raise ValueError("Tổng RAM phải lớn hơn 0.")
        return (
            max(cls.MIN_AVAILABLE_BYTES, int(total_bytes * cls.PAUSE_RATIO)),
            max(cls.RESUME_AVAILABLE_BYTES, int(total_bytes * cls.RESUME_RATIO)),
        )

    @classmethod
    def allow_next_cell(cls, total_bytes, available_bytes, state, now, *, cpu_percent=0.0,
                        reserve=0, pressure=""):
        if available_bytes < 0:
            raise ValueError("RAM khả dụng không hợp lệ.")

        pause_bytes, resume_bytes = cls.thresholds(total_bytes)
        pause_bytes = max(pause_bytes, reserve)
        resume_bytes = max(resume_bytes, min(total_bytes, reserve + 1024 ** 3) if reserve else 0)
        state["available_bytes"] = int(available_bytes)
        state["pause_threshold_bytes"] = pause_bytes
        state["resume_threshold_bytes"] = resume_bytes
        state["cpu_percent"] = cpu_percent

        if pressure or available_bytes < pause_bytes or cpu_percent >= cls.PAUSE_CPU_PERCENT:
            reason = (
                pressure or ("RAM khả dụng thấp; đang chờ trước cell tiếp theo."
                if available_bytes < pause_bytes
                else "CPU toàn máy đang bận; đang chờ trước cell tiếp theo.")
            )
            state.update(
                paused=True,
                healthy_since=None,
                reason=reason,
            )
            return False

        if not state.get("paused"):
            state["reason"] = ""
            return True

        if available_bytes < resume_bytes or cpu_percent > cls.RESUME_CPU_PERCENT:
            state.update(
                healthy_since=None,
                reason="Chờ CPU và RAM đạt ngưỡng phục hồi.",
            )
            return False

        healthy_since = state.get("healthy_since")
        if healthy_since is None:
            state["healthy_since"] = float(now)
            state["reason"] = "Đang xác nhận CPU và RAM ổn định trước khi tiếp tục."
            return False
        if now - float(healthy_since) < cls.RECOVERY_SECONDS:
            state["reason"] = "Đang xác nhận CPU và RAM ổn định trước khi tiếp tục."
            return False

        state.update(paused=False, healthy_since=None, reason="")
        return True


def bounds_from_feature(feature):
    if not isinstance(feature, dict):
        raise ValueError("Vùng vẽ trên bản đồ không hợp lệ.")
    geometry = feature.get("geometry", feature)
    if not isinstance(geometry, dict) or geometry.get("type") != "Polygon":
        raise ValueError("Hiện chỉ hỗ trợ vẽ hình chữ nhật.")
    coordinates = geometry.get("coordinates")
    if not coordinates or not coordinates[0]:
        raise ValueError("Vùng vẽ không có tọa độ.")

    points = []
    for point in coordinates[0]:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            raise ValueError("Tọa độ vùng vẽ không hợp lệ.")
        longitude, latitude = float(point[0]), float(point[1])
        if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
            raise ValueError("Tọa độ vùng vẽ vượt giới hạn địa lý.")
        points.append((latitude, longitude))

    min_lat = min(point[0] for point in points)
    max_lat = max(point[0] for point in points)
    min_lon = min(point[1] for point in points)
    max_lon = max(point[1] for point in points)
    if min_lat == max_lat or min_lon == max_lon:
        raise ValueError("Hình chữ nhật cần có diện tích lớn hơn 0.")
    return min_lat, min_lon, max_lat, max_lon


def make_grid(bounds, cell_size_m):
    min_lat, min_lon, max_lat, max_lon = (float(value) for value in bounds)
    if not (-90 <= min_lat < max_lat <= 90):
        raise ValueError("Vĩ độ vùng quét không hợp lệ.")
    if not (-180 <= min_lon < max_lon <= 180):
        raise ValueError("Kinh độ vùng quét không hợp lệ.")
    if not math.isfinite(cell_size_m) or cell_size_m <= 0:
        raise ValueError("Kích thước ô phải lớn hơn 0.")

    lat_step = cell_size_m / METERS_PER_LATITUDE_DEGREE
    center_lat = (min_lat + max_lat) / 2
    longitude_scale = max(math.cos(math.radians(center_lat)), 0.01)
    lon_step = cell_size_m / (METERS_PER_LATITUDE_DEGREE * longitude_scale)
    row_count = max(1, math.ceil((max_lat - min_lat) / lat_step - 1e-9))
    column_count = max(1, math.ceil((max_lon - min_lon) / lon_step - 1e-9))
    return GridLayout(
        (min_lat, min_lon, max_lat, max_lon),
        lat_step, lon_step, row_count, column_count,
    )


class GridLayout:
    def __init__(self, bounds, lat_step, lon_step, rows, columns):
        self.bounds = bounds
        self.lat_step = lat_step
        self.lon_step = lon_step
        self.rows = rows
        self.columns = columns

    def __len__(self):
        return self.rows * self.columns

    def cell_id_at(self, latitude, longitude):
        if not point_in_bounds(latitude, longitude, self.bounds):
            return ""
        south, west, _, _ = self.bounds
        row = min(self.rows, int((latitude - south) / self.lat_step + 1e-10) + 1)
        column = min(self.columns, int((longitude - west) / self.lon_step + 1e-10) + 1)
        return f"R{row:03d}C{column:03d}"

    def __iter__(self):
        min_lat, min_lon, max_lat, max_lon = self.bounds
        for row in range(self.rows):
            south = min_lat + row * self.lat_step
            north = min(max_lat, min_lat + (row + 1) * self.lat_step)
            for column in range(self.columns):
                west = min_lon + column * self.lon_step
                east = min(max_lon, min_lon + (column + 1) * self.lon_step)
                yield {
                    "id": f"R{row + 1:03d}C{column + 1:03d}",
                    "bounds": (south, west, north, east),
                    "status": "pending",
                    "raw_count": 0,
                }


class GridQueue:
    def __init__(self, run_dir):
        self.path = Path(run_dir) / "cells.sqlite3"

    def initialize(self, cells):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.execute("BEGIN")
            conn.execute("""
                CREATE TABLE cells (
                    position INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    raw_count INTEGER NOT NULL DEFAULT 0,
                    data TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX cells_by_status ON cells(status, position)")

            def rows():
                for position, cell in enumerate(cells):
                    stored = self.prepare(cell)
                    yield (
                        position,
                        stored["id"],
                        stored["status"],
                        int(stored.get("raw_count", 0)),
                        json.dumps(stored),
                    )

            conn.executemany(
                "INSERT INTO cells (position, id, status, raw_count, data) "
                "VALUES (?, ?, ?, ?, ?)",
                rows(),
            )

    def next_pending(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            row = conn.execute(
                "SELECT data, status, raw_count FROM cells "
                "WHERE status = 'pending' ORDER BY position LIMIT 1"
            ).fetchone()
        return self.decode(*row) if row else None

    def pending_page(self, limit):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            rows = conn.execute(
                "SELECT data,status,raw_count FROM cells WHERE status='pending' ORDER BY position LIMIT ?",
                (limit,),
            )
            return [self.decode(*row) for row in rows]

    def set_cache_preparing(self, ids, preparing):
        before, after = ("pending", "running") if preparing else ("running", "pending")
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.executemany("UPDATE cells SET status=? WHERE id=? AND status=?",
                             ((after, cell_id, before) for cell_id in ids))

    def preferred_pending(self, cell_ids, *, fallback=True):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            for cell_id in cell_ids:
                row = conn.execute(
                    "SELECT data, status, raw_count FROM cells "
                    "WHERE id = ? AND status = 'pending'", (cell_id,),
                ).fetchone()
                if row:
                    return self.decode(*row)
        return self.next_pending() if fallback else None

    def get(self, cell_id):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            row = conn.execute(
                "SELECT data, status, raw_count FROM cells WHERE id = ?",
                (cell_id,),
            ).fetchone()
        return self.decode(*row) if row else None

    def contains(self, cell_id):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            row = conn.execute(
                "SELECT 1 FROM cells WHERE id = ?", (cell_id,)
            ).fetchone()
        return row is not None

    def existing_ids(self, cell_ids, *, statuses=()):
        ids = list(cell_ids)
        existing = set()
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            for start in range(0, len(ids), 500):
                batch_ids = ids[start : start + 500]
                if not batch_ids:
                    continue
                placeholders = ",".join("?" for _ in batch_ids)
                clause = f" AND status IN ({','.join('?' for _ in statuses)})" if statuses else ""
                existing.update(
                    row[0]
                    for row in conn.execute(
                        f"SELECT id FROM cells WHERE id IN ({placeholders})" + clause,
                        (*batch_ids, *statuses),
                    )
                )
        return existing

    def save(self, cell):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            result = conn.execute(
                "UPDATE cells SET status = ?, raw_count = ?, data = ? WHERE id = ?",
                (
                    cell["status"],
                    int(cell.get("raw_count", 0)),
                    json.dumps(cell),
                    cell["id"],
                ),
            )
            if result.rowcount != 1:
                raise KeyError(f"Unknown grid cell: {cell['id']}")

    def complete_with_children(self, cell, children):
        """Commit completion and descendants together so resume cannot lose work."""
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            result = conn.execute("UPDATE cells SET status=?,raw_count=?,data=? WHERE id=?",
                                  (cell["status"], cell["raw_count"], json.dumps(cell), cell["id"]))
            if result.rowcount != 1:
                raise KeyError(f"Unknown grid cell: {cell['id']}")
            conn.executemany("INSERT OR IGNORE INTO cells(id,status,raw_count,data) VALUES (?,?,?,?)", (
                (child["id"], "pending", 0, json.dumps(self.prepare(child))) for child in children
            ))

    def update_raw_counts(self, counts):
        if not counts:
            return
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            cell_ids = list(counts)
            for start in range(0, len(cell_ids), 500):
                batch_ids = cell_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch_ids)
                rows = conn.execute(
                    f"SELECT id, data, status FROM cells WHERE id IN ({placeholders})",
                    batch_ids,
                ).fetchall()
                for cell_id, data, status in rows:
                    cell = self.decode(data, status)
                    cell["raw_count"] = int(counts[cell_id])
                    conn.execute(
                        "UPDATE cells SET raw_count = ?, data = ? WHERE id = ?",
                        (cell["raw_count"], json.dumps(cell), cell_id),
                    )

    def retry_incomplete(self, *, exclude=()):
        condition = f" AND id NOT IN ({','.join('?' for _ in exclude)})" if exclude else ""
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.execute("UPDATE cells SET status = 'pending' "
                         "WHERE status IN ('running', 'stopped', 'failed', 'timeout')" + condition, exclude)

    def counts(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            return dict(conn.execute("SELECT status, COUNT(*) FROM cells GROUP BY status"))

    def attempted_count(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            return conn.execute("SELECT count(*) FROM cells WHERE json_extract(data,'$.attempt') > 0").fetchone()[0]

    def retry_failed_cell(self, cell_id):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            result = conn.execute("""UPDATE cells SET status='pending'
                WHERE id=? AND status IN ('failed','timeout','stopped','pending','running')""", (cell_id,))
            return result.rowcount == 1

    def total(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            return conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]

    def page(self, limit, offset=0):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            rows = conn.execute(
                "SELECT data, status, raw_count FROM cells "
                "ORDER BY position LIMIT ? OFFSET ?",
                (max(0, int(limit)), max(0, int(offset))),
            )
            return [self.decode(data, status, raw_count) for data, status, raw_count in rows]

    @staticmethod
    def prepare(cell):
        stored = dict(cell)
        stored.setdefault("status", "pending")
        stored.setdefault("raw_count", 0)
        stored.setdefault("error", "")
        stored.setdefault("log_tail", "")
        stored.setdefault("attempt", 0)
        stored.setdefault("elapsed_seconds", 0.0)
        stored.setdefault("cpu_seconds", 0.0)
        stored.setdefault("system_ram_before_bytes", None)
        stored.setdefault("system_ram_peak_bytes", 0)
        stored.setdefault("system_ram_after_bytes", None)
        stored.setdefault("scanner_ram_peak_bytes", 0)
        stored.setdefault("scanner_ram_after_bytes", None)
        stored.setdefault("exit_code", None)
        stored.setdefault("coverage_status", "unverified")
        return stored

    @staticmethod
    def decode(data, status, raw_count=0):
        cell = GridQueue.prepare(json.loads(data))
        if status == "pending":
            cell["error"] = ""
        cell["status"] = status
        cell["raw_count"] = raw_count
        return cell


def point_in_bounds(latitude, longitude, bounds):
    min_lat, min_lon, max_lat, max_lon = bounds
    return min_lat <= latitude <= max_lat and min_lon <= longitude <= max_lon
