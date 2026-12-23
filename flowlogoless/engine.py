from __future__ import annotations

from .browsers import detect_default_browser
from .browsers import installed_browsers
from .config import APP_VERSION
from .config import Cancelled
from .config import DENO_PATH
from .config import FFMPEG_PATH
from .config import FROZEN
from .config import HAS_FFMPEG
from .config import Image
from .config import NOWIN
from .config import Paused
from .config import RETRY_STRATEGIES
from .config import SPEED_URL
from .config import UPDATE_REPO
from .config import yt_dlp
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
from .helpers import version_tuple
from .options import build_options
from .options import final_path
from .store import DEFAULT_SETTINGS
from .store import Store
from .store import default_folder
from .tracks import describe_tracks
from PIL import Image
from pathlib import Path
import base64
import hashlib
import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request


# --------------------------------------------------------------------------
# The engine the window talks to. Every public method here can be called from the window
# through a small local web server. Results flow back as events (see _emit / flowEvent).
# --------------------------------------------------------------------------
class YdlLogger:
    """Feeds yt-dlp's own messages into the Logs page."""

    def __init__(self, api: "Api"):
        self._api = api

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


class Api:
    def __init__(self):
        self._clients: list[queue.Queue] = []
        self._clients_lock = threading.Lock()
        self._token = secrets.token_urlsafe(24)
        self._updir = Path(tempfile.gettempdir()) / "flowlogoless_uploads"
        self._store = Store()
        self._jobs: dict[str, Job] = {}
        self._cond = threading.Condition()
        self._running = 0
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
        self._scan_browsers()
        self.log("INFO", "App started")
        self.log("INFO", "ffmpeg ready · MP3 and HD enabled" if HAS_FFMPEG else "ffmpeg not found · MP3 and HD disabled")

    # ---- plumbing --------------------------------------------------------
    def _emit(self, name: str, payload=None) -> None:
        """Send an event to every open window (it arrives in the page as flowEvent(name, payload))."""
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
            eu = e.get("url") or e.get("webpage_url")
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
        self.log("INFO", f"Download started: {spec.get('title') or spec.get('url')}")
        self._bg(self._job_thread, job)
        return True

    def _par(self) -> int:
        return int(self._settings().get("parallel") or 3)

    def _job_event(self, jid: str, state: str, **kw) -> None:
        self._emit("job", {"id": jid, "state": state, **kw})

    def _job_thread(self, job: Job) -> None:
        job.state = "waiting"
        with self._cond:
            if self._running >= self._par():
                self._job_event(job.id, "waiting", text="Waiting for a free download slot…")
            while self._running >= self._par() and not job.cancel.is_set() and not job.pause.is_set():
                self._cond.wait(0.5)
            if job.cancel.is_set() or job.pause.is_set():
                pass
            else:
                self._running += 1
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
            try:
                opts = build_options(spec, settings=self._settings(), cookies=self._cookies(),
                                     hook=lambda d: self._hook(job, d), pp_hook=lambda d: self._pp(job, d),
                                     logger=YdlLogger(self), warn=lambda m: self.log("WARN", m))
                opts.update(extra)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    if n > 1:
                        try:
                            ydl.cache.remove()  # drop stale tokens/signatures
                        except Exception:  # noqa: BLE001
                            pass
                    info = ydl.extract_info(spec["url"], download=True)
                job.path = final_path(info) or job.path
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

    # ---- converter -----------------------------------------------------------
    def probe(self, path: str) -> dict | None:
        """Name, size and one picture from a file the person chose (for the Converter preview)."""
        try:
            p = Path(path)
            res = {"path": str(p), "name": p.name, "size": p.stat().st_size, "frame": None}
        except OSError:
            return None
        if FFMPEG_PATH:
            for seek in (["-ss", "1"], []):
                try:
                    r = subprocess.run([FFMPEG_PATH, "-v", "error", *seek, "-i", str(p), "-frames:v", "1", "-an",
                                        "-vf", "scale=640:360:force_original_aspect_ratio=increase,crop=640:360",
                                        "-f", "mjpeg", "-q:v", "3", "pipe:1"],
                                       capture_output=True, timeout=30, creationflags=NOWIN)
                    if r.returncode == 0 and r.stdout:
                        res["frame"] = "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode("ascii")
                        break
                except Exception:  # noqa: BLE001
                    break
        return res

    def convert(self, spec: dict) -> None:
        if self._conv_busy:
            return
        self._conv_busy = True
        self._bg(self._convert, dict(spec or {}))

    def conv_cancel(self) -> bool:
        self._conv_cancel.set()
        p = self._conv_proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
        return True

    def _convert(self, spec: dict) -> None:
        try:
            self._convert_inner(spec)
        finally:
            self._conv_busy = False

    def _convert_inner(self, spec: dict) -> None:
        src = Path(spec.get("path") or "")
        if not FFMPEG_PATH:
            self._emit("conv", {"state": "error", "text": "The converter needs ffmpeg. Put ffmpeg.exe next to the app, or install ffmpeg."})
            return
        if not src.is_file():
            self._emit("conv", {"state": "error", "text": "Choose a file first."})
            return
        fmt, q = spec.get("fmt") or "MP4", spec.get("quality") or "Best"
        t = max(1, min(100, int(spec.get("custom") or 70))) / 100
        table = {"Best": (18, 320), "High": (23, 192), "Medium": (28, 128), "Small": (33, 64)}
        if q == "Custom":
            crf, kb = round(36 - 18 * t), int(round((32 + 288 * t) / 8) * 8)
        else:
            crf, kb = table.get(q, table["Best"])
        ext = fmt.lower()
        if fmt == "MP4":
            args = ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{min(kb, 256)}k", "-movflags", "+faststart"]
        elif fmt == "MKV":
            args = ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{min(kb, 256)}k"]
        elif fmt == "WebM":
            args = ["-c:v", "libvpx-vp9", "-crf", str(min(63, crf + 6)), "-b:v", "0", "-row-mt", "1", "-c:a", "libopus", "-b:a", f"{min(kb, 256)}k"]
        else:  # MP3
            ext = "mp3"
            args = ["-vn", "-c:a", "libmp3lame", "-b:a", f"{kb}k"]
        outdir = Path(self._settings().get("folder") or default_folder()) if self._updir in src.parents else src.parent
        outdir.mkdir(parents=True, exist_ok=True)
        out = outdir / f"{src.stem} (converted).{ext}"
        n = 2
        while out.exists():
            out = outdir / f"{src.stem} (converted {n}).{ext}"
            n += 1
        self._conv_cancel.clear()
        self.log("INFO", f"Converting {src.name} to {fmt} ({q})")
        self._emit("conv", {"state": "running", "pct": 0, "text": "Starting…"})
        dur = 0.0
        try:
            r = subprocess.run([FFMPEG_PATH, "-i", str(src)], capture_output=True, text=True, timeout=30, creationflags=NOWIN)
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
            if m:
                dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
        except Exception:  # noqa: BLE001
            pass
        try:
            proc = subprocess.Popen([FFMPEG_PATH, "-y", "-v", "error", "-nostats", "-progress", "pipe:1", "-i", str(src), *args, str(out)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=NOWIN)
            self._conv_proc = proc
            last = 0.0
            for line in proc.stdout or []:
                m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
                if m and dur:
                    pct = min(99.0, int(m[1]) / 1_000_000 / dur * 100)
                    if time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        self._emit("conv", {"state": "running", "pct": round(pct, 1), "text": f"{int(pct)}%"})
            err = (proc.stderr.read() if proc.stderr else "").strip()
            proc.wait()
            if self._conv_cancel.is_set():
                try:
                    out.unlink()
                except OSError:
                    pass
                self.log("WARN", "Conversion cancelled")
                self._emit("conv", {"state": "cancelled", "text": "Cancelled"})
                return
            if proc.returncode != 0:
                try:
                    out.unlink()
                except OSError:
                    pass
                msg = (err.splitlines() or ["ffmpeg stopped with an error"])[-1][:200]
                self.log("ERROR", f"Conversion failed: {msg}")
                self._emit("conv", {"state": "error", "text": f"Conversion failed: {msg}"})
                return
            self.log("INFO", f"Conversion finished: {out.name}")
            self._emit("conv", {"state": "done", "pct": 100, "path": str(out), "text": f"Saved {out.name}", "size": out.stat().st_size})
            if self._settings().get("notify"):
                self.beep()
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Conversion failed: {clean_error(e)}")
            self._emit("conv", {"state": "error", "text": f"Conversion failed: {clean_error(e)}"})
        finally:
            self._conv_proc = None
            self._conv_busy = False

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

    # ---- app updates (from this app's GitHub releases) ----------------------
    def check_app_update(self) -> dict:
        if not UPDATE_REPO:
            return {"state": "off"}
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                                         headers={"User-Agent": "FlowlogolessDownloader", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                rel = json.loads(r.read())
            latest = str(rel.get("tag_name") or "").lstrip("v")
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

    # ---- speed test --------------------------------------------------------
    def speed_test(self) -> bool:
        if self._speed_busy:
            return False
        self._speed_busy = True
        self._speed_cancel.clear()
        self._bg(self._speed_test)
        return True

    def speed_cancel(self) -> bool:
        self._speed_cancel.set()
        return True

    def _measure(self, phase: str, seconds: float, workers: int) -> float:
        """Run several transfers at once for a few seconds. Returns megabits per second."""
        total, errors, lock = [0], [], threading.Lock()
        stop = threading.Event()
        blob = os.urandom(1_000_000) if phase == "up" else None

        def add(n: int) -> None:
            with lock:
                total[0] += n

        def work() -> None:
            while not stop.is_set() and not self._speed_cancel.is_set():
                try:
                    url = f"{SPEED_URL}/__up" if blob else f"{SPEED_URL}/__down?bytes=25000000"
                    req = urllib.request.Request(url, data=blob, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        if blob:
                            r.read()
                            add(len(blob))
                        else:
                            while not stop.is_set() and not self._speed_cancel.is_set():
                                chunk = r.read(65536)
                                if not chunk:
                                    break
                                add(len(chunk))
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
                    stop.wait(0.5)

        start = time.monotonic()
        for _ in range(workers):
            self._bg(work)
        mbps = 0.0
        while time.monotonic() - start < seconds and not self._speed_cancel.is_set():
            time.sleep(0.25)
            with lock:
                got = total[0]
            mbps = got * 8 / 1_000_000 / (time.monotonic() - start)
            self._emit("speed", {"state": "running", "phase": phase, "mbps": round(mbps, 1),
                                 "pct": min(100, int((time.monotonic() - start) / seconds * 100))})
        stop.set()
        if not total[0] and not self._speed_cancel.is_set():
            raise OSError(clean_error(errors[-1]) if errors else "no data received")
        return round(mbps, 1)

    def _speed_test(self) -> None:
        try:
            self._emit("speed", {"state": "running", "phase": "ping", "pct": 0})
            host = urllib.parse.urlparse(SPEED_URL)
            times = []
            for _ in range(5):
                t = time.monotonic()
                with socket.create_connection((host.hostname, host.port or 443), timeout=5):
                    times.append((time.monotonic() - t) * 1000)
            ping = round(sorted(times)[len(times) // 2])
            self._emit("speed", {"state": "running", "phase": "ping", "ping": ping, "pct": 100})
            down = self._measure("down", 8, 8)
            up = None if self._speed_cancel.is_set() else self._measure("up", 6, 4)
            if self._speed_cancel.is_set():
                self._emit("speed", {"state": "cancelled"})
                return
            self.log("INFO", f"Speed test: {down} Mbps down, {up} Mbps up, {ping} ms ping")
            self._emit("speed", {"state": "done", "ping": ping, "down": down, "up": up})
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Speed test failed: {clean_error(e)}")
            self._emit("speed", {"state": "error", "text": f"Speed test failed: {clean_error(e)}"})
        finally:
            self._speed_busy = False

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

    # ---- window events -----------------------------------------------------
    def _on_closing(self) -> bool:
        for job in list(self._jobs.values()):
            job.cancel.set()
        self._conv_cancel.set()
        self._store.save()
        return True
