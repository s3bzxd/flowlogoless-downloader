from __future__ import annotations

from .config import APP_VERSION
from .config import FROZEN
from .config import NOWIN
from .config import UPDATE_REPO
from .helpers import clean_error
from .helpers import is_installed
from .helpers import version_tuple
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request


class UpdaterMixin:
    """Part of Api (see engine.py)."""

    # ---- app updates (from this app's GitHub releases) ----------------------
    def check_app_update(self) -> dict:
        if not UPDATE_REPO:
            return {"state": "off"}
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                                         headers={"User-Agent": "FlowlogolessDownloader", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                rel = json.loads(r.read())
            # the tag is always "alpha", so the version number is read from the release title
            latest = str(rel.get("name") or "").split(" ")[-1].lstrip("v")
            if version_tuple(latest) <= version_tuple(APP_VERSION):
                return {"state": "current"}
            self._release = {"version": latest, "page": f"https://github.com/{UPDATE_REPO}/releases/latest",
                             "asset": next((a for a in rel.get("assets") or [] if str(a.get("name")).endswith("Setup.exe")), None)}
            self.log("INFO", f"Version {latest} is available")
            return {"state": "new", "version": latest, "installed": is_installed()}
        except Exception as e:  # noqa: BLE001
            self.log("WARN", f"Couldn't check for updates: {clean_error(e)}")
            code = getattr(e, "code", None)  # set for web errors
            if code == 404:
                why = "No release found. The GitHub repository must be public and have a published release."
            elif code in (403, 429):
                why = "GitHub is limiting requests right now. Try again in an hour."
            else:
                why = f"Couldn't check for updates: {clean_error(e)}"
            return {"state": "error", "text": why}

    def install_update(self) -> dict:
        """Installed copy: download the new installer, check it, run it and close. Portable copy: open the download page."""
        rel = self._release
        if not rel:
            return {"ok": False, "text": "No update to install."}
        asset = rel.get("asset")
        if not is_installed() or not asset:
            os.startfile(rel["page"]) if os.name == "nt" else self._open(rel["page"])  # type: ignore[attr-defined]
            return {"ok": True, "text": "The download page is open in your browser."}
        try:
            url = str(asset["browser_download_url"])
            if not url.startswith(f"https://github.com/{UPDATE_REPO}/releases/download/"):
                raise ValueError("unexpected download address")
            dest = Path(tempfile.mkdtemp(prefix="flowlogoless_update_")) / "FlowlogolessSetup.exe"
            digest = hashlib.sha256()
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "FlowlogolessDownloader"}), timeout=60) as r, open(dest, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    digest.update(chunk)
            if dest.stat().st_size != asset.get("size"):
                raise ValueError("the download was incomplete")
            if asset.get("digest") and asset["digest"] != "sha256:" + digest.hexdigest():
                raise ValueError("the downloaded file failed its check")
            # without this, the new app would think it is part of the old one that started the installer
            env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
            subprocess.Popen([str(dest), "/SILENT", "/CLOSEAPPLICATIONS"], env=env)
            threading.Timer(1.0, self._window.destroy).start()
            return {"ok": True, "text": "Installing the update…"}
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Update failed: {clean_error(e)}")
            return {"ok": False, "text": f"Update failed: {clean_error(e)}"}

    # ---- yt-dlp update -----------------------------------------------------
    def update_ytdlp(self) -> None:
        if FROZEN:
            self._emit("toast", {"text": "This app has yt-dlp built in. If downloads stop working, get the newest build of Flowlogoless Downloader (it ships with an updated yt-dlp).", "kind": "info"})
            return
        self.log("INFO", "Updating yt-dlp…")
        self._emit("update", {"state": "running"})

        def work():
            try:
                r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp"], capture_output=True, text=True,
                                   timeout=300, creationflags=NOWIN)
                ok = r.returncode == 0
                tail = (r.stdout if ok else r.stderr).strip().splitlines()[-1:] or [""]
                msg = "Updated. Restart the app to use the new version." if ok else f"Update failed: {tail[0]}"
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"Update failed: {e}"
            self.log("INFO" if ok else "ERROR", msg)
            self._emit("update", {"state": "done" if ok else "error", "text": msg})

        self._bg(work)
