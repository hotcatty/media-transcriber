#!/bin/bash
# Build the downloadable Mac helper zip for GitHub Releases.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/packaging/macos/Transcriber.app"
DIST="$ROOT/packaging/macos/dist"
STAGE="$DIST/stage"
APP="$STAGE/猫听转文字.app"
ZIP="$DIST/MediaTranscriber-macOS.zip"

rm -rf "$STAGE" "$ZIP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"

rsync -a "$SRC/Contents/Info.plist" "$APP/Contents/"
rsync -a "$SRC/Contents/MacOS/launcher" "$APP/Contents/MacOS/launcher.bash"
rsync -a "$ROOT/packaging/icons/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
clang -arch arm64 -arch x86_64 -mmacosx-version-min=13.0 -Os \
  -o "$APP/Contents/MacOS/launcher" "$ROOT/packaging/macos/stub.c"
clang -arch arm64 -arch x86_64 -mmacosx-version-min=13.0 -Os -fobjc-arc -framework Cocoa \
  -o "$APP/Contents/MacOS/setup" "$ROOT/packaging/macos/setup.m"
chmod +x "$APP/Contents/MacOS/launcher" "$APP/Contents/MacOS/launcher.bash"

APP_RES="$APP/Contents/Resources/app"
mkdir -p "$APP_RES"
cp "$ROOT/start.py" "$ROOT/desktop_window.py" "$ROOT/desktop_splash.py" "$ROOT/requirements.txt" "$ROOT/LICENSE" "$ROOT/README.md" "$APP_RES/"
cp "$ROOT/packaging/icons/app-icon.png" "$APP_RES/"
rsync -a --delete --exclude __pycache__ --exclude temp --exclude .venv \
  "$ROOT/backend/" "$APP_RES/backend/"
rsync -a --delete --exclude __pycache__ \
  --exclude _dl --exclude .DS_Store --exclude aurora.js \
  "$ROOT/static/" "$APP_RES/static/"
# Updates replace Application Support, not MacOS/launcher.bash. Carry the
# script inside the app payload so the next open can write it back.
LAUNCHER_PAYLOAD="$APP_RES/packaging/macos/Transcriber.app/Contents/MacOS"
mkdir -p "$LAUNCHER_PAYLOAD"
cp "$SRC/Contents/MacOS/launcher" "$LAUNCHER_PAYLOAD/launcher"
chmod +x "$LAUNCHER_PAYLOAD/launcher"

# The installer contains both complete runtimes. Never publish a partial build.
if [[ "${1:-}" != "--reuse-runtimes" ]]; then
  /bin/bash "$ROOT/packaging/macos/build-runtime.sh"
fi
OFFLINE="$APP/Contents/Resources/offline"
mkdir -p "$OFFLINE"
for arch in arm64 x86_64; do
  file="runtime-$arch.tar.gz"
  cp "$DIST/offline/$file" "$DIST/offline/$file.sha256" "$OFFLINE/"
  (cd "$OFFLINE" && printf '%s  %s\n' "$(cat "$file.sha256")" "$file" | shasum -a 256 -c -)
done
(
  cd "$STAGE"
  zip -q -r -y -n .gz "$ZIP" "猫听转文字.app"
)
echo "wrote $ZIP"
ls -lh "$ZIP"
