#!/usr/bin/env python3
"""First-launch splash while Python/ffmpeg are still being prepared. Stdlib only."""
import json
import os
import sys
import tkinter as tk
from pathlib import Path


def _status_path() -> Path:
    env = os.environ.get("MT_FIRST_RUN_STATUS") or ""
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/media-transcriber/first-run.json"
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
    return Path(local) / "media-transcriber" / "first-run.json"


def _read_status() -> dict:
    path = _status_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def main() -> None:
    family = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei"
    root = tk.Tk()
    root.title("猫听转文字")
    root.configure(bg="#000000")
    root.minsize(520, 220)
    root.geometry("640x320")
    wrap = tk.Frame(root, bg="#ffffff", padx=40, pady=32)
    wrap.place(relx=0.5, rely=0.5, anchor="center")
    title = tk.Label(
        wrap,
        text="正在准备本机组件",
        font=(family, 18, "normal"),
        bg="#ffffff",
        fg="#000000",
        anchor="w",
        justify="left",
    )
    title.pack(fill="x")
    lead = tk.Label(
        wrap,
        text="第一次需要自动下载运行环境，大约几分钟。窗口会一直开着。",
        font=(family, 16, "normal"),
        bg="#ffffff",
        fg="#00000099",
        wraplength=440,
        anchor="w",
        justify="left",
    )
    lead.pack(fill="x", pady=(12, 0))

    def refresh() -> None:
        data = _read_status()
        error = str(data.get("error") or "").strip()
        message = str(data.get("message") or "").strip()
        heading = str(data.get("title") or "").strip()
        if error:
            title.config(text=heading or "没能准备好")
            lead.config(text=error)
        else:
            if heading:
                title.config(text=heading)
            if message:
                lead.config(text=message)
        root.after(500, refresh)

    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
