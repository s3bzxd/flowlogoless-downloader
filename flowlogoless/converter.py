from __future__ import annotations

from .config import FFMPEG_PATH
from .config import NOWIN
from .helpers import clean_error
from .store import default_folder
from pathlib import Path
import base64
import re
import subprocess
import tempfile
import time


class ConverterMixin:
    """Part of Api (see engine.py)."""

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
        errlog = tempfile.TemporaryFile()
        try:
            proc = subprocess.Popen([FFMPEG_PATH, "-y", "-v", "error", "-nostats", "-progress", "pipe:1", "-i", str(src), *args, str(out)],
                                    stdout=subprocess.PIPE, stderr=errlog, text=True, creationflags=NOWIN)
            self._conv_proc = proc
            last = 0.0
            for line in proc.stdout or []:
                m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
                if m and dur:
                    pct = min(99.0, int(m[1]) / 1_000_000 / dur * 100)
                    if time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        self._emit("conv", {"state": "running", "pct": round(pct, 1), "text": f"{int(pct)}%"})
            proc.wait()
            errlog.seek(0)
            err = errlog.read().decode("utf-8", "replace").strip()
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
            errlog.close()
            self._conv_proc = None
            self._conv_busy = False
