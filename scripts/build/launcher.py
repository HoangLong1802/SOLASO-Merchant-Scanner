"""Console commands for the portable Windows package."""

from contextlib import ExitStack, closing, contextmanager
import asyncio
from datetime import datetime
import json
import msvcrt
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import traceback
from urllib.request import urlopen
from uuid import UUID, uuid4

import psutil

from scripts.maintenance.cutover import backup_sqlite, maintenance_window, write_json_atomic
from scripts.maintenance.migration_inventory import runtime
from scripts.maintenance.project_paths import ProjectPaths


APP = Path(__file__).resolve().parent
HOME = APP.parents[1]
SETTINGS = HOME / "Settings"
STATE = SETTINGS / "server.json"
CONFIG = SETTINGS / "config.json"
DATABASES = dict(merchants="merchants.db", enrichment="enrichment.sqlite3",
                 history="scan_history.sqlite3", location="location_cache.sqlite3")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


@contextmanager
def lock(path, create=False):
    with path.open("a+b" if create else "r+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError(f"Đang có tác vụ sử dụng {path.name}.") from error
        yield


def configure():
    config = read(CONFIG)
    workspace = config["workspace"]
    root = Path(workspace) if workspace else HOME / "Data"
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("workspace phải là đường dẫn tuyệt đối đến thư mục hiện có.")
    port = config["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Cổng phải từ 1024 đến 65535.")
    paths = ProjectPaths(root)
    os.environ.update(
        SOLASO_WORKSPACE=str(paths.root),
        SOLASO_DIRECTORY_EXPORTS=str(HOME / "Exports"),
        SOLASO_DIRECTORY_LOGS=str(HOME / "Logs"),
        SOLASO_DIRECTORY_BACKUPS=str(HOME / "Backups"),
        SOLASO_RESOURCE_GOSOM=str(APP / "services/gosom/google-maps-scraper.exe"),
        SOLASO_RESOURCE_TEMPLATE=str(APP / "assets/templates/template.xlsx"),
        SOLASO_SEARXNG_URL=config["searxng"],
    )
    return config, paths, f"http://127.0.0.1:{port}"


def initialize(paths):
    if paths.root != HOME / "Data" or any(paths.root.iterdir()):
        raise RuntimeError("Chỉ khởi tạo khi thư mục Data đi kèm hoàn toàn trống.")
    from merchant_store import MerchantStore
    from enrichment_queue import EnrichmentQueue
    from scan_history import ScanHistory
    from location_search import connect

    mapping = {name: f"data/database/{filename}" for name, filename in DATABASES.items()}
    targets = {name: paths.inside(value) for name, value in mapping.items()}
    targets["merchants"].parent.mkdir(parents=True)
    MerchantStore(targets["merchants"])
    EnrichmentQueue(targets["enrichment"])
    ScanHistory(targets["history"])
    with closing(connect(targets["location"])):
        pass
    source = "data/imports/results.csv"
    paths.inside(source).parent.mkdir(parents=True)
    paths.inside(source).write_text(
        "title,category,address,phone,website,emails,review_rating,review_count,link,latitude,longitude\n",
        encoding="ascii")
    marker = paths.inside("data/migration/active_paths.json")
    marker.parent.mkdir(parents=True)
    write_json_atomic(marker, {"activated": True, "databases": mapping,
                               "files": {"discovery_input": source}})
    print("Đã khởi tạo dữ liệu mới trong Data.")


def validate(paths):
    state = paths.configuration()
    if not set(DATABASES) <= state.get("databases", {}).keys():
        raise RuntimeError("Thiếu cấu hình database đã kích hoạt. Chọn init cho Data mới hoặc kiểm tra workspace.")
    tables = dict(merchants="merchants", enrichment="enrichment_tasks",
                  history="completed_queries", location="locations")
    for key, table in tables.items():
        file = paths.resolve_database(key)
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
                raise RuntimeError(f"Database thiếu bảng {table}: {file}")
    for resource in ("gosom", "template", "discovery_input"):
        if not paths.configured_file(resource, "").is_file():
            raise RuntimeError(f"Thiếu tài nguyên {resource}.")


def healthy(url):
    try:
        with urlopen(url, timeout=2) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def owner(state):
    try:
        process = psutil.Process(state["pid"])
        if (process.create_time() == state["created"]
                and Path(process.exe()).samefile(sys.executable)
                and process.cmdline()[1:] == server_args(state)):
            return process
    except psutil.NoSuchProcess:
        return None
    return None


def server_args(state):
    args = ["-B", str(APP / "launcher.py"), "streamlit-serve", state["token"], str(state["port"])]
    if state["agent"]:
        args.append("agent")
    return args


def stop_file(token):
    return SETTINGS / f"stop-{UUID(hex=token).hex}"


def serve(token, port, *flags):
    from streamlit.web import bootstrap, cli

    async def wait_for_stop(server):
        signal = stop_file(token)
        while not signal.is_file():
            await asyncio.sleep(0.25)
        server.stop()

    install_signal_handlers = bootstrap._set_up_signal_handler

    def install_handlers(server):
        install_signal_handlers(server)
        asyncio.create_task(wait_for_stop(server))

    # Streamlit's pinned bootstrap owns the HTTP server and normal signal handling.
    bootstrap._set_up_signal_handler = install_handlers
    sys.argv = ["streamlit", "run", str(APP / "app.py"), "--server.address=127.0.0.1",
                f"--server.port={int(port)}", "--server.headless=true",
                "--browser.gatherUsageStats=false", "--server.fileWatcherType=none"]
    if flags:
        sys.argv.append("--server.enableAgentApi=true")
    print(f"Streamlit command: {subprocess.list2cmdline(sys.argv)} | PID={os.getpid()} | cwd={Path.cwd()}", flush=True)
    with lock(ProjectPaths().inside("data/migration/portable-server.lock"), create=True):
        cli.main()


def listeners(port):
    return {item.pid for item in psutil.net_connections(kind="tcp")
            if item.status == psutil.CONN_LISTEN and item.laddr.port == port}


def start(config, paths, url, *, browser=False, agent=False):
    if agent and config["workspace"]:
        raise RuntimeError("Agent API chỉ dùng với Data nội bộ để kiểm thử.")
    port = config["port"]
    print(f"Workspace: {paths.root} | ứng dụng: {APP / 'app.py'}", flush=True)
    validate(paths)
    for name in DATABASES:
        print(f"SQLite {name}: {paths.resolve_database(name)}", flush=True)
    print(f"Gosom: {paths.configured_file('gosom', '')}", flush=True)
    previous = read(STATE) if STATE.is_file() else None
    process = owner(previous) if previous else None
    if process:
        if previous["port"] != port or previous["workspace"] != str(paths.root):
            raise RuntimeError("Hãy khôi phục cấu hình cũ để dừng phiên hiện tại trước khi đổi cấu hình.")
        if listeners(port) == {process.pid} and healthy(url + "/_stcore/health"):
            print(f"SOLASO đang chạy PID {process.pid} | {url}")
            print(f"Nhật ký Streamlit: {HOME / 'Logs' / ('solaso-' + previous['token'] + '.log')}")
            if browser:
                os.startfile(url)
                print(f"Đã yêu cầu mở trình duyệt: {url}")
            print("Deep Search / SearXNG:", "đã kết nối" if healthy(config["searxng"] + "/healthz") else "chưa kết nối")
            return
        raise RuntimeError("Tiến trình đang khởi động hoặc chưa sẵn sàng.")
    if listeners(port):
        raise RuntimeError(f"Cổng {port} đang được sử dụng.")
    if config["workspace"]:
        workers, _ = runtime()
        blocking = [worker for worker in workers if worker["kind"] not in {"gosom", "unverified_gosom"}]
        if blocking:
            raise RuntimeError(f"Workspace đang có tiến trình ứng dụng khác: {blocking}")
    # The server takes a workspace lease at boot. Scanner and recovery retain their
    # own write guards. An orphaned Gosom must not prevent opening its recovery UI.
    state = dict(token=uuid4().hex, port=port, workspace=str(paths.root), agent=agent)
    log_path = HOME / "Logs" / f"solaso-{state['token']}.log"
    command = [sys.executable, *server_args(state)]
    print(f"Streamlit worker command: {subprocess.list2cmdline(command)} | cwd={paths.root} | log={log_path}", flush=True)
    with log_path.open("xb") as log:
        server = subprocess.Popen(command, cwd=paths.root,
                                  stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
    state.update(pid=server.pid, created=psutil.Process(server.pid).create_time())
    write_json_atomic(STATE, state)
    for _ in range(40):
        if server.poll() is not None:
            raise RuntimeError(f"Streamlit thoát với mã {server.returncode}. Xem {log_path}")
        if healthy(url + "/_stcore/health") and listeners(port) == {server.pid}:
            print(f"SOLASO PID {server.pid} | {url}")
            if browser:
                os.startfile(url)
                print(f"Đã yêu cầu mở trình duyệt: {url}")
            print("Deep Search / SearXNG:", "đã kết nối" if healthy(config["searxng"] + "/healthz") else "chưa kết nối")
            return
        time.sleep(0.5)
    raise RuntimeError(f"Streamlit chưa sẵn sàng. Xem {log_path}")


def active_gosom(paths):
    for worker in psutil.process_iter(["name"]):
        if not any(token in (worker.info["name"] or "").casefold() for token in ("gosom", "scraper")):
            continue
        try:
            args = worker.cmdline()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            return True
        for flag in ("-input", "-results"):
            if flag in args:
                index = args.index(flag) + 1
                if index < len(args) and paths.valid_session(Path(args[index]).parent):
                    return True
    return False


def stop(paths):
    state = read(STATE) if STATE.is_file() else None
    process = owner(state) if state else None
    if process is None:
        print("Không có phiên SOLASO do launcher quản lý.")
        return
    if state["workspace"] != str(paths.root):
        raise RuntimeError("workspace đã thay đổi. Khôi phục cấu hình của phiên đang chạy.")
    if active_gosom(paths):
        raise RuntimeError("Gosom đang hoạt động. Hãy dừng hoặc hoàn thành scan trong ứng dụng.")
    with ExitStack() as guards:
        for checkpoint in paths.session_checkpoints():
            lease = checkpoint.with_name("scheduler.lock")
            if lease.is_file():
                guards.enter_context(lock(lease))
        enrichment = paths.resolve_database("enrichment")
        for lease in (paths.inside("data/source_worker.lock"),
                      enrichment.with_name(enrichment.name + ".research.lock")):
            guards.enter_context(lock(lease, create=True))
        for key in DATABASES:
            file = paths.resolve_database(key)
            db = guards.enter_context(closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=0.3)))
            db.execute("BEGIN IMMEDIATE")
        if not owner(state) or active_gosom(paths):
            raise RuntimeError("Tiến trình thay đổi trong lúc kiểm tra.")
        signal = stop_file(state["token"])
        signal.touch(exist_ok=True)
        process.wait(timeout=15)
        signal.unlink(missing_ok=True)
        STATE.unlink()
        print("Đã dừng SOLASO.")


