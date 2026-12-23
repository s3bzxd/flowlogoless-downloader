from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys


# --------------------------------------------------------------------------
# Browsers whose login can be borrowed ("Use my browser login")
# --------------------------------------------------------------------------
def _firefox_family_profile() -> tuple[str, str] | None:
    """Most recently used Firefox-style profile (Firefox, Zen, LibreWolf) as (label, folder)."""
    appdata = Path(os.environ.get("APPDATA", ""))
    home = Path.home()
    roots = [
        ("Zen", appdata / "zen" / "Profiles"), ("Zen", home / "Library/Application Support/Zen/Profiles"),
        ("Zen", home / ".zen"), ("Zen", home / ".var/app/app.zen_browser.zen/.zen"),
        ("Firefox", appdata / "Mozilla" / "Firefox" / "Profiles"),
        ("Firefox", home / "Library/Application Support/Firefox/Profiles"),
        ("Firefox", home / ".mozilla/firefox"),
        ("LibreWolf", appdata / "librewolf" / "Profiles"), ("LibreWolf", home / ".librewolf"),
    ]
    best, newest = None, 0.0
    for label, root in roots:
        if not root.is_dir():
            continue
        for d in root.iterdir():
            ck = d / "cookies.sqlite"
            if ck.is_file() and ck.stat().st_mtime > newest:
                best, newest = (label, str(d)), ck.stat().st_mtime
    return best


def installed_browsers() -> list[tuple[str, tuple]]:
    """Browsers on this PC that have login data, as (display name, yt-dlp cookiesfrombrowser tuple)."""
    found: list[tuple[str, tuple]] = []
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    for label, folder in (
        ("Edge", local / "Microsoft/Edge/User Data"), ("Chrome", local / "Google/Chrome/User Data"),
        ("Brave", local / "BraveSoftware/Brave-Browser/User Data"), ("Vivaldi", local / "Vivaldi/User Data"),
        ("Edge", home / "Library/Application Support/Microsoft Edge"),
        ("Chrome", home / "Library/Application Support/Google/Chrome"),
        ("Brave", home / "Library/Application Support/BraveSoftware/Brave-Browser"),
        ("Edge", home / ".config/microsoft-edge"), ("Chrome", home / ".config/google-chrome"),
        ("Brave", home / ".config/BraveSoftware/Brave-Browser"),
    ):
        if folder.is_dir() and not any(l == label for l, _ in found):
            found.append((label, (label.lower(),)))
    ff = {}
    appdata = Path(os.environ.get("APPDATA", ""))
    roots = [("Zen", appdata / "zen" / "Profiles"), ("Zen", home / "Library/Application Support/Zen/Profiles"),
             ("Zen", home / ".zen"), ("Firefox", appdata / "Mozilla/Firefox/Profiles"),
             ("Firefox", home / "Library/Application Support/Firefox/Profiles"), ("Firefox", home / ".mozilla/firefox"),
             ("LibreWolf", appdata / "librewolf/Profiles"), ("LibreWolf", home / ".librewolf")]
    for label, root in roots:
        if root.is_dir():
            for d in root.iterdir():
                ck = d / "cookies.sqlite"
                if ck.is_file() and ck.stat().st_mtime > ff.get(label, (0, ""))[0]:
                    ff[label] = (ck.stat().st_mtime, str(d))
    for label, (_, d) in ff.items():
        found.insert(0, (label, ("firefox", d)))
    return found


def detect_default_browser() -> tuple[str, tuple] | None:
    """Return (display name, yt-dlp cookiesfrombrowser tuple) for the default web browser, or None."""
    names = (("zen", "Zen"), ("brave", "Brave"), ("msedge", "Edge"), ("edge", "Edge"), ("firefox", "Firefox"),
             ("librewolf", "LibreWolf"), ("vivaldi", "Vivaldi"), ("opera", "Opera"), ("chromium", "Chromium"),
             ("chrome", "Chrome"), ("safari", "Safari"))

    def match(*texts: str):
        joined = " ".join(t or "" for t in texts).lower()
        for key, label in names:
            if key in joined:
                if label in ("Zen", "Firefox", "LibreWolf"):
                    found = _firefox_family_profile()
                    if found:
                        return (found[0], ("firefox", found[1]))
                    return (label, ("firefox",))
                return (label, (label.lower(),))
        return None
    try:
        if os.name == "nt":
            import winreg
            ids = []
            for scheme in ("https", "http"):
                try:
                    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\%s\UserChoice" % scheme)
                    ids.append(winreg.QueryValueEx(k, "ProgId")[0])
                except OSError:
                    pass
            if any("zen" in i.lower() for i in ids):
                return match("zen")
            return match(*ids[:1]) or match(*ids)
        if sys.platform == "darwin":
            import plistlib
            path = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
            for h in plistlib.loads(path.read_bytes()).get("LSHandlers", []):
                if h.get("LSHandlerURLScheme") == "https":
                    return match(h.get("LSHandlerRoleAll"))
            return ("Safari", ("safari",))
        r = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True, text=True, timeout=5)
        return match(r.stdout)
    except Exception:  # noqa: BLE001
        return None
