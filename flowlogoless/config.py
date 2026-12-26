#!/usr/bin/env python3
"""
Flowlogoless Downloader - a friendly desktop front end for yt-dlp.

One file: the window design (UI_HTML, near the bottom) and the engine behind it. It runs in its own
native window (pywebview, using WebView2 on Windows), not in a web browser. The engine does the downloading (yt-dlp), tracks, queue, playlists, converter, history,
saved links, logs and settings.

Requires: Python 3.9+ and `pip install -r requirements.txt`  (yt-dlp, pillow, pywebview).
Optional but recommended: ffmpeg (MP3 conversion, HD merging, the Converter page).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

APP_TITLE = "Flowlogoless Downloader"
APP_VERSION = "0.0.1"  # change this for each new release
UPDATE_REPO = "s3bzxd/flowlogoless-downloader"  # "owner/name" on GitHub; the GitHub build fills this and the version number in
FROZEN = getattr(sys, "frozen", False)  # True when running as a packaged .exe/.app
SPEED_URL = "https://speed.cloudflare.com"  # used by the Speed Test page
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # keep ffmpeg from flashing a console on Windows


def _fatal(title: str, body: str) -> None:  # pragma: no cover
    """Show a plain error box (no GUI toolkit needed) and quit."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, body, title, 0x10)
        except Exception:  # noqa: BLE001
            print(f"{title}\n{body}", file=sys.stderr)
    else:
        print(f"{title}\n{body}", file=sys.stderr)
    sys.exit(1)


try:
    import yt_dlp
except ImportError:  # pragma: no cover
    _fatal(
        "yt-dlp missing",
        "yt-dlp is not installed.\n\nOpen a terminal and run:\n\n"
        "    pip install -r requirements.txt\n\nThen start this app again.",
    )

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # only the thumbnail-to-JPG step needs it; everything else works without

def find_ffmpeg() -> str | None:
    """Look for ffmpeg bundled inside the exe, next to it, then on PATH."""
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    candidates = []
    if FROZEN:
        candidates.append(Path(getattr(sys, "_MEIPASS", "")) / name)
        candidates.append(Path(sys.executable).parent / name)
        candidates.append(Path(sys.executable).parent / "Extras" / name)  # where Setup.exe puts the tools
    else:
        candidates.append(Path(__file__).resolve().parent.parent / name)
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg")

FFMPEG_PATH = find_ffmpeg()
HAS_FFMPEG = FFMPEG_PATH is not None


def find_deno() -> str | None:
    """YouTube needs a JavaScript runtime to list all formats. Look for deno bundled, next to the app, or on PATH."""
    name = "deno.exe" if os.name == "nt" else "deno"
    bases = [Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent, Path(sys.executable).parent / "Extras"] if FROZEN else [Path(__file__).resolve().parent.parent]
    found = next((str(b / name) for b in bases if (b / name).is_file()), None) or shutil.which("deno")
    if not found and not FROZEN:
        try:
            import deno  # installed by requirements.txt
            found = os.fsdecode(deno.find_deno_bin())
        except Exception:  # noqa: BLE001
            pass
    return found


DENO_PATH = find_deno()

# label shown on the chip -> max video height (None = no limit)
VIDEO_QUALITIES = {
    "Best": None,
    "8K": 4320,
    "4K": 2160,
    "1440p": 1440,
    "1080p+": 1080,  # YouTube "1080p Premium" (higher bitrate), needs a Premium login
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}
# "Audio codec" chip -> what audio-only mode saves
AUDIO_ONLY_CODEC = {"Auto": "best", "AAC": "m4a", "Opus": "opus", "MP3": "mp3", "FLAC": "flac"}
# containers that can hold an embedded cover picture
THUMB_CONTAINERS = {"mp4", "mkv", "mov"}
THUMB_AUDIO = {"mp3", "m4a", "opus", "flac"}

RETRY_STRATEGIES: list[tuple[str, dict]] = [
    ("standard method", {}),
    ("safari-style method", {"extractor_args": {"youtube": {"player_client": ["web_safari"]}}}),
    ("alternate method", {"extractor_args": {"youtube": {"player_client": ["default", "-web_embedded"]}},
                          "concurrent_fragment_downloads": 1}),
    ("TV method (slower)", {"extractor_args": {"youtube": {"player_client": ["tv"]}},
                            "concurrent_fragment_downloads": 1, "sleep_interval_requests": 1}),
]


class Cancelled(yt_dlp.utils.DownloadCancelled):
    """Raised inside a progress hook to abort the current download."""


class Paused(yt_dlp.utils.DownloadCancelled):
    """Raised inside a progress hook to stop a download that the user paused (it resumes later)."""
