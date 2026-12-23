"""Exercise the packaged Mac app with an isolated HOME, port and no package indexes."""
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
    start = time.monotonic()
    proc = subprocess.Popen([str(bundle / "Contents/MacOS/launcher")], env=env,
                            cwd=home, start_new_session=True)
    last = None
    try:
        while time.monotonic() - start < 180:
            if status.exists():
                state = json.loads(status.read_text())
                if state.get("title") != last:
                    last = state.get("title")
                    print(f"{time.monotonic()-start:.1f}s {last or 'done'}", flush=True)
                if state.get("error"):
                    if expected == "error":
                        assert proc.wait(timeout=6) == 1
                        assert "校验失败" in state["error"]
                        assert (home / "Library/Logs/media-transcriber-diag.txt").is_file()
                        print("PASS corrupt archive produces diagnostics", flush=True)
                        return
                    raise RuntimeError(state["error"])
                if state.get("done") and marker.is_file():
                    assert expected != "error"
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
                    print(f"PASS {expected}: desktop loaded urlInput, backend and audio ready, "
                          f"engine={health['engine']['local_backend']}, {time.monotonic()-start:.1f}s", flush=True)
                    return
            if proc.poll() is not None:
                raise RuntimeError(f"launcher exited: {proc.returncode}")
            time.sleep(0.2)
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
    launch(bundle, home, "clean offline install")
    assert "offline runtime installed" in (home / "Library/Logs/media-transcriber.log").read_text()
    (data / "temp").mkdir(exist_ok=True)
    (data / "temp/example.txt").write_text("test transcript")
    (data / "cookies.txt").write_text("test login")
    moved = work / "移动后的猫听.app"
    bundle.rename(moved)
    launch(moved, home, "moved app")
    assert "using installed offline runtime" in (home / "Library/Logs/media-transcriber.log").read_text()
    runtime = data / ("mac-runtime-" + os.uname().machine)
    (runtime / "bin/python3.12").unlink()
    launch(moved, home, "interrupted installation")
    assert (data / "temp/example.txt").read_text() == "test transcript"
    assert (data / "cookies.txt").read_text() == "test login"
    print("PASS user files unchanged", flush=True)
    (runtime / ".installed").unlink()
    payload = moved / f"Contents/Resources/offline/runtime-{os.uname().machine}.tar.gz"
    payload.write_bytes(b"corrupt-test-payload")
    launch(moved, home, "error")
    assert (runtime / "bin/python3.12").exists()
