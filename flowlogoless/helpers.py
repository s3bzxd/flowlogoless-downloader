from __future__ import annotations

from .config import FROZEN
from pathlib import Path
import base64
import re
import sys
import urllib.request


# --------------------------------------------------------------------------
# Small helpers (no UI code here, so they can be tested without a display)
# --------------------------------------------------------------------------
def human_size(n: float | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def human_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def quality_label(height: int | None) -> str | None:
    """1080 -> '1080p', 2160 -> '4K', 4320 -> '8K'."""
    if not height:
        return None
    if height >= 4000:
        return "8K"
    if height >= 2000:
        return "4K"
    return f"{height}p"


def best_height(info: dict) -> int | None:
    heights = [f.get("height") for f in info.get("formats") or [] if f.get("height")]
    return max(heights) if heights else None


def pick_thumbnail_url(info: dict) -> str | None:
    """Choose a clean 16:9 thumbnail (no black bars), preferring small JPEGs."""
    if info.get("_type") == "playlist":
        first = next((e for e in (info.get("entries") or []) if e), None)
        if first:
            info = first
    good = []
    for t in info.get("thumbnails") or []:
        w, h = t.get("width"), t.get("height")
        if t.get("url") and w and h and abs(w / h - 16 / 9) < 0.06 and 320 <= w <= 1300:
            good.append(t)
    if good:
        good.sort(key=lambda t: (t["url"].split("?")[0].endswith(".webp"), t["width"]))
        return good[0]["url"]
    return info.get("thumbnail")


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def clean_error(e: Exception) -> str:
    text = _ANSI.sub("", str(e)).replace("ERROR: ", "").strip()
    lines = text.splitlines()
    return (lines[0] if lines else type(e).__name__)[:200]


def fetch_image_data_url(url: str, limit: int = 6_000_000) -> tuple[str, bytes, str] | None:
    """Download an image. Returns (data URL, raw bytes, extension) or None, so a missing picture never breaks the app."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read(limit)
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if raw[:3] == b"\xff\xd8\xff":
            ctype, ext = "image/jpeg", "jpg"
        elif raw[:8] == b"\x89PNG\r\n\x1a\n":
            ctype, ext = "image/png", "png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ctype, ext = "image/webp", "webp"
        elif ctype.startswith("image/"):
            ext = ctype.split("/")[1].replace("jpeg", "jpg")
        else:
            return None
        return f"data:{ctype};base64,{base64.b64encode(raw).decode('ascii')}", raw, ext
    except Exception:  # noqa: BLE001
        return None


def version_tuple(v: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", v))


def is_installed() -> bool:
    """True when this copy came from Setup.exe (the uninstaller is beside it or one folder up, above Extras)."""
    here = Path(sys.executable).parent
    return bool(FROZEN) and any((d / "unins000.exe").is_file() for d in (here, here.parent))


def safe_name(text: str, limit: int = 120) -> str:
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", text or "").strip(" .")
    return text[:limit] or "file"
