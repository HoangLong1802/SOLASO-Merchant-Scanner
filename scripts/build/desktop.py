"""Windows desktop host for the existing loopback Streamlit app."""

import ctypes
import json
import os
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import webview
import psutil

import launcher


TITLE = "SOLASO Merchant Scanner"
LOADING = """<!doctype html><html lang="vi"><meta charset="utf-8">
<title>SOLASO Merchant Scanner</title><style>
body{background:#0f2f4e;color:white;display:grid;place-items:center;height:100vh;margin:0;
font:17px Arial,sans-serif}progress{width:280px;accent-color:#36b8f0} h1{font-size:30px}
</style><main><h1>SOLASO Merchant Scanner</h1><p>Đang khởi động ứng dụng…</p>
<progress aria-label="Đang khởi động"></progress></main></html>"""
WEBVIEW2 = "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"


def is_local(url, port):
    address = urlsplit(url)
    return address.scheme == "http" and address.netloc == f"127.0.0.1:{port}"


def attached_server(config, paths, url):
    configured = config.get("existing_server_bundle")
    if not configured or not launcher.listeners(config["port"]):
        return None
    bundle = Path(configured).resolve(strict=True)
    state = launcher.read(bundle / "Settings/server.json")
    process = psutil.Process(state["pid"])
    python = bundle / "System/Python/python.exe"
    entry = bundle / "System/App/launcher.py"
    expected = ["-B", str(entry), "streamlit-serve", state["token"], str(config["port"])]
    if (state["workspace"] != str(paths.root) or state["port"] != config["port"] or state["agent"]
            or process.create_time() != state["created"] or not Path(process.exe()).samefile(python)
            or process.cmdline()[1:] != expected or launcher.listeners(config["port"]) != {process.pid}
            or not launcher.healthy(url + "/_stcore/health")):
        raise RuntimeError("Không xác minh được PID, runtime và workspace của server để gắn Desktop.")
    return process


def run(config, paths, url):
    if not paths.configuration():
        raise RuntimeError("Chưa gắn workspace. Cấu hình Settings/config.json theo HUONG_DAN.md.")
    controls = paths.inside("data/migration")
    activation = controls / "desktop.activate"
    lease = launcher.lock(controls / "desktop.lock", create=True)
    try:
        lease.__enter__()
    except RuntimeError:
        activation.touch()
        print("SOLASO đã mở, chuyển về cửa sổ hiện có.", flush=True)
        return
    try:
        activation.unlink(missing_ok=True)
        # Match the taskbar window to the installed shortcut.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SOLASO.MerchantScanner")
        os.environ["PYWEBVIEW_GUI"] = "edgechromium"
        flags = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = flags + " --disable-background-timer-throttling"
        from webview.platforms import winforms

        if winforms.renderer != "edgechromium":
            raise RuntimeError(f"Thiếu Microsoft Edge WebView2 Runtime. Cài Evergreen Runtime tại {WEBVIEW2}")
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
        host = Desktop(config, paths, url, activation, winforms)
        try:
            webview.start(host.start_server, gui="edgechromium", private_mode=False,
                          storage_path=str(launcher.SETTINGS / "WebView2"), icon=str(host.icon))
        finally:
            host.cleanup()
        if host.error:
            raise host.error
    finally:
        lease.__exit__(None, None, None)


