"""Copy a newer local Mac launcher into the Dock app.

The Dock icon runs Contents/MacOS/launcher.bash. Updating Application
Support does not replace that script, so a slow GitHub download can keep
the old launcher in front of the window. This writes a newer copy that is
already on disk. It does not download anything.
"""
from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

APP_NAME = "猫听转文字.app"
_REL = Path("packaging/macos/Transcriber.app/Contents/MacOS/launcher")
_MARKER = "FAST_PATH_START"
_MAX_BYTES = 1024 * 1024


def launcher_version(text: str) -> str:
    prefix = 'LAUNCHER_VER="'
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix) and stripped.endswith('"') and stripped.count('"') == 2:
            return stripped[len(prefix):-1]
    return ""


def version_newer(left: str, right: str) -> bool:
    """True when left is a later LAUNCHER_VER id. Same width, byte order."""
    if not left or not right or left == right:
        return False
    return left > right


def _read_launcher(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _best_source(app_dir: Path) -> tuple[str, str]:
    roots = [app_dir, app_dir.parent / "pending-update" / "tree"]
    best_text = ""
    best_ver = ""
    for root in roots:
        text = _read_launcher(root / _REL)
        if _MARKER not in text:
            continue
        ver = launcher_version(text)
        if not ver:
            continue
        if not best_ver or version_newer(ver, best_ver):
            best_text = text
            best_ver = ver
    return best_text, best_ver


def _dock_launchers(home: Path) -> list[Path]:
    roots = [home / "Applications"]
    if home == Path.home():
        roots.append(Path("/Applications"))
    found: list[Path] = []
    for root in roots:
        path = root / APP_NAME / "Contents" / "MacOS" / "launcher.bash"
        if path.is_file():
            found.append(path)
    return found


def _is_dock_launcher(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    parts = resolved.parts
    if len(parts) < 4 or resolved.name != "launcher.bash":
        return False
    if parts[-2] != "MacOS" or parts[-3] != "Contents" or parts[-4] != APP_NAME:
        return False
    return True


def _install_one(dest: Path, text: str, version: str) -> bool:
    if not _is_dock_launcher(dest):
        return False
    current = _read_launcher(dest)
    if _MARKER in current:
        current_ver = launcher_version(current)
        if current_ver and not version_newer(version, current_ver):
            return False
    if current == text:
        return False
    tmp = dest.with_name("launcher.bash.new")
    prev = dest.with_name("launcher.bash.prev")
    moved = False
    try:
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        try:
            os.replace(dest, prev)
            moved = True
        except OSError:
            prev.unlink(missing_ok=True)
        os.replace(tmp, dest)
        if moved:
            prev.unlink(missing_ok=True)
    except OSError as exc:
        logger.info("dock launcher refresh skipped: %s", exc)
        tmp.unlink(missing_ok=True)
        if moved and not dest.exists() and prev.exists():
            try:
                os.replace(prev, dest)
            except OSError:
                pass
        return False
    logger.info("installed dock launcher %s", version)
    return True


def install_dock_launcher(app_dir: Path, home: Path | None = None) -> bool:
    """Write a newer launcher into 猫听转文字.app. Local files only."""
    try:
        text, version = _best_source(Path(app_dir))
        if not text or not version:
            return False
        wrote = False
        for dest in _dock_launchers(home or Path.home()):
            if _install_one(dest, text, version):
                wrote = True
        return wrote
    except Exception as exc:
        logger.info("dock launcher refresh skipped: %s", exc)
        return False
