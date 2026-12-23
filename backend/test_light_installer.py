"""Run the actual downloader state machine with deterministic network responses."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "packaging/installer"
spec = importlib.util.spec_from_file_location("mt_installer", FOLDER / "bootstrap.py")
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class LiteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="测试用户 ")
        self.addCleanup(temp.cleanup)
        self.status = Path(temp.name) / "first-run.json"
        self.body = b"valid"
        self.filename = "test-1-py3-none-any.whl"
        self.installer = bootstrap.Installer(self.status, [
            ("directory/" + self.filename, len(self.body), hashlib.sha256(self.body).hexdigest())
        ])

    def run_download(self, responses):
        calls = []
        class Transfer:
            def __init__(self, args, **kwargs):
                calls.append(args)
                self.returncode, body = responses.pop(0)
                Path(args[args.index("-o") + 1]).write_bytes(body)

            def poll(self):
                return self.returncode

        with patch.object(bootstrap.subprocess, "Popen", Transfer), patch.object(bootstrap.time, "sleep"):
            self.installer.download()
        return calls

    def test_switch_timeout_then_untrusted_file_then_cache(self):
        calls = self.run_download([(28, b"partial"), (0, b"wrong"), (0, self.body)])
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(set(c[-1] for c in calls)), 3)
        for args in calls:
            self.assertIn("--speed-time", args)
            self.assertIn("--connect-timeout", args)
            self.assertIn("--max-time", args)
            self.assertIn("=https", args)
        state = json.loads(self.status.read_text(encoding="utf-8"))
        self.assertIn("curl=28", state["events"])
        self.assertIn("SHA256", state["events"])
        self.assertEqual(state["progress"], 100)
        self.assertEqual(self.run_download([]), [])
        self.assertNotIn("测试用户", str(state))
        self.assertNotIn("https:", str(state))

    def test_bad_cache_and_fail_closed(self):
        self.installer.cache.mkdir()
        (self.installer.cache / self.filename).write_bytes(b"wrong")
        with self.assertRaises(bootstrap.SetupError):
            self.run_download([(0, b"wrong")] * 3)
        self.assertFalse(list(self.installer.cache.glob("*.part")))
        self.assertEqual(len(self.run_download([(0, self.body)])), 1)
        self.assertEqual((self.installer.cache / self.filename).read_bytes(), self.body)

    def test_manifests_match_locks(self):
        for arch in ("windows", "arm64", "x86_64"):
            lock = ROOT / "packaging" / ("windows/constraints.txt" if arch == "windows"
                                        else f"macos/constraints-{arch}.txt")
            entries = json.loads((FOLDER / f"{arch}.json").read_text())
            names = [str(Path(path).name).split("-")[0].lower() for path, _, _ in entries]
            locked = [l.split("==")[0].split("[")[0].replace("-", "_").lower()
                      for l in lock.read_text().splitlines() if l and not l.startswith("#")]
            self.assertCountEqual(names, locked)
            for path, size, sha in entries:
                self.assertNotIn("..", path)
                self.assertTrue(path.endswith((".whl", bootstrap.PROXY_MODULE)))
                self.assertGreater(size, 0)
                self.assertRegex(sha, r"^[a-f0-9]{64}$")


if __name__ == "__main__":
    unittest.main()