def searxng(config):
    if healthy(config["searxng"] + "/healthz"):
        print("SearXNG đã kết nối.")
        return
    if config["searxng"] != "http://127.0.0.1:8080":
        raise RuntimeError("Endpoint tùy chỉnh chưa sẵn sàng.")
    docker = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/Docker Desktop.exe"
    if docker.is_file() and not any(item.info["name"] == "Docker Desktop.exe"
                                   for item in psutil.process_iter(["name"])):
        subprocess.Popen([str(docker)], creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 45
    while True:
        try:
            info = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                                  capture_output=True, text=True, timeout=4)
            if info.returncode == 0:
                break
        except subprocess.TimeoutExpired:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("Docker Desktop chưa sẵn sàng. Mở Docker và kiểm tra lại.")
        time.sleep(2)
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(APP / "start_searxng.ps1")], check=True, timeout=45)


def action(command):
    config, paths, url = configure()
    if command == "streamlit-serve":
        return serve(*sys.argv[2:])
    if command in {"desktop", "start"}:
        from desktop import run
        return run(config, paths, url)
    with lock(SETTINGS / "launcher.lock", create=True):
        if command == "init":
            initialize(paths)
        elif command in {"start-headless", "start-agent", "restart", "restart-headless"}:
            if command.startswith("restart"):
                stop(paths)
            start(config, paths, url, agent=command == "start-agent")
        elif command in {"stop", "maintenance"}:
            stop(paths)
            if command == "maintenance":
                with maintenance_window(paths):
                    print("Cổng bảo trì đạt tại thời điểm kiểm tra.")
        elif command == "searxng":
            searxng(config)
        elif command == "backup":
            validate(paths)
            batch = HOME / "Backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            with maintenance_window(paths):
                for key in DATABASES:
                    file = paths.resolve_database(key)
                    backup_sqlite(file, batch / file.name)
            print(batch)
        elif command == "sessions":
            for checkpoint in paths.session_checkpoints():
                try:
                    state = read(checkpoint)
                    progress = state.get("status")
                    if progress != "completed":
                        print(checkpoint.parent.name, progress or "kiểm tra trong Data Manager")
                except (OSError, ValueError):
                    print(checkpoint, "không đọc được")
        elif command in {"data", "exports", "logs"}:
            os.startfile(paths.root if command == "data" else paths.directory(command))
        else:
            raise ValueError(f"Lệnh không hợp lệ: {command}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    commands = {
        "1": ("start", "Mở ứng dụng"), "2": ("stop", "Dừng ứng dụng"),
        "3": ("restart", "Khởi động lại"), "4": ("searxng", "Kiểm tra hoặc mở SearXNG"),
        "5": ("data", "Mở thư mục dữ liệu"), "6": ("exports", "Mở thư mục xuất"),
        "7": ("logs", "Mở thư mục nhật ký"), "8": ("backup", "Sao lưu SQLite khi rảnh"),
        "9": ("sessions", "Xem phiên chưa hoàn tất"), "10": ("maintenance", "Kiểm tra bảo trì"),
        "11": ("init", "Khởi tạo dữ liệu mới"),
    }
    command = sys.argv[1] if len(sys.argv) > 1 else "desktop"
    if command != "menu":
        try:
            action(command)
        except Exception as error:
            print(f"Lỗi SOLASO: {error}", file=sys.stderr)
            traceback.print_exc()
            return 1
        return 0
    while True:
        print("\nSOLASO Merchant Scanner")
        for key, (_, label) in commands.items():
            print(f"{key}. {label}")
        try:
            chosen = input("Chọn chức năng (0 để thoát): ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if chosen == "0":
            return 0
        if chosen in commands:
            try:
                action(commands[chosen][0])
            except Exception as error:
                print(f"Lỗi SOLASO: {error}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
