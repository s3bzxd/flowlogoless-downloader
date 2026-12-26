from __future__ import annotations

from .browsers import detect_default_browser
from .browsers import installed_browsers
from .config import APP_VERSION
from .config import Cancelled
from .config import DENO_PATH
from .config import FROZEN
from .config import HAS_FFMPEG
from .config import Image
from .config import Paused
from .config import RETRY_STRATEGIES
from .config import yt_dlp
from .estimate import estimate
from .helpers import _ANSI
from .helpers import best_height
from .helpers import clean_error
from .helpers import fetch_image_data_url
from .helpers import human_size
from .helpers import human_time
from .helpers import is_installed
from .helpers import pick_thumbnail_url
from .helpers import quality_label
from .helpers import safe_name
from .options import build_options
from .options import final_path
from .store import DEFAULT_SETTINGS
from .store import Store
from .store import default_folder
from .tracks import describe_tracks
from PIL import Image
from pathlib import Path
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from .converter import ConverterMixin
from .speedtest import SpeedTestMixin
from .updater import UpdaterMixin


# --------------------------------------------------------------------------
# The engine the window talks to. Every public method here can be called from the window
# through a small local web server. Results flow back as events (see _emit / flowEvent).
# --------------------------------------------------------------------------
class YdlLogger:
    """Feeds yt-dlp's own messages into the Logs page."""

    def __init__(self, api: "Api"):
        self._api = api
        self.errors: list[str] = []   # kept because playlist downloads carry on past a failed video

    def _line(self, msg: str, level: str):
        msg = _ANSI.sub("", str(msg)).rstrip()
        if not msg or msg.startswith("[debug]") or re.match(r"\[download\]\s+\d+(\.\d+)?%", msg):
            return  # progress lines are shown in the bar instead
        self._api.log(level, msg.replace("ERROR: ", "").replace("WARNING: ", ""))

    def debug(self, msg):
        self._line(msg, "INFO")

    def info(self, msg):
        self._line(msg, "INFO")

    def warning(self, msg):
        self._line(msg, "WARN")

    def error(self, msg):
        self.errors.append(clean_error(msg))
        self._line(msg, "ERROR")


class Job:
    def __init__(self, jid: str, spec: dict):
        self.id, self.spec = jid, spec
        self.state = "queued"
        self.cancel = threading.Event()
        self.pause = threading.Event()
        self.stage = 0
        self.pct = 0.0
        self.last_emit = 0.0
        self.path: str | None = None


PP_TEXT = {"Merger": "Merging video and audio…", "ExtractAudio": "Converting audio…", "VideoRemuxer": "Converting container…",
           "EmbedThumbnail": "Adding the cover picture…", "Metadata": "Writing tags…", "EmbedSubtitle": "Adding subtitles…"}


