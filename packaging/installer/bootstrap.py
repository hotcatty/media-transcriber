"""First-run installer for the packaged CPython. No package resolver or source builds."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tarfile
import time

SOURCES = (
    ("PyPI", "https://files.pythonhosted.org/packages/"),
    ("阿里云", "https://mirrors.aliyun.com/pypi/packages/"),
    ("清华", "https://pypi.tuna.tsinghua.edu.cn/packages/"),
)
CURL = (str(Path(os.environ["SystemRoot"]) / "System32/curl.exe")
        if os.name == "nt" else "/usr/bin/curl")
PROXY_MODULE = "proxy_tools-0.1.0.tar.gz"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SetupError(Exception):
    pass


def verified(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


class Installer:
    def __init__(self, status, entries):
        self.status = status
        self.cache = status.parent / "install-cache"
        self.entries = entries
        self.total = sum(size for _, size, _ in entries)
        self.history = []
        self.state = dict(step=3, title="正在下载转录组件", message="正在检查已下载的文件", progress=0)

    def report(self, **fields):
        # Only fixed text, package names from the manifest, counts and error codes
        # are shareable. Never copy subprocess output, paths or user settings here.
        self.state.update(fields, events="\n".join(self.history[-10:]))
        tmp = self.status.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        for i in range(10):
            try:
                tmp.replace(self.status)
                break
            except PermissionError:
                if i == 9:
                    raise
                time.sleep(0.05)

    def download(self):
        self.cache.mkdir(parents=True, exist_ok=True)
        self.report()
        complete = 0
        count = 0
        queue = []
        for path, size, digest in self.entries:
            dest = self.cache / Path(path).name
            if verified(dest, size, digest):
                complete += size
                count += 1
            else:
                queue.append((path, size, digest, dest))
        self.history.append(f"cache={count}/{len(self.entries)}")
        # One event loop owns the subprocesses, so a timeout stops all workers.
        active = {}
        preferred = 0
        started = time.monotonic()
        try:
            while queue or active:
                if time.monotonic() - started > 1200:
                    raise SetupError("下载时间超过 20 分钟。请检查网络后重试，已完成的组件会保留。")
                while queue and len(active) < 5:
                    path, size, digest, dest = queue.pop(0)
                    active[dest] = [path, size, digest, list(SOURCES[preferred:] + SOURCES[:preferred]), None]
                partial = 0
                labels = []
                for dest, job in list(active.items()):
                    path, size, digest, sources, proc = job
                    part = dest.with_suffix(f".{os.getpid()}.part")
                    name, base = sources[0]
                    package = dest.name.split("-")[0]
                    if proc is None:
                        part.unlink(missing_ok=True)
                        job[4] = subprocess.Popen(
                            [CURL, "-q", "-fsSL", "--proto", "=https", "--connect-timeout", "8",
                             "--max-time", "480", "--speed-limit", "1024", "--speed-time", "20",
                             "--max-filesize", str(size), "-o", str(part), base + path],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
                    elif proc.poll() is not None:
                        if proc.returncode == 0 and verified(part, size, digest):
                            part.replace(dest)
                            complete += size
                            count += 1
                            preferred = SOURCES.index(sources[0])
                            del active[dest]
                            continue
                        code = f"curl={proc.returncode}" if proc.returncode else "SHA256"
                        self.history.append(f"{package} {name} {code}")
                        if proc.returncode == 23:
                            raise SetupError("无法写入下载文件，请检查磁盘空间和权限后重试。")
                        sources.pop(0)
                        if not sources:
                            raise SetupError(f"{package} 下载或校验失败。已尝试三个下载源，请检查网络后重试。")
                        job[4] = None
                        continue
                    partial += min(size, part.stat().st_size) if part.exists() else 0
                    labels.append(f"{'切换到' if len(sources) < len(SOURCES) else ''}{name} · {package}")
                done = complete + partial
                label = labels[0] if labels else ("下载完成" if not active and not queue else "正在切换下载源")
                self.report(progress=int(done * 100 / self.total), message=(
                    f"{done / 1048576:.1f} / {self.total / 1048576:.1f} MB    ·    已校验 {count} / {len(self.entries)} 个\n{label}"))
                if active:
                    time.sleep(0.2)
        finally:
            for dest, job in active.items():
                proc = job[4]
                if proc and proc.poll() is None:
                    proc.kill()
                    proc.wait()
                dest.with_suffix(f".{os.getpid()}.part").unlink(missing_ok=True)

    def install(self):
        import ensurepip
        bundled = Path(ensurepip.__file__).parent / "_bundled"
        pip = next(bundled.glob("pip-*.whl"))
        site = Path(sysconfig.get_path("purelib"))
        site.mkdir(parents=True, exist_ok=True)
        wheels = []
        for path, _, _ in self.entries:
            file = self.cache / Path(path).name
            if file.name == PROXY_MODULE:
                # The only sdist has one pure Python module. Never execute setup.py.
                with tarfile.open(file) as archive:
                    for member, local in (("proxy_tools/__init__.py", "proxy_tools/__init__.py"),
                                          ("PKG-INFO", "proxy_tools-0.1.0.dist-info/METADATA")):
                        dest = site / local
                        dest.parent.mkdir(exist_ok=True)
                        dest.write_bytes(archive.extractfile("proxy_tools-0.1.0/" + member).read())
            else:
                wheels.append("./" + file.name)
        self.report(step=4, title="正在安装转录组件", message="正在解压已校验的文件", progress=-1)
        script = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')"
        args = [sys.executable, "-X", "utf8", "-I", "-c", script, str(pip), "--isolated", "install",
                "--disable-pip-version-check", "--no-index", "--no-deps", "--force-reinstall",
                "--no-compile", "--no-warn-script-location", "--no-cache-dir", *wheels]
        if sys.platform == "darwin":
            # pip may not modify an externally managed system interpreter. The
            # launcher runs a private, relocatable Python in a fresh staging tree.
            args.extend(["--prefix", sys.prefix, "--ignore-installed"])
        started = time.time()
        proc = subprocess.Popen(args, cwd=self.cache, creationflags=NO_WINDOW,
                                env=dict(os.environ, PIP_CONFIG_FILE=os.devnull))
        deadline = time.monotonic() + 300
        try:
            while proc.poll() is None:
                if time.monotonic() > deadline:
                    raise SetupError("安装超过 5 分钟，请检查磁盘空间后重试。")
                time.sleep(0.5)
                n = 1 + sum(record.stat().st_mtime >= started for record in site.glob("*.dist-info/RECORD")
                            if record.is_file())
                n = min(n, len(self.entries))
                self.report(message=f"已安装 {n} / {len(self.entries)} 个组件",
                            progress=int(n * 100 / len(self.entries)))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode:
            self.history.append(f"pip={proc.returncode}")
            raise SetupError("本机组件安装失败，请检查可用空间后重试。")


def main():
    manifest, status = map(Path, sys.argv[1:])
    installer = Installer(status, json.loads(manifest.read_text(encoding="utf-8")))
    try:
        if sys.version_info[:2] != (3, 12) or (os.name == 'nt' and sys.prefix == sys.base_prefix):
            raise SetupError("运行环境版本不匹配，请重新解压最新安装包。")
        if sys.platform == "darwin" and not (Path(sys.prefix) / "bin/ffprobe").is_file():
            raise SetupError("请使用安装包内置的运行环境。")
        installer.download()
        installer.install()
    except Exception as exc:
        error = str(exc) if isinstance(exc, SetupError) else "无法准备组件，请检查安装包和磁盘空间后重试。"
        installer.history.append(f"{type(exc).__name__} errno={getattr(exc, 'errno', '-')}")
        installer.report(error=error)
        raise


if __name__ == "__main__":
    main()