class Desktop:
    def __init__(self, config, paths, url, activation, winforms):
        self.config = config
        self.paths = paths
        self.url = url
        self.activation = activation
        self.forms = winforms.WinForms
        self.icon = launcher.APP / "assets/desktop/solaso.ico"
        self.settings = launcher.SETTINGS / "desktop-window.json"
        self.pause_file = launcher.SETTINGS / "discovery-pause.json"
        self.ready = False
        self.exiting = False
        self.close_when_idle = False
        self.error = None
        self.events = {}
        self.next_poll = 0
        self.renderer_ready = False
        self.started_at = time.monotonic()
        self.owns_server = False
        import System

        self.action = System.Action
        try:
            saved = launcher.read(self.settings)
        except (OSError, ValueError):
            saved = {}
        screen = webview.screens[0]
        width = min(max(int(saved.get("width", 1440)), 720), screen.width - 32)
        height = min(max(int(saved.get("height", 900)), 500), screen.height - 80)
        x, y = saved.get("x"), saved.get("y")
        if not (isinstance(x, int) and isinstance(y, int) and any(
                item.x <= x <= item.x + item.width - 120 and item.y <= y <= item.y + item.height - 90
                for item in webview.screens)):
            x = y = None
        self.window = webview.create_window(TITLE, html=LOADING, width=width, height=height, x=x, y=y,
                                            min_size=(720, 500))
        self.window.events.before_show += self.setup
        self.window.events.closing += self.close
        self.window.events.resized += self.remember_size
        self.window.events.moved += self.remember_position
        self.size = (width, height)
        self.position = (x, y)

    def remember_size(self, width, height):
        if self.window.native.WindowState == self.forms.FormWindowState.Normal and not self.window.native.is_fullscreen:
            self.size = (width, height)

    def remember_position(self, x, y):
        if self.window.native.WindowState == self.forms.FormWindowState.Normal and not self.window.native.is_fullscreen:
            self.position = (x, y)

    def setup(self):
        from System.Drawing import Icon

        form = self.window.native
        browser = form.browser
        control = browser.webview
        control.NavigationStarting += self.navigation

        def initialized(sender, args):
            if not args.IsSuccess:
                self.error = RuntimeError(f"WebView2 không khởi tạo được: {args.InitializationException}. {WEBVIEW2}")
                self.exiting = True
                form.BeginInvoke(self.action(form.Close))
                return
            core = sender.CoreWebView2
            core.NewWindowRequested -= browser.on_new_window_request
            core.NewWindowRequested += self.new_window
            core.DownloadStarting -= browser.on_download_starting

            def download(sender, event):
                uri = str(event.DownloadOperation.Uri).removeprefix("blob:")
                if not is_local(str(core.Source), self.config["port"]) or not is_local(uri, self.config["port"]):
                    event.Cancel = True
                    return
                browser.on_download_starting(sender, event)

            core.DownloadStarting += download
            self.renderer_ready = True

        control.CoreWebView2InitializationCompleted += initialized
        self.tray = self.forms.NotifyIcon()
        self.tray.Icon = Icon(str(self.icon))
        self.tray.Text = TITLE
        self.tray.Visible = True
        self.menu = self.forms.ContextMenuStrip()
        self.status = self.menu.Items.Add("Đang khởi động")
        self.status.Enabled = False
        for label, action in (
            ("Mở SOLASO", self.show), ("Toàn màn hình / Khôi phục", self.window.toggle_fullscreen),
            ("Tạm dừng Discovery", self.pause), ("Mở thư mục xuất", lambda: self.open_folder("exports")),
            ("Mở Trung tâm khôi phục", self.recovery), ("Mở Logs", lambda: self.open_folder("logs")),
            ("Mở sao lưu", lambda: self.open_folder("backups")), ("Thoát an toàn", form.Close),
        ):
            self.menu.Items.Add(label).Click += lambda sender, args, action=action: action()
        self.tray.ContextMenuStrip = self.menu
        self.tray.DoubleClick += lambda *_: self.show()
        form.KeyPreview = True
        form.KeyDown += self.key_down
        self.timer = self.forms.Timer()
        self.timer.Interval = 1000
        self.timer.Tick += self.tick
        self.timer.Start()
        self.events = self.session_events()

    def navigation(self, _, args):
        uri = str(args.Uri)
        if uri != "about:blank" and not uri.startswith("data:text/html") and not is_local(uri, self.config["port"]):
            args.Cancel = True

    def new_window(self, _, args):
        args.Handled = True
        if is_local(str(args.Uri), self.config["port"]):
            self.window.load_url(str(args.Uri))

    def key_down(self, _, args):
        if args.KeyCode == self.forms.Keys.F11:
            args.SuppressKeyPress = True
            self.window.toggle_fullscreen()

    def start_server(self):
        try:
            deadline = time.monotonic() + 18
            while not self.renderer_ready and not self.error and time.monotonic() < deadline:
                time.sleep(0.1)
            if not self.renderer_ready:
                raise self.error or RuntimeError(f"WebView2 chưa sẵn sàng. {WEBVIEW2}")
            with launcher.lock(launcher.SETTINGS / "launcher.lock", create=True):
                attached = attached_server(self.config, self.paths, self.url)
                previous = launcher.read(launcher.STATE) if launcher.STATE.is_file() else None
                if not attached and previous and launcher.owner(previous):
                    raise RuntimeError("Hãy dừng server SOLASO chạy riêng trước khi mở bản Desktop.")
                if attached:
                    print(f"Gắn Desktop vào server đã xác minh PID={attached.pid}.", flush=True)
                else:
                    self.pause_file.unlink(missing_ok=True)
                    os.environ["SOLASO_DISCOVERY_PAUSE_FILE"] = str(self.pause_file)
                    try:
                        launcher.start(self.config, self.paths, self.url)
                    finally:
                        state = launcher.read(launcher.STATE) if launcher.STATE.is_file() else None
                        self.owns_server = bool(state and launcher.owner(state))
            self.window.load_url(self.url)
            self.ready = True
            print(f"Desktop WebView2 ready: {self.url}", flush=True)
        except Exception as exc:
            self.error = exc
            self.exiting = True
            form = self.window.native
            if not form.IsDisposed:
                form.BeginInvoke(self.action(form.Close))

    def show(self):
        form = self.window.native
        form.Show()
        if form.WindowState == self.forms.FormWindowState.Minimized:
            form.WindowState = self.forms.FormWindowState.Normal
        form.Activate()
        ctypes.windll.user32.SetForegroundWindow(form.Handle.ToInt32())

    def open_folder(self, kind):
        folder = self.paths.directory(kind)
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def recovery(self):
        self.show()
        if not self.ready:
            return
        from threading import Thread

        def open_tab():
            self.window.evaluate_js("""[...document.querySelectorAll('[role=tab]')]
                .find(item => item.textContent.trim() === 'Khôi phục')?.click()""")
        Thread(target=open_tab, daemon=True).start()

    def notify(self, title, message):
        self.tray.ShowBalloonTip(5000, title, message, self.forms.ToolTipIcon.Info)

    def pause(self):
        if self.ready:
            if not self.owns_server:
                self.show()
                self.notify(TITLE, "Phiên thuộc ứng dụng trước. Dùng nút Tạm dừng trong Discovery của phiên đang chạy.")
                return
            launcher.write_json_atomic(self.pause_file, {"requested": time.time()})
            self.notify(TITLE, "Đã gửi yêu cầu tạm dừng Discovery sau ô hiện tại.")

    def busy(self):
        enrichment = self.paths.resolve_database("enrichment")
        leases = [self.paths.inside("data/source_worker.lock"),
                  enrichment.with_name(enrichment.name + ".research.lock")]
        leases.extend(path.with_name("scheduler.lock") for path in self.paths.session_checkpoints())
        if launcher.active_gosom(self.paths):
            return "Discovery: Gosom đang hoạt động"
        for lease in leases:
            if lease.is_file():
                try:
                    with launcher.lock(lease):
                        pass
                except (OSError, RuntimeError):
                    return "Deep Search đang chạy" if lease.name.endswith(".research.lock") else "Phiên quét hoặc khôi phục đang chạy"
        return ""

    def session_events(self):
        events = {}
        for checkpoint in self.paths.session_checkpoints():
            file = checkpoint.with_name("recovery_manifest.json")
            try:
                stamp = file.stat().st_mtime_ns
                previous = self.events.get(file)
                if previous and previous[0] == stamp:
                    events[file] = previous
                    continue
                data = launcher.read(file)
                events[file] = (stamp, data["status"], data.get("exported_rows"), data["recovery_pending"],
                                sum(data["cells"].get(key, 0) for key in ("failed", "timeout", "blocked")))
            except (OSError, ValueError, KeyError):
                continue
        return events

    def tick(self, *_):
        if self.activation.exists():
            self.activation.unlink(missing_ok=True)
            self.show()
        if time.monotonic() < self.next_poll or not self.ready:
            return
        self.next_poll = time.monotonic() + 4
        busy = self.busy()
        self.status.Text = busy or "Sẵn sàng"
        if self.close_when_idle and not busy:
            self.window.native.Close()
            return
        latest = self.session_events()
        for file, (_, state, exported, pending, failed) in latest.items():
            previous = self.events.get(file, (0, "", None, 0, 0))
            if (state, exported, pending, failed) == previous[1:]:
                continue
            if state == "COMPLETED_VERIFIED" and state != previous[1]:
                self.notify("Phiên quét hoàn tất", file.parent.name)
            if failed > previous[4]:
                self.notify("Phiên có ô lỗi", file.parent.name)
            if exported is not None and previous[2] is None:
                self.notify("Đã xuất Excel", file.parent.name)
            if pending > previous[3]:
                self.notify("Cần khôi phục dữ liệu", file.parent.name)
            if previous[3] and not pending:
                self.notify("Đã khôi phục dữ liệu", file.parent.name)
        self.events = latest

    def close(self):
        if self.exiting:
            return True
        if not self.ready:
            self.close_when_idle = True
            self.window.native.Hide()
            return False
        if not self.owns_server:
            self.exiting = True
            return True
        busy = self.busy()
        if busy and not self.close_when_idle:
            result = self.forms.MessageBox.Show(
                self.window.native,
                f"{busy}\n\nCó: yêu cầu tạm dừng Discovery rồi thoát khi tất cả tác vụ rảnh.\n"
                "Không: tiếp tục chạy trong khay hệ thống.\nHủy: giữ cửa sổ mở.",
                TITLE, self.forms.MessageBoxButtons.YesNoCancel, self.forms.MessageBoxIcon.Information)
            if result == self.forms.DialogResult.Cancel:
                return False
            if result == self.forms.DialogResult.Yes:
                self.close_when_idle = True
                self.pause()
            self.window.native.Hide()
            return False
        if busy:
            return False
        try:
            self.stop_server()
        except Exception as exc:
            self.close_when_idle = False
            self.forms.MessageBox.Show(self.window.native, str(exc), TITLE)
            return False
        self.exiting = True
        return True

    def stop_server(self):
        if self.owns_server:
            with launcher.lock(launcher.SETTINGS / "launcher.lock", create=True):
                launcher.stop(self.paths)
                self.owns_server = False

    def cleanup(self):
        if hasattr(self, "timer"):
            self.timer.Stop()
            self.tray.Visible = False
            self.tray.Dispose()
        launcher.write_json_atomic(self.settings, dict(zip(("width", "height", "x", "y"), (*self.size, *self.position))))
        with suppress(OSError):
            self.pause_file.unlink(missing_ok=True)
        if self.owns_server:
            self.stop_server()
