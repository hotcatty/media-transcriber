#!/bin/bash
# Build relocatable runtimes on a Mac. Only the build machine needs uv or PyPI.
set -euo pipefail
cd "$(dirname "$0")/../.."
DIST="$PWD/packaging/macos/dist"
FF_CACHE="$DIST/ffmpeg-cache"
mkdir -p "$FF_CACHE" "$DIST/offline"
UV="${MT_BUILD_UV:-uv}"
export MACOSX_DEPLOYMENT_TARGET=13.0
export COPYFILE_DISABLE=1
PY_DIR="${MT_BUILD_PYTHON_DIR:-$DIST/python}"
if [[ -z "${MT_BUILD_PYTHON_DIR:-}" ]]; then
  UV_PYTHON_INSTALL_DIR="$PY_DIR" "$UV" python install --no-bin \
    cpython-3.12.15-macos-aarch64-none cpython-3.12.15-macos-x86_64-none
fi
host="$(uname -m)"
[[ "$host" != arm64 ]] || host=aarch64
python="$PY_DIR/cpython-3.12.15-macos-$host-none/bin/python3.12"
"$python" -I -c 'import sys; assert sys.version_info[:2] == (3, 12)'

audio_binary() {
  local name="$1" arch="$2" output="$3" sha="$4" file
  file="$name-darwin-$arch.gz"
  if [[ ! -s "$FF_CACHE/$file" ]]; then
    curl -fsSL --retry 2 --connect-timeout 15 --max-time 300 \
      "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/$file" -o "$FF_CACHE/$file.part"
    mv "$FF_CACHE/$file.part" "$FF_CACHE/$file"
  else
    echo "reuse cached $file"
  fi
  (cd "$FF_CACHE" && printf '%s  %s\n' "$sha" "$file" | shasum -a 256 -c -)
  gzip -dc "$FF_CACHE/$file" >"$output"
  chmod +x "$output"
}

build_runtime() {
  local arch="$1" platform="$2" tree archive site
  tree="$DIST/runtime-$arch"
  archive="$DIST/offline/runtime-$arch.tar.gz"
  # Use the actual distribution, never uv's absolute, machine-local aliases.
  rm -rf "$tree"
  ditto --norsrc --noextattr "$PY_DIR/cpython-3.12.15-macos-$platform-none" "$tree"
  site="$tree/lib/python3.12/site-packages"
  rm -rf "$site"
  mkdir -p "$site"
  "$UV" pip install --no-config --link-mode copy --python "$python" \
    --python-version 3.12 --python-platform "$platform-apple-darwin" \
    --only-binary av,scipy,numpy,torch,mlx,mlx-metal,llvmlite,onnxruntime,ctranslate2 \
    --index-url https://pypi.org/simple --target "$site" -r requirements.txt \
    -c "packaging/macos/constraints-$arch.txt"
  # Console entry points embed the build host's Python path. We run modules.
  rm -rf "$site/bin" "$site/.lock"
  if [[ "$arch" == arm64 ]]; then
    audio_binary ffmpeg arm64 "$tree/bin/ffmpeg" 8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa
    audio_binary ffprobe arm64 "$tree/bin/ffprobe" d986a8ec7b030899fe66a8a288ed809a3543338705a3ce178cfb85869c5d80be
  else
    audio_binary ffmpeg x64 "$tree/bin/ffmpeg" 929b375c1182d956c51f7ac25e0b2b0411fb01f6f407aa15c9758efeb4242106
    audio_binary ffprobe x64 "$tree/bin/ffprobe" d4da574d6e2e197bd259b47d69cf262df9e312af24ad960444f6d806d3d4c186
  fi
  for name in python3.12 ffmpeg ffprobe; do
    lipo "$tree/bin/$name" -verify_arch "$arch"
  done
  "$python" -I - "$tree" "$arch" <<'PY'
from pathlib import Path
import runpy
import sys
root, arch = Path(sys.argv[1]), sys.argv[2]
# uv rewrites these values with the builder's absolute installation path.
# Resolve them from the relocated interpreter instead.
config = root / "lib/python3.12/_sysconfigdata__darwin_darwin.py"
values = runpy.run_path(str(config))["build_time_vars"]
prefix = values["prefix"]
if not prefix.startswith("/") or prefix == "/":
    raise SystemExit("Unexpected Python installation prefix")
config.write_text(config.read_text().replace(prefix, "{MT_PYTHON_ROOT}") + """
import sys
build_time_vars = {key: value.replace("{MT_PYTHON_ROOT}", sys.base_prefix)
                   if isinstance(value, str) else value
                   for key, value in build_time_vars.items()}
""")
for path in root.rglob("*"):
    if path.is_symlink() and (path.readlink().is_absolute() or not path.resolve(strict=True).is_relative_to(root)):
        raise SystemExit(f"Nonportable link {path}")
site = root / "lib/python3.12/site-packages"
for package in ["fastapi", "uvicorn", "numpy", "webview", "WebKit", "yt_dlp", "faster_whisper"] + (["mlx_whisper"] if arch == "arm64" else []):
    if not (site / package).is_dir():
        raise SystemExit(f"Missing {package} for {arch}")
PY
  tar -czf "$archive.tmp" --exclude __pycache__ --exclude '*.pyc' -C "$tree" .
  mv "$archive.tmp" "$archive"
  shasum -a 256 "$archive" | cut -d ' ' -f 1 >"$archive.sha256"
  ls -lh "$archive"
}
build_runtime arm64 aarch64
build_runtime x86_64 x86_64
