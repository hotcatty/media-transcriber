"""Exercise the packaged Mac app with isolated HOME, forced network failure and restart."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

root = Path(__file__).resolve().parent
archive = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "dist/MediaTranscriber-macOS.zip"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def launch(bundle, home, expected):
    data = home / "Library/Application Support/media-transcriber"
    log = home / "Library/Logs/media-transcriber.log"
    status = data / "first-run.json"
    marker = data / "window-ready.txt"
    for path in (marker, status):
        path.unlink(missing_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = dict(os.environ, HOME=str(home), MT_PORT=str(port), UV_OFFLINE="1",
               PIP_NO_INDEX="1", HF_HUB_OFFLINE="1", http_proxy="http://127.0.0.1:1",
               https_proxy="http://127.0.0.1:1", NO_PROXY="", no_proxy="",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    if expected == "clean light install":
        for key in ("http_proxy", "https_proxy", "no_proxy", "NO_PROXY"):
            env.pop(key, None)
    steps = set()
    progress = set()
    start = time.monotonic()
    proc = subprocess.Popen([str(bundle / "Contents/MacOS/launcher")], env=env,
                            cwd=home, start_new_session=True)
    last = None
    try:
        while time.monotonic() - start < (1540 if expected == "clean light install" else 180):
            if status.exists():
                state = json.loads(status.read_text())
                steps.add(state.get("step"))
                if state.get("step") == 3:
                    progress.add(state.get("progress"))
                if state.get("title") != last:
                    last = state.get("title")
                    print(f"{time.monotonic()-start:.1f}s {last or 'done'}", flush=True)
                if state.get("error"):
                    if expected == "offline":
                        assert proc.wait(timeout=8) == 1
                        assert "curl=" in state["events"] and "下载" in state["error"]
                        diag = home / "Library/Logs/media-transcriber-diag.txt"
                        time.sleep(1)
                        report = diag.read_text()
                        assert "curl=" in report and str(home) not in report and "http" not in report, report
                        print("PASS offline failure, automatic source switching and safe report", flush=True)
                        return
                    if expected == "error":
                        assert proc.wait(timeout=6) == 1
                        assert "校验失败" in state["error"]
                        assert (home / "Library/Logs/media-transcriber-diag.txt").is_file()
                        print("PASS corrupt archive produces diagnostics", flush=True)
                        return
                    raise RuntimeError(state["error"])
                if state.get("done") and marker.is_file():
                    assert expected not in ("error", "offline")
                    if expected == "clean light install":
                        assert {2,3,4,5,6}.issubset(steps) and len(progress) >= 3, (steps, progress)
                        print(f"PASS {len(progress)} real download progress updates", flush=True)
                    assert int(marker.read_text()) == int((data / "window.pid").read_text())
                    assert proc.poll() is None
                    with opener.open(origin + "/api/ping", timeout=4) as response:
                        ping = json.load(response)
                    assert ping["app"] == "media-transcriber" and ping["preparing"] is False
                    loaded = time.monotonic() - start
                    print(f"Homepage visible after {loaded:.1f}s", flush=True)
                    with opener.open(origin + "/api/health", timeout=90) as response:
                        health = json.load(response)
                    assert health["ok"] and health["engine"]["faster_whisper_installed"], health
                    if os.uname().machine == "x86_64":
                        assert health["engine"]["local_backend"] == "faster-whisper", health
                    print(f"PASS {expected}: desktop loaded urlInput, backend and audio ready, "
                          f"engine={health['engine']['local_backend']}, {time.monotonic()-start:.1f}s", flush=True)
                    return
            if proc.poll() is not None:
                raise RuntimeError(f"launcher exited: {proc.returncode}")
            time.sleep(0.05)
        raise TimeoutError("Mac launch exceeded test deadline")
    except Exception:
        if log.exists():
            print(log.read_text(errors="replace")[-3500:], flush=True)
        raise
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            time.sleep(0.8)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
        with socket.socket() as probe:
            probe.settimeout(1)
            assert probe.connect_ex(("127.0.0.1", port)) != 0, "Test backend did not exit"


with tempfile.TemporaryDirectory(prefix="猫听 Mac ") as directory:
    work = Path(directory)
    home = work / "测试用户"
    home.mkdir()
    subprocess.run(["ditto", "-x", "-k", str(archive), str(work / "Downloads")], check=True)
    bundle = work / "Downloads/猫听转文字.app"
    data = home / "Library/Application Support/media-transcriber"
    if (bundle / "Contents/Resources/installer").exists():
        launch(bundle, home, "offline")
        launch(bundle, home, "clean light install")
    else:
        launch(bundle, home, "clean offline install")
    runtime = data / ("mac-runtime-" + os.uname().machine)
    assert "offline runtime installed" in (home / "Library/Logs/media-transcriber.log").read_text()
    (data / "temp").mkdir(exist_ok=True)
    (data / "temp/example.txt").write_text("test transcript")
    (data / "cookies.txt").write_text("test login")
    moved = work / "移动后的猫听.app"
    bundle.rename(moved)
    launch(moved, home, "moved app")
    assert "using installed offline runtime" in (home / "Library/Logs/media-transcriber.log").read_text()
    (runtime / "bin/python3.12").unlink()
    launch(moved, home, "interrupted installation")
    assert (data / "temp/example.txt").read_text() == "test transcript"
    assert (data / "cookies.txt").read_text() == "test login"
    print("PASS user files unchanged", flush=True)
    if os.environ.get("MT_TEST_TRANSCRIBE") == "1":
        subprocess.run([str(runtime / "bin/python3.12"), "-I", "-u", str(root / "test-intel-transcription.py")],
                       env=dict(os.environ, HOME=str(home)), check=True, timeout=600)
    (runtime / ".installed").unlink()
    payload = moved / f"Contents/Resources/offline/runtime-{os.uname().machine}.tar.gz"
    payload.write_bytes(b"corrupt-test-payload")
    launch(moved, home, "error")
    assert (runtime / "bin/python3.12").exists()
