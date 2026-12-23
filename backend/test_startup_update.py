"""Startup no longer waits on GitHub, and a slow update stays visible."""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

import app_update
import desktop_window
import dock_launcher

LAUNCHER = ROOT / "packaging/macos/Transcriber.app/Contents/MacOS/launcher"
WINDOWS = ROOT / "packaging/windows/launcher.ps1"


class _Body:
    def __init__(self, body: bytes, headers=None, chunk: int = 0, delay: float = 0):
        self._body = body
        self.headers = headers or {"Content-Length": str(len(body))}
        self._i = 0
        self._chunk = chunk or len(body) or 1
        self._delay = delay

    def read(self, n=-1):
        if self._delay:
            time.sleep(self._delay)
        if self._i >= len(self._body):
            return b""
        if n is None or n < 0:
            part = self._body[self._i:]
            self._i = len(self._body)
            return part
        take = min(n, self._chunk, len(self._body) - self._i)
        part = self._body[self._i:self._i + take]
        self._i += len(part)
        return part

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("media-transcriber-1.4.0/backend/config.py", 'APP_VERSION = "1.4.0"\n')
        zf.writestr("media-transcriber-1.4.0/start.py", "print('ok')\n")
    return buf.getvalue()


class UpdateTests(unittest.TestCase):
    def test_slow_link_estimate_is_a_duration_past_the_old_90s_cutoff(self):
        # 40 KB/s and two more minutes of bytes. The old window died at 90s.
        remain = app_update.estimate_remaining(40 * 1024, 40 * 1024 + 120 * 40 * 1024, 1.0)
        self.assertGreater(remain, 90)
        msg = app_update.progress_message("downloading", remain)
        self.assertIn("正在更新", msg)
        self.assertIn("大约还需", msg)
        self.assertIn("可以继续使用", msg)
        self.assertNotIn("打不开", msg)
        self.assertNotIn("本机服务没有起来", msg)

    def test_unknown_size_still_shows_an_expected_duration(self):
        remain = app_update.estimate_remaining(0, None, 0.0)
        self.assertIsNotNone(remain)
        self.assertGreater(remain, 60)
        msg = app_update.progress_message("downloading", remain)
        self.assertTrue(msg.startswith("正在更新，大约还需"))

    def test_messages_do_not_look_like_a_failed_open(self):
        for phase in ("downloading", "applying", "staged", "failed"):
            msg = app_update.progress_message(phase, 45)
            self.assertNotIn("打不开", msg)
            self.assertNotIn("本机服务没有起来", msg)

    def test_download_finishes_when_the_estimate_would_have_exceeded_90s(self):
        payload = _zip_bytes()
        calls = []

        def opener(req: Request, timeout):
            calls.append(req.full_url)
            if "releases/latest" in req.full_url:
                body = json.dumps({"tag_name": "v1.4.0"}).encode()
                return _Body(body, chunk=len(body))
            # Tiny body, but the banner math uses a multi-minute prior until bytes land.
            return _Body(payload, chunk=1024, delay=0.01)

        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        mgr = app_update.UpdateManager(tmp, "1.3.1", opener=opener)
        seen = []
        orig = mgr._set

        def wrapped(**fields):
            orig(**fields)
            if fields.get("phase") == "downloading" and fields.get("message"):
                seen.append((fields["message"], fields.get("eta_seconds")))

        mgr._set = wrapped
        mgr.run()
        snap = mgr.snapshot()
        self.assertEqual(snap["phase"], "staged")
        self.assertIn("可以继续使用", snap["message"])
        self.assertTrue(seen)
        self.assertTrue(all(msg.startswith("正在更新") for msg, _eta in seen))
        self.assertTrue(any(eta is not None and eta > 0 for _msg, eta in seen))
        ready = (tmp / "pending-update" / "READY").read_text(encoding="utf-8").strip()
        self.assertEqual(ready, "1.4.0")
        self.assertTrue((tmp / "pending-update" / "tree" / "backend" / "config.py").is_file())
        self.assertEqual(app_update.OVERALL_DOWNLOAD_DEADLINE, None)
        self.assertTrue(any("releases/latest" in url for url in calls))
        self.assertTrue(any("/zip/refs/tags/" in url for url in calls))
        # The first tag URL succeeded, so mirrors were not required.
        self.assertEqual(sum("/zip/" in url for url in calls), 1)

    def test_check_failure_leaves_the_app_usable(self):
        def opener(req, timeout):
            raise TimeoutError("slow proxy")

        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        mgr = app_update.UpdateManager(tmp, "1.3.1", opener=opener)
        mgr.run()
        snap = mgr.snapshot()
        self.assertEqual(snap["phase"], "idle")
        self.assertEqual(snap["message"], "")
        self.assertFalse(snap["newer"])

    def test_same_version_does_not_download(self):
        calls = []

        def opener(req: Request, timeout):
            calls.append(req.full_url)
            body = json.dumps({"tag_name": "v1.3.1"}).encode()
            return _Body(body)

        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        mgr = app_update.UpdateManager(tmp, "1.3.1", opener=opener)
        mgr.run()
        self.assertEqual(mgr.snapshot()["phase"], "idle")
        self.assertFalse(any("/zip/" in url for url in calls))

    def test_unsafe_archive_does_not_escape_and_stays_usable(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.txt", "nope")
        bad = buf.getvalue()

        def opener(req: Request, timeout):
            if "releases/latest" in req.full_url:
                body = json.dumps({"tag_name": "v9.9.9"}).encode()
                return _Body(body)
            return _Body(bad)

        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        mgr = app_update.UpdateManager(tmp, "1.3.1", opener=opener)
        mgr.run()
        snap = mgr.snapshot()
        self.assertEqual(snap["phase"], "failed")
        self.assertIn("可以继续使用", snap["message"])
        self.assertFalse((tmp / "evil.txt").exists())
        self.assertFalse((tmp.parent / "evil.txt").exists())


class WindowTests(unittest.TestCase):
    def test_preparing_opens_without_waiting_out_the_old_timeout(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"ok":true,"app":"media-transcriber","preparing":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        os.environ["MT_HOST"] = "127.0.0.1"
        os.environ["MT_PORT"] = str(port)
        started = time.time()
        kind = desktop_window.wait_until_up("", seconds=90)
        elapsed = time.time() - started
        self.assertEqual(kind, "preparing")
        self.assertLess(elapsed, 3)

    def test_ready_ping(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"ok":true,"app":"media-transcriber","preparing":false}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        os.environ["MT_HOST"] = "127.0.0.1"
        os.environ["MT_PORT"] = str(port)
        self.assertEqual(desktop_window.wait_until_up("", seconds=5), "ready")

    def test_nothing_listening_does_not_exit(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        os.environ["MT_HOST"] = "127.0.0.1"
        os.environ["MT_PORT"] = str(port)
        kind = desktop_window.wait_until_up("", seconds=0.6)
        self.assertEqual(kind, "down")

    def test_source_does_not_exit_with_the_old_failure(self):
        text = (ROOT / "desktop_window.py").read_text(encoding="utf-8")
        self.assertNotIn("本机服务没有起来", text)


class ModeTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in ("MT_AUTO_UPDATE", "MT_UPDATE_PROMPT", "MT_TEMP_DIR")
        }
        app_update.reset_for_tests()

    def tearDown(self):
        for key, old in self._saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        app_update.reset_for_tests()

    def _root(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        os.environ["MT_TEMP_DIR"] = str(tmp / "temp")
        return tmp

    def _opener(self, calls, notes, payload=None, html_url=None):
        body = payload if payload is not None else _zip_bytes()

        def opener(req: Request, timeout):
            calls.append(req.full_url)
            if "releases/latest" in req.full_url:
                raw = json.dumps({
                    "tag_name": "v1.4.0",
                    "body": notes,
                    "html_url": html_url or "https://github.com/hotcatty/media-transcriber/releases/tag/v1.4.0",
                }).encode()
                return _Body(raw)
            return _Body(body, chunk=2048, delay=0)

        return opener

    def test_mac_prompt_returns_notes_and_does_not_download_until_confirm(self):
        self._root()
        os.environ["MT_UPDATE_PROMPT"] = "1"
        os.environ.pop("MT_AUTO_UPDATE", None)
        calls = []
        notes = "## 安装方式\n**Mac**\n- 在应用里更新\n"
        opener = self._opener(calls, notes)
        checked = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertTrue(checked["prompt"])
        self.assertEqual(checked["phase"], "available")
        self.assertTrue(checked["newer"])
        self.assertEqual(checked["notes"], notes)
        self.assertEqual(
            checked["url"],
            "https://github.com/hotcatty/media-transcriber/releases/tag/v1.4.0",
        )
        self.assertFalse(any("/zip/" in url for url in calls))
        self.assertIsNone(checked["percent"])

        started = app_update.confirm_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertTrue(started["prompt"])
        self.assertEqual(started["phase"], "staged")
        self.assertEqual(started["notes"], notes)
        self.assertEqual(started["percent"], 100.0)
        self.assertIn("可以继续使用", started["message"])
        self.assertEqual(sum("/zip/" in url for url in calls), 1)

    def test_confirm_shows_downloading_before_a_slow_transfer_finishes(self):
        self._root()
        os.environ["MT_UPDATE_PROMPT"] = "1"
        os.environ.pop("MT_AUTO_UPDATE", None)
        gate = threading.Event()
        calls = []

        def opener(req: Request, timeout):
            calls.append(req.full_url)
            if "releases/latest" in req.full_url:
                raw = json.dumps({
                    "tag_name": "v1.4.0",
                    "body": "慢速更新",
                    "html_url": "https://github.com/hotcatty/media-transcriber/releases/tag/v1.4.0",
                }).encode()
                return _Body(raw)
            gate.wait(5)
            return _Body(_zip_bytes())

        checked = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertEqual(checked["phase"], "available")
        started = app_update.confirm_for_request(
            "1.3.1", local=True, opener=opener, background=True,
        )
        self.assertTrue(started["prompt"])
        self.assertEqual(started["phase"], "downloading")
        self.assertEqual(started["notes"], "慢速更新")
        self.assertIsNone(started["percent"])
        self.assertIn("正在更新", started["message"])
        gate.set()
        phase = started["phase"]
        for _ in range(50):
            if phase in ("staged", "failed"):
                break
            time.sleep(0.05)
            phase = app_update.status_for_request(
                "1.3.1", local=True, background=False,
            )["phase"]
        self.assertEqual(phase, "staged")

    def test_windows_auto_still_downloads_without_a_prompt(self):
        self._root()
        os.environ["MT_AUTO_UPDATE"] = "1"
        os.environ.pop("MT_UPDATE_PROMPT", None)
        calls = []
        notes = "Windows 打开后自动同步"
        opener = self._opener(calls, notes)
        data = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertFalse(data["prompt"])
        self.assertEqual(data["phase"], "staged")
        self.assertEqual(data["notes"], notes)
        self.assertTrue(any("/zip/" in url for url in calls))
        again = app_update.confirm_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertFalse(again["prompt"])
        self.assertEqual(sum("/zip/" in url for url in calls), 1)

    def test_prompt_wins_when_both_flags_are_set(self):
        self._root()
        os.environ["MT_AUTO_UPDATE"] = "1"
        os.environ["MT_UPDATE_PROMPT"] = "1"
        calls = []
        opener = self._opener(calls, "notes")
        data = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertTrue(data["prompt"])
        self.assertEqual(data["phase"], "available")
        self.assertFalse(any("/zip/" in url for url in calls))

    def test_public_and_non_local_stay_idle(self):
        calls = []
        opener = self._opener(calls, "should not load")
        os.environ["MT_UPDATE_PROMPT"] = "1"
        data = app_update.status_for_request(
            "1.3.1", local=False, opener=opener, background=False,
        )
        self.assertFalse(data["prompt"])
        self.assertFalse(data["newer"])
        self.assertEqual(data["notes"], "")
        self.assertEqual(data["phase"], "idle")
        self.assertEqual(calls, [])
        confirmed = app_update.confirm_for_request(
            "1.3.1", local=False, opener=opener, background=False,
        )
        self.assertEqual(confirmed["phase"], "idle")
        self.assertEqual(calls, [])

    def test_link_only_check_includes_notes_and_does_not_download(self):
        os.environ.pop("MT_AUTO_UPDATE", None)
        os.environ.pop("MT_UPDATE_PROMPT", None)
        calls = []
        notes = "只显示链接"
        opener = self._opener(calls, notes)
        data = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertFalse(data["prompt"])
        self.assertTrue(data["newer"])
        self.assertEqual(data["phase"], "idle")
        self.assertEqual(data["notes"], notes)
        self.assertFalse(any("/zip/" in url for url in calls))

    def test_release_timeout_is_not_sent_as_the_body(self):
        seen = {}

        def opener(req, data=None, timeout=None):
            seen["data"] = data
            seen["timeout"] = timeout
            if not isinstance(timeout, (int, float)):
                raise TypeError("POST data should be bytes or a file object, not int")
            raw = json.dumps({
                "tag_name": "v1.3.4",
                "body": "notes",
                "html_url": "https://github.com/hotcatty/media-transcriber/releases/latest",
            }).encode()
            return _Body(raw)

        os.environ.pop("MT_AUTO_UPDATE", None)
        os.environ.pop("MT_UPDATE_PROMPT", None)
        data = app_update.status_for_request(
            "1.3.4", local=True, opener=opener, background=False,
        )
        self.assertIsNone(seen["data"])
        self.assertEqual(seen["timeout"], 3)
        self.assertEqual(data.get("message"), "")
        self.assertNotIn("出了点问题", json.dumps(data, ensure_ascii=False))

    def test_unknown_size_has_no_percent(self):
        self.assertIsNone(app_update.progress_percent(0, None))
        self.assertEqual(app_update.progress_percent(50, 200), 25.0)
        self.assertEqual(app_update.progress_percent(500, 200), 100.0)

    def test_release_page_opens_in_the_system_browser(self):
        seen = []
        page = "https://github.com/hotcatty/media-transcriber/releases/latest"
        self.assertTrue(app_update.open_release_page(page, runner=seen.append))
        self.assertEqual(seen[0][-1], page)
        self.assertNotIn("shell=True", seen[0])
        self.assertFalse(app_update.open_release_page("javascript:alert(1)", runner=seen.append))
        self.assertFalse(app_update.open_release_page(
            "https://evil.example/hotcatty/media-transcriber/releases/latest",
            runner=seen.append,
        ))
        self.assertFalse(app_update.open_release_page(
            "https://github.com/hotcatty/media-transcriber/issues/1",
            runner=seen.append,
        ))
        self.assertEqual(len(seen), 1)

    def test_bad_release_url_falls_back_to_the_known_page(self):
        calls = []

        def opener(req: Request, timeout):
            calls.append(req.full_url)
            raw = json.dumps({
                "tag_name": "v9.0.0",
                "body": "notes",
                "html_url": "https://example.com/releases/latest",
            }).encode()
            return _Body(raw)

        os.environ["MT_UPDATE_PROMPT"] = "1"
        data = app_update.status_for_request(
            "1.3.1", local=True, opener=opener, background=False,
        )
        self.assertEqual(data["notes"], "notes")
        self.assertEqual(data["url"], "https://github.com/hotcatty/media-transcriber/releases/latest")


class LaunchOrderTests(unittest.TestCase):
    def test_mac_cold_start_does_not_download_before_the_window(self):
        text = LAUNCHER.read_text(encoding="utf-8")
        cold = text.split("acquire_launch_lock", 1)[1]
        self.assertNotIn("refresh_app", cold)
        self.assertNotIn("codeload.github.com", cold)
        fast = cold.split("# FAST_PATH_START", 1)[1].split("# FAST_PATH_END", 1)[0]
        self.assertLess(fast.index("start_server"), fast.index("open_desktop_window"))
        slow = cold.split("# SLOW_PATH_START", 1)[1].split("# SLOW_PATH_END", 1)[0]
        self.assertLess(slow.index("open_desktop_window"), slow.index("ensure_uv"))
        self.assertLess(cold.index("use_local_app"), cold.index("# FAST_PATH_START"))
        self.assertLess(cold.index("apply_staged_update"), cold.index("install_shipped_launcher"))
        self.assertLess(cold.index("install_shipped_launcher"), cold.index("# FAST_PATH_START"))
        self.assertIn("! helper_ready && ! server_pid_alive", text)
        shipped = text.split("install_shipped_launcher() {", 1)[1].split("\ndeps_ready()", 1)[0]
        self.assertNotIn("curl", shipped)
        self.assertNotIn("codeload.github.com", shipped)
        self.assertNotIn("zipball", text)
        self.assertNotIn("refresh_app", text)
        self.assertIn("FAST_PATH_START", shipped)
        self.assertIn("launcher_ver_newer", shipped)
        self.assertIn(
            '"$RESOURCES/app/packaging/macos/Transcriber.app/Contents/MacOS/launcher"',
            shipped,
        )
        self.assertNotIn("github_fetch", fast)
        self.assertNotIn("curl", fast)
        self.assertIn("正在安装依赖", slow)
        self.assertIn("正在准备音频组件", slow)
        self.assertIn("PIP_TIMEOUT_SEC=720", text)
        self.assertIn("INSTALL_TIMEOUT_SEC=1200", text)
        self.assertIn("DOWNLOAD_TIMEOUT_SEC=300", text)
        self.assertIn("run_with_timeout", text)
        self.assertIn("请退出后重新打开", text)
        self.assertIn("copy_bundled_ffmpeg", text)
        waiting = (ROOT / "packaging/macos/Transcriber.app/Contents/Resources/waiting.html").read_text(encoding="utf-8")
        self.assertIn("j.error", waiting)
        self.assertIn("j.message", waiting)
        splash = (ROOT / "desktop_splash.py").read_text(encoding="utf-8")
        self.assertIn("first-run.json", splash)
        self.assertIn("还在继续", text)
        build = (ROOT / "packaging/build-macos-zip.sh").read_text(encoding="utf-8")
        self.assertIn(
            'cp "$SRC/Contents/MacOS/launcher" "$LAUNCHER_PAYLOAD/launcher"',
            build,
        )
        self.assertIn("ffmpeg-darwin-arm64.gz", build)
        self.assertIn("ffmpeg-cache", build)
        self.assertIn("reuse cached", build)

    @unittest.skipIf(sys.platform == "win32", "macOS Bash launcher; Windows version comparison is tested in PowerShell")
    def test_version_compare(self):
        def newer(a, b):
            proc = subprocess.run(
                ["bash", str(LAUNCHER), "--compare-versions", a, b],
                check=False,
            )
            return proc.returncode == 0

        self.assertTrue(newer("1.3.1", "1.3.0"))
        self.assertFalse(newer("1.3.0", "1.3.1"))
        self.assertFalse(newer("1.3.0", "1.3.0"))
        self.assertTrue(newer("1.10.0", "1.9.0"))

    def test_windows_cold_start_does_not_download_before_the_window(self):
        text = WINDOWS.read_text(encoding="utf-8")
        self.assertNotIn("Refresh-App", text)
        self.assertNotIn("codeload.github.com", text)
        fast = text.split("# FAST_PATH_START", 1)[1].split("# FAST_PATH_END", 1)[0]
        self.assertLess(fast.index("Start-Server"), fast.index("Open-DesktopWindow"))
        slow = text.split("# SLOW_PATH_START", 1)[1].split("# SLOW_PATH_END", 1)[0]
        self.assertLess(slow.index("Open-PreparationWindow"), slow.index("Ensure-Uv"))
        self.assertIn("Test-ServerPidAlive", text)

    def test_mac_waits_for_the_popup_and_windows_still_auto_syncs(self):
        mac = LAUNCHER.read_text(encoding="utf-8")
        win = WINDOWS.read_text(encoding="utf-8")
        self.assertIn("export MT_UPDATE_PROMPT=1", mac)
        self.assertIn("unset MT_AUTO_UPDATE", mac)
        self.assertNotIn("export MT_AUTO_UPDATE=1", mac)
        self.assertIn('$env:MT_AUTO_UPDATE = "1"', win)
        self.assertIn("Remove-Item Env:MT_UPDATE_PROMPT", win)
        self.assertNotIn("$env:MT_UPDATE_PROMPT", win)

    def test_update_popup_is_local_and_the_link_does_not_navigate_the_window(self):
        html = (ROOT / "static/index.html").read_text(encoding="utf-8")
        js = (ROOT / "static/app.js").read_text(encoding="utf-8")
        main = (ROOT / "backend/main.py").read_text(encoding="utf-8")
        self.assertIn('id="updateTitle">有新版本</h2>', html)
        self.assertIn('id="updateConfirm">更新</button>', html)
        self.assertIn('class="update-gh"', html)
        self.assertIn("<span>有新版本</span>", html)
        self.assertNotIn('id="updateLink" hidden target="_blank"', html)
        self.assertIn("if (body.prompt && isLocalHelper())", js)
        self.assertIn("function confirmDesktopUpdate()", js)
        self.assertIn("/api/open-external", js)
        self.assertIn("isLocalHelper()", js)
        self.assertIn("status_for_request", main)
        self.assertIn("confirm_for_request", main)
        self.assertIn("open_release_page", main)
        self.assertIn("not config.PUBLIC_WEB", main)
        self.assertNotIn('id="updateStatus"', html)
        self.assertNotIn("updateStatus", js)
        self.assertNotIn("paintUpdateBanner", js)


class DockLauncherTests(unittest.TestCase):
    def _layout(self, tmp: Path):
        here = tmp / "猫听转文字.app" / "Contents" / "MacOS"
        here.mkdir(parents=True)
        data = tmp / "data"
        res = tmp / "Resources"
        bundled = res / "app" / "packaging" / "macos" / "Transcriber.app" / "Contents" / "MacOS"
        bundled.mkdir(parents=True)
        pending = data / "pending-update" / "tree" / "packaging" / "macos" / "Transcriber.app" / "Contents" / "MacOS"
        pending.mkdir(parents=True)
        return here, data, res, bundled / "launcher", pending / "launcher"

    def _refresh(self, here: Path, data: Path, res: Path) -> subprocess.CompletedProcess:
        log = data / "refresh.log"
        return subprocess.run(
            ["bash", str(LAUNCHER), "--refresh-dock-launcher", str(here), str(data), str(res), str(log)],
            check=False,
            text=True,
            capture_output=True,
        )

    @unittest.skipIf(sys.platform == "win32", "macOS Bash launcher")
    def test_shell_refresh_keeps_the_newer_launcher_and_replaces_the_blocker(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        here, data, res, bundled, pending = self._layout(tmp)
        dest = here / "launcher.bash"
        dest.write_text('#!/bin/bash\nLAUNCHER_VER="20261209b"\n# FAST_PATH_START\necho keep\n', encoding="utf-8")
        bundled.write_text('#!/bin/bash\nLAUNCHER_VER="20261113a"\n# FAST_PATH_START\necho old\n', encoding="utf-8")
        proc = self._refresh(here, data, res)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("echo keep", dest.read_text(encoding="utf-8"))

        dest.write_text('#!/bin/bash\nLAUNCHER_VER="20261006b"\nrefresh_app\n', encoding="utf-8")
        bundled.write_text('#!/bin/bash\nLAUNCHER_VER="20261209b"\n# FAST_PATH_START\necho bundled\n', encoding="utf-8")
        pending.write_text('#!/bin/bash\nLAUNCHER_VER="20261209c"\n# FAST_PATH_START\necho pending\n', encoding="utf-8")
        proc = self._refresh(here, data, res)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = dest.read_text(encoding="utf-8")
        self.assertIn("echo pending", text)
        self.assertIn("FAST_PATH_START", text)
        self.assertNotIn("refresh_app", text)

        blocker = bundled.read_text(encoding="utf-8")
        bundled.write_text('#!/bin/bash\nLAUNCHER_VER="20270101a"\nno fast path\n', encoding="utf-8")
        proc = self._refresh(here, data, res)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(dest.read_text(encoding="utf-8"), text)
        bundled.write_text(blocker, encoding="utf-8")

    def test_python_refresh_replaces_only_a_newer_fast_path_launcher(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        app_dir = tmp / "installed"
        src = app_dir / "packaging" / "macos" / "Transcriber.app" / "Contents" / "MacOS" / "launcher"
        src.parent.mkdir(parents=True)
        home = tmp / "home"
        dest = home / "Applications" / "猫听转文字.app" / "Contents" / "MacOS" / "launcher.bash"
        dest.parent.mkdir(parents=True)
        other = home / "Applications" / "Other.app" / "Contents" / "MacOS" / "launcher.bash"
        other.parent.mkdir(parents=True)
        other.write_text("leave me\n", encoding="utf-8")

        src.write_text('#!/bin/bash\nLAUNCHER_VER="20261113a"\n# FAST_PATH_START\n', encoding="utf-8")
        dest.write_text('#!/bin/bash\nLAUNCHER_VER="20261209b"\n# FAST_PATH_START\necho keep\n', encoding="utf-8")
        self.assertFalse(dock_launcher.install_dock_launcher(app_dir, home))
        self.assertIn("echo keep", dest.read_text(encoding="utf-8"))

        dest.write_text('#!/bin/bash\nLAUNCHER_VER="20261006b"\nrefresh_app\n', encoding="utf-8")
        self.assertTrue(dock_launcher.install_dock_launcher(app_dir, home))
        self.assertIn("FAST_PATH_START", dest.read_text(encoding="utf-8"))
        self.assertEqual(other.read_text(encoding="utf-8"), "leave me\n")

        src.write_text('#!/bin/bash\nLAUNCHER_VER="20270101a"\nno fast path\n', encoding="utf-8")
        kept = dest.read_text(encoding="utf-8")
        self.assertFalse(dock_launcher.install_dock_launcher(app_dir, home))
        self.assertEqual(dest.read_text(encoding="utf-8"), kept)
        py = (ROOT / "backend" / "dock_launcher.py").read_text(encoding="utf-8")
        self.assertNotIn("urllib", py)
        self.assertNotIn("github.com", py)
        self.assertNotIn("updateStatus", (ROOT / "backend" / "main.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
