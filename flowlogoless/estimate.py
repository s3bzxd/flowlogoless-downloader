"""How big a download will be, using the same format choice as the real download."""
from __future__ import annotations

from .config import yt_dlp
from .helpers import human_size
from .options import build_options
import copy

# rough bitrates (kbit/s) for audio the app re-encodes itself
REENCODED = {"MP3": 320, "FLAC": 900}


class _Quiet:
    def debug(self, msg): pass
    info = warning = error = debug


def _bytes(f: dict, duration: float) -> float:
    """Exact size if the site gives it, else its estimate, else bitrate x length."""
    size = f.get("filesize") or f.get("filesize_approx")
    if size:
        return size
    return (f.get("tbr") or 0) * 1000 / 8 * duration


def estimate(info: dict, spec: dict, settings: dict) -> str:
    """'1.4 GB · 5.2 Mbps', or '' when the site doesn't say enough to tell."""
    opts = build_options({**spec, "folder": "."}, settings=settings, cookies=None,
                         hook=lambda d: None, pp_hook=lambda d: None, logger=_Quiet())
    with yt_dlp.YoutubeDL(opts) as ydl:
        picked = ydl.process_ie_result(copy.deepcopy(info), download=False)
    formats = picked.get("requested_formats") or [picked]
    duration = info.get("duration") or 0
    sizes = [_bytes(f, duration) for f in formats]
    new = REENCODED.get(spec.get("acodec"))
    if new and duration:
        audio = [i for i, f in enumerate(formats) if f.get("vcodec") == "none"]
        if audio or spec.get("audio_only"):
            for i in audio or [0]:
                sizes[i] = new * 1000 / 8 * duration
    if not sizes or not all(sizes):
        return ""
    total = sum(sizes)
    rate = f" · {total * 8 / duration / 1_000_000:.1f} Mbps" if duration else ""
    return human_size(total) + rate