class Api(ConverterMixin, SpeedTestMixin, UpdaterMixin):
    def __init__(self):
        self._clients: list[queue.Queue] = []
        self._clients_lock = threading.Lock()
        self._token = secrets.token_urlsafe(24)
        self._updir = Path(tempfile.gettempdir()) / f"flowlogoless_uploads_{os.getpid()}"
        self._store = Store()
        self._jobs: dict[str, Job] = {}
        self._cond = threading.Condition()
        self._running = 0
        self._busy_urls: set[str] = set()   # one download per page at a time, so files never collide
        self._logs: list[dict] = []
        self._browsers: list[tuple[str, tuple]] = []
        self._default_browser = None
        self._conv_proc = None
        self._conv_cancel = threading.Event()
        self._conv_busy = False
        self._speed_busy = False
        self._speed_cancel = threading.Event()
        self._release = None
        self._fullscreen = False
        self._window = None  # the native app window, set in main()
        self._tray = None
        self._quitting = False
        self._minimized = False
        self._hidden = False
        self._stats: dict[str, dict] = {}   # latest progress of each job, for the tray icon
        self._conv_pct = None
        self._done = self._failed = 0
        self._closing = False
        self._info = (None, None)   # the last link looked up, for the size estimate
        self._scan_browsers()
        self._restore()
        self.log("INFO", "App started")
        self.log("INFO", "ffmpeg ready · MP3 and HD enabled" if HAS_FFMPEG else "ffmpeg not found · MP3 and HD disabled")

    # ---- unfinished downloads ---------------------------------------------
    def _restore(self) -> None:
        """Bring back what wasn't finished last time, paused, so nothing starts by itself."""
        for jid, entry in list(self._store.data["unfinished"].items()):
            try:
                job = Job(jid, {**entry["spec"], "resumed": True})
                job.state, job.pct = "paused", float(entry.get("pct") or 0)
            except (KeyError, TypeError, ValueError):
                self._store.data["unfinished"].pop(jid, None)
                continue
            self._jobs[jid] = job
            self._stats[jid] = {"state": "paused", "title": job.spec.get("title") or "Download", "pct": job.pct}

    def _remember(self, jid: str, state: str) -> None:
        """Keep the saved list in step with a job, so it survives quitting, a crash or a shutdown."""
        job = self._jobs.get(jid)
        if not job or self._closing:  # closing cancels the threads, but the downloads are still wanted
            return
        saved = self._store.data["unfinished"]
        with self._store.lock:
            if state in ("done", "cancelled", "error"):
                changed = saved.pop(jid, None) is not None
            else:
                changed = jid not in saved or state == "paused"
                saved[jid] = {"spec": job.spec, "pct": job.pct}
        if changed:
            self._store.save()

    # ---- plumbing --------------------------------------------------------
    def _emit(self, name: str, payload=None) -> None:
        """Send an event to every open window (it arrives in the page as flowEvent(name, payload))."""
        if name == "conv":
            self._conv_pct = payload.get("pct", 0) if payload.get("state") == "running" else None
            if payload.get("state") == "done":
                self._tell(payload.get("text") or "Conversion finished")
        msg = json.dumps({"n": name, "p": payload})
        with self._clients_lock:
            for q in self._clients:
                q.put(msg)

    def _bg(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()

    def _settings(self) -> dict:
        return self._store.data["settings"]

    def log(self, level: str, msg: str) -> None:
        line = {"t": time.strftime("%H:%M:%S"), "l": level, "m": msg}
        self._logs.append(line)
        del self._logs[:-1500]
        self._emit("log", line)

    def _scan_browsers(self) -> None:
        choices = installed_browsers()
        dflt = detect_default_browser()
        if dflt and dflt[0] not in [c[0] for c in choices]:
            choices.insert(0, dflt)
        self._browsers = choices
        names = [c[0] for c in choices]
        self._default_browser = dflt[0] if dflt and dflt[0] in names else (names[0] if names else "")

    def _cookies(self):
        s = self._settings()
        if not s.get("login"):
            return None
        for label, tup in self._browsers:
            if label == s.get("browser"):
                return tup
        for label, tup in self._browsers:
            if label == self._default_browser:
                return tup
        return self._browsers[0][1] if self._browsers else None

    # ---- start-up and saved data ----------------------------------------
    def init(self) -> dict:
        s = self._settings()
        if not s.get("browser") or s["browser"] not in [c[0] for c in self._browsers]:
            s["browser"] = self._default_browser
        return {
            "app_version": APP_VERSION, "ytdlp": getattr(yt_dlp.version, "__version__", "?"),
            "ffmpeg": HAS_FFMPEG, "frozen": FROZEN, "installed": is_installed(), "settings": s,
            "browsers": [c[0] for c in self._browsers],
            "lists": self._store.data["lists"], "logs": self._logs[-1500:],
            "unfinished": [{"id": j.id, "spec": j.spec, "pct": j.pct} for j in self._jobs.values() if j.state == "paused"],
        }

    def scan_browsers(self) -> dict:
        self._scan_browsers()
        return {"browsers": [c[0] for c in self._browsers], "default": self._default_browser}

    def set_settings(self, patch: dict) -> bool:
        s = self._settings()
        for k, v in (patch or {}).items():
            if k == "fmt" and isinstance(v, dict):
                s["fmt"] = {**s["fmt"], **v}
            elif k in DEFAULT_SETTINGS:
                s[k] = v
        try:
            s["parallel"] = max(1, min(6, int(s.get("parallel") or 3)))
        except (TypeError, ValueError):
            s["parallel"] = 3
        with self._cond:
            self._cond.notify_all()
        self._store.save()
        return True

    def set_lists(self, lists: dict) -> bool:
        for k in ("history", "saved", "plhist"):
            if k in (lists or {}):
                self._store.data["lists"][k] = lists[k]
        self._store.save()
        return True

    def clear_logs(self) -> bool:
        self._logs.clear()
        return True

    # ---- folders, files, window -------------------------------------------
    def pick_folder(self, start: str = ""):
        import webview
        try:
            r = self._window.create_file_dialog(webview.FileDialog.FOLDER,
                                                directory=start or self._settings().get("folder") or str(Path.home()))
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Couldn't open the folder picker: {e}")
            self._emit("toast", {"text": "Couldn't open the folder picker. Type the folder path instead.", "kind": "warn"})
            return None
        return r[0] if r else None

    def pick_file(self):
        import webview
        try:
            r = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=(
                "Media files (*.mp4;*.mkv;*.webm;*.mov;*.avi;*.m4v;*.mp3;*.m4a;*.opus;*.ogg;*.flac;*.wav;*.aac;*.png;*.jpg;*.jpeg;*.webp)",
                "All files (*.*)"))
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Couldn't open the file picker: {e}")
            self._emit("toast", {"text": "Couldn't open the file picker.", "kind": "warn"})
            return None
        return self.probe(r[0]) if r else None

    def fullscreen(self) -> bool:
        if not self._window:
            return False
        self._window.toggle_fullscreen()
        self._fullscreen = not self._fullscreen
        return True

    def leave_fullscreen(self) -> bool:
        return self._fullscreen and self.fullscreen()

    def open_folder(self, folder: str = "") -> bool:
        folder = folder or self._settings().get("folder") or ""
        if not os.path.isdir(folder):
            self._emit("toast", {"text": "That folder doesn't exist yet. It is created when you download.", "kind": "warn"})
            return False
        self._open(folder)
        return True

    def show_file(self, path: str) -> bool:
        """Open the folder that holds a finished file (selecting it on Windows/macOS)."""
        if not path:
            return False
        p = Path(path)
        try:
            if p.is_file():
                if os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", str(p)])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", str(p)])
                else:
                    self._open(str(p.parent))
            elif p.is_dir():
                self._open(str(p))
            elif p.parent.is_dir():
                self._open(str(p.parent))
            else:
                self._emit("toast", {"text": "That file isn't there any more.", "kind": "warn"})
                return False
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Couldn't open the folder: {e}")
            return False
        return True

    @staticmethod
    def _open(path: str) -> None:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    def beep(self) -> None:
        if os.name == "nt":
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_OK)
            except Exception:  # noqa: BLE001
                pass

    # ---- link lookup -------------------------------------------------------
    def check_link(self, url: str, want_playlist: bool, rid: int) -> None:
        self._bg(self._check, url, bool(want_playlist), rid)

    def _extract_flat(self, url: str, want_playlist: bool) -> dict:
        opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
                "noplaylist": not want_playlist}
        if DENO_PATH:
            opts["js_runtimes"] = {"deno": {"path": DENO_PATH}}
        ck = self._cookies()
        if ck:
            opts["cookiesfrombrowser"] = ck
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("Nothing was found at that link")
        return info

    @staticmethod
    def _entries(info: dict) -> list[dict]:
        out = []
        for i, e in enumerate(info.get("entries") or [], start=1):
            if not e:
                continue
            if e.get("_type") in ("url", "url_transparent"):
                eu = e.get("url")
            else:  # a video that lives on the playlist page itself (e.g. Steam) has no link of its own
                eu = e.get("webpage_url")
                if eu in (info.get("webpage_url"), info.get("original_url")):
                    eu = None  # it gets picked by its number instead
            if eu and not str(eu).startswith("http"):
                eu = None
            out.append({"i": i, "title": e.get("title") or f"Video {i}",
                        "dur": human_time(e["duration"]) if e.get("duration") else "", "url": eu})
        return out

    def _check(self, url: str, want_playlist: bool, rid: int) -> None:
        self.log("INFO", f"Fetching info for {re.sub(r'^https?://', '', url)[:90]}")
        try:
            info = self._extract_flat(url, want_playlist)
            if info.get("_type") == "playlist":
                entries = self._entries(info)
                n = len(entries)
                data = {"rid": rid, "state": "ready", "playlist": True, "dur": "", "n": n, "entries": entries[:500],
                        "title": info.get("title") or "Untitled playlist", "uploader": info.get("uploader") or "",
                        "sub": f"Playlist · {n} video{'s' if n != 1 else ''}", "vids": [], "auds": []}
                self.log("INFO", f"Found {n} video{'s' if n != 1 else ''}")
            else:
                self._info = (rid, info)
                vids, auds = describe_tracks(info)
                for r in vids + auds:
                    r.pop("sort", None)
                q = quality_label(best_height(info))
                up = info.get("uploader") or info.get("channel") or ""
                data = {"rid": rid, "state": "ready", "playlist": False, "n": 1, "entries": [],
                        "dur": human_time(info["duration"]) if info.get("duration") else "",
                        "duration_s": info.get("duration") or 0,
                        "title": info.get("title") or "Untitled",
                        "uploader": up, "best": q or "",
                        "sub": " · ".join(b for b in (up, f"up to {q} available" if q else None) if b) or "Ready to download",
                        "vids": vids, "auds": auds}
            thumb_url = pick_thumbnail_url(info)
            data["thumb_url"] = thumb_url or ""
            self._emit("link", data)
            if thumb_url:
                got = fetch_image_data_url(thumb_url)
                if got:
                    self._emit("thumb", {"rid": rid, "data": got[0]})
        except Exception as e:  # noqa: BLE001
            msg = clean_error(e)
            self.log("ERROR", f"Couldn't read that link: {msg}")
            self._emit("link", {"rid": rid, "state": "error", "title": "Couldn't read that link", "sub": msg})

    def estimate_size(self, rid: int, spec: dict) -> str:
        """Size of the current link with these choices."""
        got, info = self._info
        if got != rid:
            return ""
        try:
            return estimate(info, dict(spec or {}), self._settings())
        except Exception:  # noqa: BLE001  (no matching format: just show nothing)
            return ""

    def load_playlist(self, url: str, rid: int) -> None:
        self._bg(self._load_playlist, url, rid)

    def _load_playlist(self, url: str, rid: int) -> None:
        self.log("INFO", f"Loading playlist {re.sub(r'^https?://', '', url)[:90]}")
        try:
            info = self._extract_flat(url, True)
            entries = self._entries(info)
            if info.get("_type") != "playlist":
                entries = [{"i": 1, "title": info.get("title") or "Video", "dur": human_time(info["duration"]) if info.get("duration") else "",
                            "url": info.get("webpage_url") or url}]
            self.log("INFO", f"Found {len(entries)} video{'s' if len(entries) != 1 else ''}")
            self._emit("playlist", {"rid": rid, "state": "ready", "title": info.get("title") or "Playlist", "entries": entries})
        except Exception as e:  # noqa: BLE001
            msg = clean_error(e)
            self.log("ERROR", f"Couldn't load that playlist: {msg}")
            self._emit("playlist", {"rid": rid, "state": "error", "error": msg})

    # ---- downloads -----------------------------------------------------------
    def start(self, jid: str, spec: dict) -> bool:
        """Start (or queue behind the parallel limit) one download. Progress arrives as 'job' events."""
        spec = dict(spec or {})
        s = self._settings()
        spec["embed"] = bool(s.get("embed"))
        spec["subs"] = bool(s.get("subs"))
        folder = (spec.get("folder") or "").strip() or s.get("folder") or default_folder()
        try:
            os.makedirs(folder, exist_ok=True)
        except (OSError, ValueError) as e:
            self._job_event(jid, "error", text=f"Can't use that folder: {e}")
            self.log("ERROR", f"Can't use that folder: {e}")
            return False
        spec["folder"] = folder
        if spec.get("kind") == "thumb":
            self._bg(self._thumb_job, jid, spec)
            return True
        job = Job(jid, spec)
        self._jobs[jid] = job
        self._remember(jid, "waiting")
        self.log("INFO", f"Download started: {spec.get('title') or spec.get('url')}")
        self.log("INFO", f"Link: {spec.get('url')} · playlist item: {spec.get('playlist_items') or 'not set'}")
        self._bg(self._job_thread, job)
        return True

    def _par(self) -> int:
        return int(self._settings().get("parallel") or 3)

    def _job_event(self, jid: str, state: str, **kw) -> None:
        self._track(jid, state, kw)
        self._remember(jid, state)
        self._emit("job", {"id": jid, "state": state, **kw})

    def _track(self, jid: str, state: str, kw: dict) -> None:
        job = self._jobs.get(jid)
        if not job:
            return  # thumbnails are over in a moment
        title = job.spec.get("title") or job.spec.get("url") or "Download"
        if state in ("running", "waiting", "paused"):
            old = self._stats.get(jid, {})
            self._stats[jid] = {"state": state, "title": title, "pct": kw.get("pct", old.get("pct", 0)),
                                "speed": kw.get("speed"), "eta": kw.get("eta")}
            return
        self._stats.pop(jid, None)
        if state == "done":
            self._done += 1
            self._tell(f"Finished: {title}")
        elif state == "error":
            self._failed += 1
            self._tell(f"Failed: {title}")

    def _progress(self) -> tuple:
        return dict(self._stats), self._conv_pct, self._done, self._failed

    def _tell(self, text: str) -> None:
        """A Windows notification, only while the window is out of sight."""
        if self._tray and self._hidden and self._settings().get("notify"):
            self._tray.notify(text)

    # ---- tray ---------------------------------------------------------------
    def show_window(self) -> bool:
        if not self._window:
            return False
        self._hidden = False
        self._window.show()
        if self._minimized:
            self._window.restore()
        return True

    def pause_all(self) -> None:
        for jid in list(self._jobs):
            self.pause(jid)

    def resume_all(self) -> None:
        for jid in list(self._jobs):
            self.resume(jid)

    def quit(self) -> None:
        self._quitting = True
        self._window.destroy()

    def _close_requested(self):
        """The window's X button. Returning False keeps the app running."""
        if self._quitting or not self._tray or not self._settings().get("tray"):
            return None
        self._hidden = True
        threading.Timer(0.05, self._window.hide).start()  # hiding from inside this event would freeze
        self._tell("Still running here. Right-click the icon to quit.")
        return False

    def _job_thread(self, job: Job) -> None:
        job.state = "waiting"
        with self._cond:
            if self._running >= self._par():
                self._job_event(job.id, "waiting", text="Waiting for a free download slot…")
            url = job.spec.get("url")
            while (self._running >= self._par() or url in self._busy_urls) and not job.cancel.is_set() and not job.pause.is_set():
                self._cond.wait(0.5)
            if job.cancel.is_set() or job.pause.is_set():
                pass
            else:
                self._running += 1
                self._busy_urls.add(url)
        if job.cancel.is_set():
            job.state = "cancelled"
            self._job_event(job.id, "cancelled", text="Cancelled")
            return
        if job.pause.is_set():
            job.state = "paused"
            self._job_event(job.id, "paused", pct=job.pct, text=f"Paused at {int(job.pct)}%")
            return
        try:
            self._execute(job)
        finally:
            with self._cond:
                self._running -= 1
                self._busy_urls.discard(url)
                self._cond.notify_all()

    def _execute(self, job: Job) -> None:
        spec = job.spec
        job.state = "running"
        job.stage = 0
        self._job_event(job.id, "running", pct=job.pct, text="Starting…")
        last_err = ""
        total = len(RETRY_STRATEGIES)
        for n, (label, extra) in enumerate(RETRY_STRATEGIES, start=1):
            if n > 1:
                job.stage = 0
                self._job_event(job.id, "running", pct=0, text=f"Retrying ({n}/{total}) · trying the {label}")
                self.log("WARN", f"Blocked by the site. Retrying with the {label}…")
            logger = YdlLogger(self)
            try:
                opts = build_options(spec, settings=self._settings(), cookies=self._cookies(),
                                     hook=lambda d: self._hook(job, d), pp_hook=lambda d: self._pp(job, d),
                                     logger=logger, warn=lambda m: self.log("WARN", m))
                opts.update(extra)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    if n > 1:
                        try:
                            ydl.cache.remove()  # drop stale tokens/signatures
                        except Exception:  # noqa: BLE001
                            pass
                    info = ydl.extract_info(spec["url"], download=True)
                job.path = final_path(info) or job.path
                if logger.errors:  # some videos failed and yt-dlp skipped over them
                    count = len(logger.errors)
                    last_err = next((m for m in logger.errors if "403" in m or "Forbidden" in m), logger.errors[-1])
                    if "403" in last_err or "Forbidden" in last_err:
                        continue  # try the next method; finished files are skipped
                    self._fail(job, f"{count} video{'s' if count != 1 else ''} failed: {last_err}")
                    return
                if spec.get("quality") == "1080p+" and not spec.get("audio_only") and not spec.get("video_ids") \
                        and info and info.get("_type") != "playlist":
                    got = info.get("requested_formats") or [info]
                    if not any("Premium" in str(f.get("format_note")) for f in got):
                        note = ("No Premium bitrate was available, so the normal version was saved. It needs a YouTube "
                                "Premium login (Settings) and a video that offers 1080p Premium.")
                        self.log("WARN", note)
                        self._emit("toast", {"text": note, "kind": "warn"})
                job.state = "done"
                self.log("INFO", f"Download finished: {spec.get('title') or spec.get('url')}")
                self._job_event(job.id, "done", pct=100, path=job.path or spec["folder"], text="Done")
                self._finished(spec)
                return
            except Paused:
                job.state = "paused"
                self._job_event(job.id, "paused", pct=job.pct, text=f"Paused at {int(job.pct)}%")
                return
            except Cancelled:
                job.state = "cancelled"
                self._job_event(job.id, "cancelled", text="Cancelled")
                return
            except yt_dlp.utils.DownloadError as e:
                if job.cancel.is_set():
                    job.state = "cancelled"
                    self._job_event(job.id, "cancelled", text="Cancelled")
                    return
                if job.pause.is_set():
                    job.state = "paused"
                    self._job_event(job.id, "paused", pct=job.pct, text=f"Paused at {int(job.pct)}%")
                    return
                last_err = clean_error(e)
                if "403" in last_err or "Forbidden" in last_err:
                    continue  # try the next method
                self._fail(job, f"Download failed: {last_err}")
                return
            except Exception as e:  # noqa: BLE001
                if job.cancel.is_set():
                    job.state = "cancelled"
                    self._job_event(job.id, "cancelled", text="Cancelled")
                    return
                self._fail(job, f"Something went wrong: {clean_error(e)}")
                return
        self._fail(job, f"Download failed: {last_err}. Every method was blocked. Update the app (newer yt-dlp), "
                        "or turn on 'Use my browser login' in Settings and try again.")

    def _fail(self, job: Job, msg: str) -> None:
        job.state = "error"
        self.log("ERROR", msg)
        self._job_event(job.id, "error", text=msg)
        self._finished(job.spec, ok=False, msg=msg)

    def _finished(self, spec: dict, ok: bool = True, msg: str = "") -> None:
        if ok and self._settings().get("notify"):
            self.beep()

    def _hook(self, job: Job, d: dict) -> None:
        if job.cancel.is_set():
            raise Cancelled()
        if job.pause.is_set():
            raise Paused()
        status = d.get("status")
        info = d.get("info_dict") or {}
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            frac = (done / total) if total else 0.0
            nreq = len(info.get("requested_formats") or []) or 1
            overall = (job.stage + min(frac, 1.0)) / nreq
            idx, count = info.get("playlist_index"), info.get("n_entries")
            prefix = ""
            if idx and count and count > 1:
                overall = ((idx - 1) + overall) / count
                prefix = f"[{idx}/{count}] "
            job.pct = max(job.pct if job.stage else 0.0, min(99.0, overall * 100))
            now = time.monotonic()
            if now - job.last_emit < 0.2:
                return
            job.last_emit = now
            self._job_event(job.id, "running", pct=round(job.pct, 1), speed=d.get("speed"), eta=d.get("eta"),
                            size=human_size(total) if total else "", text=prefix)
        elif status == "finished":
            job.stage += 1
            job.path = d.get("filename") or job.path

    def _pp(self, job: Job, d: dict) -> None:
        if d.get("status") == "started":
            self._job_event(job.id, "running", pct=99, text=PP_TEXT.get(d.get("postprocessor"), "Processing…"), busy=True)

    def pause(self, jid: str) -> bool:
        job = self._jobs.get(jid)
        if job and job.state in ("running", "waiting"):
            job.pause.set()
            return True
        return False

    def resume(self, jid: str) -> bool:
        job = self._jobs.get(jid)
        if job and job.state == "paused":
            job.pause.clear()
            job.state = "waiting"
            self._job_event(jid, "running", pct=job.pct, text="Resuming…")
            self._bg(self._job_thread, job)
            return True
        return False

    def cancel(self, jid: str) -> bool:
        job = self._jobs.get(jid)
        if not job:
            return False
        job.cancel.set()
        if job.state == "paused":
            job.state = "cancelled"
            self._job_event(jid, "cancelled", text="Cancelled")
        with self._cond:
            self._cond.notify_all()
        return True

    def _thumb_job(self, jid: str, spec: dict) -> None:
        self._job_event(jid, "running", pct=10, text="Downloading the thumbnail…")
        try:
            got = fetch_image_data_url(spec.get("thumb_url") or "")
            if not got:
                raise ValueError("No thumbnail was found for this link")
            _data, raw, ext = got
            base = safe_name(spec.get("title") or "thumbnail")
            out = Path(spec["folder"]) / f"{base} (thumbnail).{ext}"
            if Image is not None and ext not in ("jpg", "png"):
                import io
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                out = out.with_suffix(".jpg")
                n = 2
                while out.exists():
                    out = out.with_name(f"{base} (thumbnail {n}).jpg")
                    n += 1
                img.save(out, "JPEG", quality=95)
            else:
                n = 2
                while out.exists():
                    out = out.with_name(f"{base} (thumbnail {n}).{ext}")
                    n += 1
                out.write_bytes(raw)
            self.log("INFO", f"Thumbnail saved: {out.name}")
            self._job_event(jid, "done", pct=100, path=str(out), text="Done")
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Thumbnail failed: {clean_error(e)}")
            self._job_event(jid, "error", text=f"Thumbnail failed: {clean_error(e)}")


    def uninstall_app(self) -> dict:
        """Open the uninstall window that Setup.exe put next to the app."""
        tool = Path(sys.executable).parent / "Uninstall.exe"
        if not is_installed() or not tool.is_file():
            return {"ok": False, "text": "Uninstall is only available in the installed app. A portable .exe can simply be deleted."}
        try:
            subprocess.Popen([str(tool)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        except OSError as e:
            return {"ok": False, "text": f"Couldn't open the uninstaller: {e}"}
        return {"ok": True}


    # ---- window events -----------------------------------------------------
    def _on_closing(self) -> bool:
        with self._store.lock:  # note how far each one got
            for jid, entry in self._store.data["unfinished"].items():
                if jid in self._jobs:
                    entry["pct"] = self._jobs[jid].pct
        self._closing = True
        for job in list(self._jobs.values()):
            job.cancel.set()
        self.conv_cancel()
        deadline = time.monotonic() + 5  # let the converter remove its unfinished file
        while self._conv_busy and time.monotonic() < deadline:
            time.sleep(0.05)
        shutil.rmtree(self._updir, ignore_errors=True)
        self._store.save()
        return True
