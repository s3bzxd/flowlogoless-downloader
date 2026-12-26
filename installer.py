"""The Flowlogoless Downloader setup and uninstall windows.

It only draws the screen. The actual installing is done by core-setup.exe (made with Inno Setup and packed
inside this file), which also provides the uninstaller. Started with /SILENT (an in-app update), no window
is shown and the arguments go straight to the core installer.

Built a second time without core-setup.exe, this same file is Uninstall.exe.
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

APP = "Flowlogoless Downloader"
APP_ID = "{8F3C2A91-5D4E-4B7A-9C1F-2E6B7A0D4C58}"
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
CORE = HERE / "core-setup.exe"
WEB = HERE / "installer_web"
ENV = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}  # the app we start must not reuse our temp folder


def default_dir() -> str:
    """The folder of an existing install, otherwise the usual per-user programs folder."""
    if os.name == "nt":
        import winreg
        try:
            key = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return winreg.QueryValueEx(k, "InstallLocation")[0].rstrip("\\")
        except OSError:
            pass
    return os.path.join(os.environ.get("LOCALAPPDATA") or str(Path.home()), "Programs", APP)


def core_args(folder: str, desktop: bool, startup: bool) -> list[str]:
    tasks = ",".join(name for name, on in (("desktopicon", desktop), ("startup", startup)) if on)
    return [str(CORE), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS",
            "/NOLAUNCH=1", f"/DIR={folder}", f"/TASKS={tasks}"]


class Bridge:
    """What the page can call."""

    def __init__(self):
        self._window = None
        self._folder = ""
        self._busy = False

    def start_dir(self) -> str:
        return default_dir()

    def browse(self):
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not r:
            return None
        path = Path(r[0])
        return str(path if path.name == APP else path / APP)  # always keep the app in its own folder

    def install(self, folder: str, desktop: bool, startup: bool) -> dict:
        folder = (folder or "").strip().rstrip("\\/")
        if not os.path.isabs(folder):
            return {"ok": False, "text": "Choose a full folder path."}
        self._busy = True
        try:
            code = subprocess.run(core_args(folder, desktop, startup), env=ENV).returncode
        except OSError as e:
            return {"ok": False, "text": f"Setup couldn't start: {e}"}
        finally:
            self._busy = False
        if code:
            return {"ok": False, "text": f"Installation failed (code {code}). Try another folder."}
        self._folder = folder
        return {"ok": True}

    def finish(self, launch: bool) -> None:
        if launch and self._folder:
            subprocess.Popen([os.path.join(self._folder, f"{APP}.exe")], env=ENV)
        threading.Timer(0.1, self._window.destroy).start()


def update_args(args: list[str]) -> list[str]:
    """The app's /SILENT arguments, changed so the core installer shows nothing and doesn't open the app."""
    kept = [a for a in args if a.upper() not in ("/SILENT", "/VERYSILENT")]
    return [str(CORE), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOLAUNCH=1", *kept]


class Updater:
    """What the update page can call."""

    def __init__(self, args: list[str]):
        self._args = args
        self._window = None
        self._busy = True  # stays True until the install ends, so the window can't be closed early
        self.code = 1

    def update(self) -> dict:
        try:
            self.code = subprocess.run(update_args(self._args), env=ENV).returncode
        except OSError as e:
            return {"ok": False, "text": f"The update couldn't start: {e}"}
        finally:
            self._busy = False
        if self.code:
            return {"ok": False, "text": f"The update failed (code {self.code}). Open the app and try again."}
        return {"ok": True}

    def finish(self) -> None:
        try:
            subprocess.Popen([os.path.join(default_dir(), f"{APP}.exe")], env=ENV)
        finally:
            self.close()

    def close(self) -> None:
        threading.Timer(0.1, self._window.destroy).start()


class Remover:
    """What the uninstall page can call."""

    def __init__(self, folder: str):
        self._folder = Path(folder)
        self._window = None
        self._busy = False

    def uninstall(self, wipe: bool) -> dict:
        unins = self._folder / "unins000.exe"
        if not unins.is_file():
            return {"ok": False, "text": "The uninstall files are missing. Run Setup again, then uninstall."}
        self._busy = True
        try:
            if os.name == "nt":  # close the app first, or its files can't be removed
                subprocess.run(["taskkill", "/f", "/t", "/im", f"{APP}.exe"], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            code = subprocess.run([str(unins), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], env=ENV).returncode
            for _ in range(60):  # the uninstaller finishes from a temporary copy of itself
                if not unins.exists():
                    break
                time.sleep(0.5)
            if code or unins.exists():
                return {"ok": False, "text": "Uninstall didn't finish. Close the app and try again."}
            if wipe:
                shutil.rmtree(Path(os.environ.get("APPDATA") or Path.home()) / "FlowlogolessDownloader", ignore_errors=True)
        except OSError as e:
            return {"ok": False, "text": f"Uninstall failed: {e}"}
        finally:
            self._busy = False
        return {"ok": True}

    def finish(self) -> None:
        threading.Timer(0.1, self._window.destroy).start()


def read(name: str) -> str:
    return (WEB / name).read_text("utf-8")


def uninstall_page() -> str:
    """The setup page with the uninstall controls swapped in."""
    html = page("uninstall.js")
    html = html.replace("Alpha · Setup", "Alpha · Uninstall")
    a, b = html.index('<div class="in opt" style="--i:1">'), html.index('<div id="ok"')
    html = html[:a] + read("uninstall_body.html") + html[b:]
    return html.replace("Ready to go", "Uninstalled").replace(">Install</button>", ">Uninstall</button>")


def page(script: str = "setup.js", template: str = "setup.html") -> str:
    icon = HERE / "icon.ico"
    data = base64.b64encode(icon.read_bytes()).decode("ascii") if icon.is_file() else ""
    html = read(template).replace("__CSS__", read("style.css")).replace("__LOGO__", f"data:image/x-icon;base64,{data}")
    return html.replace("__JS__", read(script))


def dark_title_bar(window) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = wintypes.HWND(window.native.Handle.ToInt64())
        for attr, value in ((20, 1), (35, 0x000E0907), (34, 0x000E0907)):
            v = ctypes.c_int(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:  # noqa: BLE001
        pass


def show_update(args: list[str]) -> None:
    bridge = Updater(args)
    try:
        import webview
        html = page("update.js", "update.html")
        bridge._window = webview.create_window(f"Updating {APP}", html=html, js_api=bridge, width=560, height=360,
                                               resizable=False, background_color="#07090E")
        bridge._window.events.shown += lambda: dark_title_bar(bridge._window)
        bridge._window.events.closing += lambda: not bridge._busy
        webview.start(gui="edgechromium" if os.name == "nt" else None)
    except Exception:  # noqa: BLE001  (no window possible: use the plain installer instead)
        sys.exit(subprocess.run([str(CORE), *args], env=ENV).returncode)


def main() -> None:
    flags = [a.upper() for a in sys.argv[1:]]
    if "/VERYSILENT" in flags:  # scripted install: no window at all
        sys.exit(subprocess.run([str(CORE), *sys.argv[1:]], env=ENV).returncode)
    if "/SILENT" in flags:  # in-app update
        show_update(sys.argv[1:])
        return
    removing = not CORE.is_file()  # this copy is Uninstall.exe
    if removing and "--from" not in sys.argv and getattr(sys, "frozen", False):
        # run from a temporary copy, so the app folder (and this file) can be deleted
        copy = Path(tempfile.mkdtemp(prefix="flowlogoless_uninstall_")) / "Uninstall.exe"
        shutil.copy2(sys.executable, copy)
        subprocess.Popen([str(copy), "--from", str(Path(sys.executable).parent)], env=ENV)
        return
    import webview
    if removing:
        folder = sys.argv[sys.argv.index("--from") + 1] if "--from" in sys.argv else str(HERE)
        bridge, title, html = Remover(folder), f"Uninstall {APP}", uninstall_page()
    else:
        bridge, title, html = Bridge(), f"{APP} Setup", page()
    bridge._window = webview.create_window(title, html=html, js_api=bridge, width=560, height=540,
                                           resizable=False, background_color="#07090E")
    bridge._window.events.shown += lambda: dark_title_bar(bridge._window)
    bridge._window.events.closing += lambda: not bridge._busy  # no closing halfway through
    webview.start(gui="edgechromium" if os.name == "nt" else None)


if __name__ == "__main__":
    main()
