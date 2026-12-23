"""Create a portable Python + audio base from both verified full builds."""
import hashlib
from pathlib import Path
import tarfile

dist = Path(__file__).parent / "dist"
out = dist / "light"
out.mkdir(exist_ok=True)
for arch in ("arm64", "x86_64"):
    name = f"runtime-{arch}.tar.gz"
    full = dist / "offline" / name
    dest = out / name
    expected = Path(str(full) + ".sha256").read_text().strip()
    if hashlib.sha256(full.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"Invalid full runtime for {arch}")
    with tarfile.open(full) as source, tarfile.open(dest, "w:gz", compresslevel=5) as target:
        for item in source:
            if "/site-packages/" in item.name or item.name.endswith("/site-packages"):
                continue
            target.addfile(item, source.extractfile(item) if item.isfile() else None)
    Path(str(dest) + ".sha256").write_text(hashlib.sha256(dest.read_bytes()).hexdigest() + "\n")
    Path(str(dest) + ".full").write_text(expected + "\n")
    print(arch, dest.stat().st_size, flush=True)
