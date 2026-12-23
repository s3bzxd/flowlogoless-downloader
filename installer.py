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
    return [str(CORE), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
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


PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
*{box-sizing:border-box} html,body{height:100%;margin:0;overflow:hidden}
body{background:#07090E;color:#F2F4F8;font:14px/1.4 "Segoe UI",system-ui,sans-serif;padding:26px 30px;display:flex;flex-direction:column;gap:18px;user-select:none;
 background-image:radial-gradient(420px 300px at 10% 0,rgba(255,255,255,.11),transparent 70%)}
header{display:flex;align-items:center;gap:16px} header img{width:56px;height:56px} h1{margin:0;font-size:21px} p{margin:2px 0 0;color:#A3A9B5;font-size:12.5px}
.label{font-size:11px;font-weight:600;letter-spacing:.08em;color:#A3A9B5;margin-bottom:8px}
.row{display:flex;gap:8px} input[type=text]{flex:1;min-width:0;background:rgba(0,0,0,.32);border:1px solid rgba(255,255,255,.1);border-radius:12px;color:inherit;font:inherit;font-size:13px;padding:10px 14px;user-select:text}
button{font:inherit;font-weight:600;color:inherit;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.12);border-radius:12px;padding:0 16px;cursor:pointer}
label{display:flex;align-items:center;gap:10px;padding:5px 0;cursor:pointer} input[type=checkbox]{width:16px;height:16px;accent-color:#fff;margin:0}
#go{margin-top:auto;height:52px;background:#fff;color:#0B0D12;border:0;font-size:15px;border-radius:14px}
button:disabled,input:disabled{opacity:.45;cursor:default}
#bar{height:6px;border-radius:9px;background:rgba(255,255,255,.1);overflow:hidden;visibility:hidden} #bar i{display:block;height:100%;width:35%;background:#fff;border-radius:9px;animation:run 1.2s ease-in-out infinite}
@keyframes run{from{transform:translateX(-100%)}to{transform:translateX(290%)}}
#bar.done i{width:100%;animation:none;background:#34D17A} #msg{min-height:18px;font-size:12.5px;color:#A3A9B5;text-align:center} #msg.err{color:#F87171}

/* motion */
body{position:relative} body>*{position:relative;z-index:1}
.glow{position:absolute;z-index:0;width:380px;height:380px;border-radius:50%;pointer-events:none;background:radial-gradient(circle,rgba(150,165,220,.16),transparent 65%);animation:drift 11s ease-in-out infinite alternate}
.g1{left:-160px;top:-170px} .g2{right:-190px;bottom:-190px;animation-delay:-5s;animation-direction:alternate-reverse}
@keyframes drift{to{transform:translate(90px,60px) scale(1.2)}}
.in{animation:rise .7s cubic-bezier(.16,1,.3,1) both;animation-delay:calc(var(--i)*90ms)}
@keyframes rise{from{opacity:0;transform:translateY(18px)}}
header img{animation:pop .9s cubic-bezier(.2,1.4,.4,1) both,float 4s 1s ease-in-out infinite}
@keyframes pop{from{opacity:0;transform:scale(.4) rotate(-20deg)}}
@keyframes float{50%{transform:translateY(-5px);filter:drop-shadow(0 8px 14px rgba(255,255,255,.28))}}
button,input[type=text]{transition:transform .18s,background .18s,border-color .18s,box-shadow .18s,opacity .25s}
button:hover:not(:disabled){transform:translateY(-1px);background:rgba(255,255,255,.14)} button:active:not(:disabled){transform:scale(.97)}
input[type=text]:focus{outline:0;border-color:#fff;box-shadow:0 0 0 3px rgba(255,255,255,.18)}
input[type=checkbox]:checked{animation:tick .3s ease} @keyframes tick{50%{transform:scale(1.35)}}
#go{position:relative;overflow:hidden} #go:hover:not(:disabled){background:#fff;box-shadow:0 8px 26px rgba(255,255,255,.18)}
#go::after{content:"";position:absolute;inset:0;background:linear-gradient(105deg,transparent 35%,rgba(120,140,200,.35) 50%,transparent 65%);transform:translateX(-100%);animation:shine 3.2s 1.2s ease-in-out infinite}
@keyframes shine{40%,100%{transform:translateX(100%)}}
#bar{transition:opacity .3s} #bar i{background:linear-gradient(90deg,transparent,#fff,transparent)} #bar.done i{background:#34D17A;animation:fill .5s ease both}
@keyframes fill{from{width:0}}
#ok{display:none;flex:1;flex-direction:column;align-items:center;justify-content:center;gap:14px;font-size:18px;font-weight:600}
#ok svg{width:96px;height:96px;fill:none;stroke:#34D17A;stroke-width:5;stroke-linecap:round;stroke-linejoin:round}
#ok circle,#ok path{stroke-dasharray:1;stroke-dashoffset:1;animation:draw .7s ease forwards} #ok path{animation-delay:.55s;animation-duration:.4s}
@keyframes draw{to{stroke-dashoffset:0}}
body.done #ok{display:flex;animation:rise .5s both} body.done .opt{display:none} body.done .pick{order:1} body.done #go,body.done #bar,body.done #msg{order:2} body.done .pick{justify-content:center;margin-top:0!important}
@media (prefers-reduced-motion:reduce){*,*::after{animation-duration:.01ms!important;animation-delay:0s!important;animation-iteration-count:1!important;transition:none!important}}
</style></head><body>
<div class="glow g1"></div><div class="glow g2"></div>
<header class="in" style="--i:0"><img src="__LOGO__" alt=""><div><h1>Flowlogoless Downloader</h1><p>Alpha · Setup</p></div></header>
<div class="in opt" style="--i:1"><div class="label">INSTALL FOLDER</div><div class="row"><input type="text" id="dir" spellcheck="false"><button id="browse">Browse…</button></div></div>
<div class="in opt" style="--i:2"><label><input type="checkbox" id="desk" checked>Create a desktop shortcut</label>
<label><input type="checkbox" id="boot">Start with Windows</label>
</div>
<label class="in pick" style="--i:2;margin-top:-18px"><input type="checkbox" id="open" checked>Open the app when done</label>
<div id="ok" aria-hidden="true"><svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="44" pathLength="1"/><path d="M30 52l14 14 27-30" pathLength="1"/></svg><span>Ready to go</span></div>
<button id="go" class="in" style="--i:3">Install</button>
<div id="bar"><i></i></div><div id="msg" role="status"></div>
<script>
const $ = id => document.getElementById(id);
let done = false;
const lock = on => ["dir","browse","desk","boot","go"].forEach(id => $(id).disabled = on);
addEventListener("pywebviewready", async () => { $("dir").value = await pywebview.api.start_dir(); });
$("browse").onclick = async () => { const d = await pywebview.api.browse(); if (d) $("dir").value = d; };
$("go").onclick = async () => {
  if (done) return pywebview.api.finish($("open").checked);
  lock(true); $("bar").style.visibility = "visible"; $("msg").className = ""; $("msg").textContent = "Installing…";
  const r = await pywebview.api.install($("dir").value, $("desk").checked, $("boot").checked);
  if (r.ok) { done = true; setTimeout(() => document.body.classList.add("done"), 300); $("bar").className = "done"; $("msg").textContent = "Installed."; $("go").textContent = "Finish"; $("go").disabled = false; }
  else { lock(false); $("bar").style.visibility = "hidden"; $("msg").className = "err"; $("msg").textContent = r.text; }
};
</script></body></html>"""


def uninstall_page() -> str:
    """The setup page with the uninstall controls swapped in."""
    html = page()
    html = html.replace("Alpha · Setup", "Alpha · Uninstall")
    a, b = html.index('<div class="in opt" style="--i:1">'), html.index('<div id="ok"')
    html = html[:a] + '''<div class="in opt" style="--i:1"><div class="label">REMOVE FROM THIS PC</div>
<p style="font-size:13.5px">This removes the app and its shortcuts. Files you downloaded stay where they are.</p></div>
<div class="in opt" style="--i:2"><label><input type="checkbox" id="wipe">Also delete my settings and history</label></div>
''' + html[b:]
    html = html.replace("Ready to go", "Uninstalled").replace(">Install</button>", ">Uninstall</button>")
    a, b = html.index("<script>"), html.index("</script>")
    return html[:a] + '''<script>
const $ = id => document.getElementById(id);
let done = false;
$("go").onclick = async () => {
  if (done) return pywebview.api.finish();
  $("go").disabled = $("wipe").disabled = true; $("bar").style.visibility = "visible"; $("msg").className = ""; $("msg").textContent = "Removing…";
  const r = await pywebview.api.uninstall($("wipe").checked);
  $("go").disabled = false;
  if (r.ok) { done = true; document.body.classList.add("done"); $("bar").className = "done"; $("msg").textContent = "Thanks for trying it."; $("go").textContent = "Close"; }
  else { $("wipe").disabled = false; $("bar").style.visibility = "hidden"; $("msg").className = "err"; $("msg").textContent = r.text; }
};
''' + html[b:]


def page() -> str:
    icon = HERE / "icon.ico"
    data = base64.b64encode(icon.read_bytes()).decode("ascii") if icon.is_file() else ""
    return PAGE.replace("__LOGO__", f"data:image/x-icon;base64,{data}")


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


def main() -> None:
    if any(a.upper() in ("/SILENT", "/VERYSILENT") for a in sys.argv[1:]):  # in-app update
        sys.exit(subprocess.run([str(CORE), *sys.argv[1:]], env=ENV).returncode)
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
