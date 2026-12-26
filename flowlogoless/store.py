from __future__ import annotations

from pathlib import Path
import json
import os
import sys
import threading


# --------------------------------------------------------------------------
# Saved data: settings, history, saved links (one small JSON file)
# --------------------------------------------------------------------------
def config_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "FlowlogolessDownloader"


def default_folder() -> str:
    d = Path.home() / "Downloads"
    return str(d if d.exists() else Path.home())


DEFAULT_SETTINGS = {
    "folder": "",
    "login": False,
    "browser": "",
    "notify": True,
    "overwrite": False,
    "embed": True,
    "subs": False,
    "parallel": 3,
    "turbo": False,
    "tray": True,  # closing the window keeps the app running next to the clock
    "keys": {},  # keyboard shortcuts the person changed
    "fmt": {"container": "MP4", "vcodec": "Auto", "acodec": "Auto", "quality": "Best", "audio_only": False},
}


class Store:
    def __init__(self, path: Path | None = None):
        self.file = path or (config_dir() / "settings.json")
        self.lock = threading.Lock()
        self.data = {"settings": json.loads(json.dumps(DEFAULT_SETTINGS)),
                     "lists": {"history": {"Videos": [], "Audio": [], "Playlists": []}, "saved": [], "plhist": []},
                     "unfinished": {}}   # downloads to bring back after a restart
        try:
            raw = json.loads(self.file.read_text("utf-8"))
            s = raw.get("settings") or {}
            fmt = {**self.data["settings"]["fmt"], **(s.get("fmt") or {})}
            self.data["settings"].update({k: v for k, v in s.items() if k in DEFAULT_SETTINGS})
            self.data["settings"]["fmt"] = fmt
            if isinstance(raw.get("unfinished"), dict):
                self.data["unfinished"] = raw["unfinished"]
            lists = raw.get("lists") or {}
            for k in self.data["lists"]:
                if k in lists:
                    self.data["lists"][k] = lists[k]
        except FileNotFoundError:
            pass
        except Exception:  # keep a copy of a damaged file before it gets overwritten
            try:
                os.replace(self.file, self.file.with_suffix(".bak"))
            except OSError:
                pass
        if not self.data["settings"].get("folder"):
            self.data["settings"]["folder"] = default_folder()

    def save(self) -> None:
        with self.lock:
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.file.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
                os.replace(tmp, self.file)
            except OSError:
                pass
