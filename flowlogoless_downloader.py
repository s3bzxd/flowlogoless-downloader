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
APP_VERSION = "2.0"
UPDATE_REPO = ""  # "owner/name" on GitHub; the GitHub build fills this and the version number in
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
        candidates.append(Path(__file__).resolve().parent / name)
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg")

FFMPEG_PATH = find_ffmpeg()
HAS_FFMPEG = FFMPEG_PATH is not None


def find_deno() -> str | None:
    """YouTube needs a JavaScript runtime to list all formats. Look for deno bundled, next to the app, or on PATH."""
    name = "deno.exe" if os.name == "nt" else "deno"
    bases = [Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent, Path(sys.executable).parent / "Extras"] if FROZEN else [Path(__file__).resolve().parent]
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


class Cancelled(Exception):
    """Raised inside a progress hook to abort the current download."""


class Paused(Exception):
    """Raised inside a progress hook to stop a download that the user paused (it resumes later)."""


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


# --------------------------------------------------------------------------
# Track listing (for the Tracks panel and the Metadata popover)
# --------------------------------------------------------------------------
def _short_codec(c: str | None) -> str:
    c = (c or "").lower()
    if not c or c == "none":
        return "?"
    for key, name in (("av01", "AV1"), ("avc", "H.264"), ("hvc", "H.265"), ("hev", "H.265"), ("dvh", "Dolby Vision"),
                      ("vp09", "VP9"), ("vp9", "VP9"), ("mp4a", "AAC"), ("ec-3", "E-AC-3"), ("ac-3", "AC-3"),
                      ("opus", "Opus"), ("flac", "FLAC"), ("vorbis", "Vorbis")):
        if c.startswith(key):
            return name
    return c.split(".")[0]


def audio_layout(f: dict) -> tuple[str | None, int]:
    """(label, rank) of an audio format's channel layout. rank: 4 Atmos, 3 7.1, 2 5.1, 1 other surround, 0 stereo/unknown."""
    text = " ".join(str(f.get(k) or "") for k in ("format_id", "format_note", "format", "container")).lower()
    ch = f.get("audio_channels")
    if "atmos" in text or "joc" in text or ch == 16:
        return "Atmos", 4
    if ch == 8 or "7.1" in text:
        return "7.1", 3
    if ch == 6 or "5.1" in text:
        return "5.1", 2
    if ch and ch > 2:
        return f"{ch} ch", 1
    if ch == 2 or "stereo" in text:
        return "Stereo", 0
    if ch == 1:
        return "Mono", 0
    return None, 0


def describe_tracks(info: dict) -> tuple[list[dict], list[dict]]:
    """Split yt-dlp's format list into video and audio rows for the picker."""
    vids: list[dict] = []
    auds: list[dict] = []
    for f in info.get("formats") or []:
        vc, ac = f.get("vcodec") or "unknown", f.get("acodec") or "unknown"  # HLS audio groups often have no codec
        if (vc == "none" and ac == "none") or f.get("ext") == "mhtml" or not f.get("format_id"):
            continue  # storyboards and other non-media entries
        size = f.get("filesize") or f.get("filesize_approx")
        tbr = f.get("tbr") or f.get("vbr") or f.get("abr")
        row = {"id": str(f["format_id"]), "drm": bool(f.get("has_drm")), "ext": f.get("ext") or "?"}
        if vc != "none":
            h = f.get("height") or 0
            fps = f.get("fps")
            rng = f.get("dynamic_range")
            first = f"{h}p" if h else (f.get("resolution") or "video")
            if fps and fps > 30:
                first += f"{int(round(fps))}"
            bits = [first, _short_codec(vc)]
            if rng and rng != "SDR":
                bits.append(rng)
            if tbr:
                bits.append(f"{int(tbr)} kbps")
            if size:
                bits.append(human_size(size))
            if ac != "none":
                bits.append("with audio")
            bits.append(row["ext"])
            row.update(label="  ·  ".join(bits), sort=(h, tbr or 0), h=h, codec=_short_codec(vc), tbr=int(tbr or 0),
                       hdr=(rng if rng and rng != "SDR" else ""), audio=(ac != "none"), fps=int(fps or 0),
                       premium="Premium" in str(f.get("format_note")))
            vids.append(row)
        else:
            lang = str(f.get("language") or "und")
            layout, rank = audio_layout(f)
            bits = [lang, _short_codec(ac)]
            if layout:
                bits.append(layout)
            if tbr:
                bits.append(f"{int(tbr)} kbps")
            if size:
                bits.append(human_size(size))
            note = f.get("format_note")
            if note and str(note).lower() not in (lang.lower(), "default", (layout or "").lower()):
                bits.append(str(note))
            bits.append(row["ext"])
            row.update(label="  ·  ".join(bits), sort=(lang, -rank, -(tbr or 0)), lang=lang, rank=rank,
                       codec=_short_codec(ac), tbr=int(tbr or 0), layout=layout or "")
            auds.append(row)
    vids.sort(key=lambda r: r["sort"], reverse=True)
    auds.sort(key=lambda r: r["sort"])
    return vids, auds


_ISO3 = {"en": "eng", "es": "spa", "fr": "fra", "de": "deu", "it": "ita", "ja": "jpn", "jp": "jpn", "pt": "por",
         "ru": "rus", "zh": "zho", "ko": "kor", "pl": "pol", "tr": "tur", "nl": "nld", "sv": "swe", "da": "dan",
         "fi": "fin", "no": "nor", "cs": "ces", "hu": "hun", "ro": "ron", "sk": "slk", "el": "ell", "uk": "ukr",
         "ar": "ara", "hi": "hin", "th": "tha", "vi": "vie", "he": "heb", "bg": "bul", "hr": "hrv", "sr": "srp"}


def iso3(lang: str | None) -> str | None:
    """Map 'en', 'en-US', 'eng' ... to the 3-letter code containers expect."""
    l = (lang or "").lower().strip()
    if not l or l in ("und", "unknown", "none", "default", "auto"):
        return None
    base = re.split(r"[-_]", l)[0]
    if len(base) == 3 and base.isalpha():
        return base
    return _ISO3.get(base[:2])


# --------------------------------------------------------------------------
# yt-dlp options from the choices made in the window
# --------------------------------------------------------------------------
def build_options(spec: dict, *, settings: dict, cookies, hook, pp_hook, logger, warn=lambda m: None) -> dict:
    """Translate one queue item (the UI's choices) into a yt-dlp options dict."""
    folder = spec["folder"]
    ff = HAS_FFMPEG
    opts: dict = {
        "outtmpl": os.path.join(folder, "%(title).150B [%(id)s].%(ext)s"),
        "noplaylist": not spec.get("playlist"),
        "progress_hooks": [hook],
        "postprocessor_hooks": [pp_hook],
        "logger": logger,
        "quiet": True,
        "noprogress": True,  # our own progress bar replaces the console one
        "no_warnings": False,
        "restrictfilenames": False,
        "windowsfilenames": os.name == "nt",
        "ignoreerrors": "only_download" if spec.get("playlist") or spec.get("playlist_items") else False,
        "retries": 5,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,  # makes Pause/Resume pick up where it stopped
    }
    if spec.get("playlist_items"):
        opts["playlist_items"] = str(spec["playlist_items"])
    if ff and FFMPEG_PATH:
        opts["ffmpeg_location"] = FFMPEG_PATH
    if cookies:
        opts["cookiesfrombrowser"] = tuple(cookies)
    if settings.get("overwrite"):
        opts["overwrites"] = True
    if settings.get("turbo"):  # "Maximum speed" in Settings
        opts.update({"concurrent_fragment_downloads": 16,  # many pieces at once
                     "http_chunk_size": 10 * 1024 * 1024,  # ask in blocks, which some sites slow down less
                     "buffersize": 1024 * 1024,
                     "throttledratelimit": 100 * 1024})  # under 100 KB/s: fetch a fresh link

    container = str(spec.get("container") or "MP4").lower()
    vcodec = spec.get("vcodec") or "Auto"
    acodec = spec.get("acodec") or "Auto"
    quality = spec.get("quality") or "Best"
    embed = bool(spec.get("embed")) and ff
    pps: list[dict] = []

    if spec.get("audio_only"):
        aids = spec.get("audio_ids") or []
        opts["format"] = aids[0] if aids else "bestaudio/best"
        if ff:
            codec = AUDIO_ONLY_CODEC.get(acodec, "best")
            pps.append({"key": "FFmpegExtractAudio", "preferredcodec": codec, "preferredquality": "320"})
            pps.append({"key": "FFmpegMetadata", "add_metadata": True})
            if embed and codec in THUMB_AUDIO:
                opts["writethumbnail"] = True
                pps.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
                pps.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
        # without ffmpeg we simply keep the original audio stream
    else:
        height = VIDEO_QUALITIES.get(quality)
        cap = f"[height<={height}]" if height else ""
        vids, auds = spec.get("video_ids") or [], spec.get("audio_ids") or []
        vc = {"H.265": "h265", "H.264": "h264", "VP9": "vp9", "AV1": "av01"}.get(vcodec)
        ac = {"AAC": "aac", "Opus": "opus"}.get(acodec)
        if container == "mov" and not vc:
            vc = "h264"  # QuickTime-friendly
        if container == "webm":
            if acodec in ("AAC", "MP3", "FLAC"):
                warn(f"WebM can't hold {acodec} audio, so the audio codec was left on Auto.")
                acodec, ac = "Auto", None
            if vcodec in ("H.265", "H.264"):
                warn(f"WebM can't hold {vcodec} video, so the video codec was left on Auto.")
                vc = None
        sort: list[str] = []
        if vc:
            sort += ["res", f"vcodec:{vc}"]
        if ac:
            sort.append(f"acodec:{ac}")
        if quality == "1080p+" and not sort:
            sort = ["res"]
        if sort and not vids:
            opts["format_sort"] = sort

        if ff:
            if vids or auds:
                vpart = "+".join(vids) if vids else f"bv*{cap}"
                apart = "+".join(auds) if auds else "ba"
                fmt = vpart if (vids and not auds and spec.get("video_has_audio")) else f"{vpart}+{apart}"
                if not vids:
                    fmt += f"/b{cap}/best"
            else:
                fmt = f"bv*{cap}+ba/b{cap}/best"
                if quality == "1080p+":  # Premium stream first, normal 1080p if there is none
                    fmt = f"bv*{cap}[format_note*=Premium]+ba/{fmt}"
            opts["format"] = fmt
            if len(vids) > 1:
                opts["allow_multiple_video_streams"] = True
            if len(auds) > 1:
                opts["allow_multiple_audio_streams"] = True
            merge = {"mp4": "mp4/mkv", "mkv": "mkv", "webm": "webm/mkv", "mov": "mp4/mkv"}.get(container, "mp4/mkv")
            if len(vids) > 1:
                merge = "mkv"  # several videos only fit in mkv
            opts["merge_output_format"] = merge
            if container == "mov":
                pps.append({"key": "FFmpegVideoRemuxer", "preferedformat": "mov"})
            # tag audio tracks with their language, and re-encode the audio when asked to
            margs: list[str] = []
            if acodec == "MP3":
                margs += ["-c:a", "libmp3lame", "-b:a", "320k"]
            elif acodec == "FLAC":
                margs += ["-c:a", "flac"]
            for n, aid in enumerate(auds):
                code = iso3((spec.get("audio_langs") or {}).get(aid))
                if code:
                    margs += [f"-metadata:s:a:{n}", f"language={code}"]
            if margs:
                opts["postprocessor_args"] = {"merger": margs}
            pps.append({"key": "FFmpegMetadata", "add_metadata": True})
            if embed and (container in THUMB_CONTAINERS) and merge != "webm":
                opts["writethumbnail"] = True
                pps.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
                pps.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
        else:
            # Single-file formats only (usually capped at 720p) when we can't merge.
            opts["format"] = f"b{cap}/best"

    if spec.get("subs"):
        opts.update({"writesubtitles": True, "writeautomaticsub": True, "subtitleslangs": ["en.*", "en"]})
        if ff and not spec.get("audio_only"):
            pps.append({"key": "FFmpegEmbedSubtitle"})
    if pps:
        opts["postprocessors"] = pps
    if DENO_PATH:
        opts["js_runtimes"] = {"deno": {"path": DENO_PATH}}
    return opts


def final_path(info) -> str | None:
    """Where the finished file ended up (the folder, for a whole playlist)."""
    try:
        if not info:
            return None
        if info.get("_type") == "playlist":
            for e in info.get("entries") or []:
                p = final_path(e)
                if p:
                    return str(Path(p).parent)
            return None
        rd = info.get("requested_downloads") or []
        if rd and rd[0].get("filepath"):
            return rd[0]["filepath"]
        return info.get("filepath") or info.get("_filename")
    except Exception:  # noqa: BLE001
        return None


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


# --------------------------------------------------------------------------
# Saved data: settings, history, saved links (one small JSON file)
# --------------------------------------------------------------------------
def config_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "FlowlogolessDownloader"


def default_folder() -> str:
    d = Path.home() / "Downloads"
    return str(d if d.exists() else Path.home())


DEFAULT_SETTINGS = {
    "folder": "",
    "login": False,
    "browser": "",
    "notify": True,
    "overwrite": False,
    "embed": True,
    "subs": False,
    "parallel": 3,
    "turbo": False,
    "keys": {},  # keyboard shortcuts the person changed
    "fmt": {"container": "MP4", "vcodec": "Auto", "acodec": "Auto", "quality": "Best", "audio_only": False},
}


class Store:
    def __init__(self, path: Path | None = None):
        self.file = path or (config_dir() / "settings.json")
        self.lock = threading.Lock()
        self.data = {"settings": json.loads(json.dumps(DEFAULT_SETTINGS)),
                     "lists": {"history": {"Videos": [], "Audio": [], "Playlists": []}, "saved": [], "plhist": []}}
        try:
            raw = json.loads(self.file.read_text("utf-8"))
            s = raw.get("settings") or {}
            fmt = {**self.data["settings"]["fmt"], **(s.get("fmt") or {})}
            self.data["settings"].update({k: v for k, v in s.items() if k in DEFAULT_SETTINGS})
            self.data["settings"]["fmt"] = fmt
            lists = raw.get("lists") or {}
            for k in self.data["lists"]:
                if k in lists:
                    self.data["lists"][k] = lists[k]
        except Exception:  # noqa: BLE001
            pass
        if not self.data["settings"].get("folder"):
            self.data["settings"]["folder"] = default_folder()

    def save(self) -> None:
        with self.lock:
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.file.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
                os.replace(tmp, self.file)
            except OSError:
                pass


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


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
LOGO_PNG = (
    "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"
    "rkJggg=="
)


def make_icon(dest: str) -> None:
    """Write an .ico from the built-in logo (used by build.bat for the exe icon)."""
    if Image is None:
        raise SystemExit("Pillow is needed to make the icon.")
    import io
    img = Image.open(io.BytesIO(base64.b64decode(LOGO_PNG))).convert("RGBA")
    img.save(dest, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


# The window design (what used to be ui.html).
UI_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Flowlogoless Downloader</title>
<style>
  /* Layout: main window column on the left; the Tracks window slides in to its right and the pair stays centered. */
  :root {
    --bg: #07090E;
    --card: rgba(255,255,255,.055);
    --line: rgba(255,255,255,.10);
    --text: #F2F4F8;
    --muted: #A3A9B5;
    --accent: #FFFFFF;
    --accent-h: #E3E6EB;
    --on-accent: #0B0D12;
    --green: #34D17A;
    --amber: #F5A524;
    --red: #F87171;
    --panel: #0D1017;
    --field: rgba(0,0,0,.32);
    --font: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
    --mono: "Cascadia Mono", Consolas, "DejaVu Sans Mono", monospace;
    color-scheme: dark;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; overflow: hidden; }
  body {
    margin: 0; background: var(--bg); color: var(--text); font: 14px/1.4 var(--font);
    background-image:
      radial-gradient(520px 360px at 12% -2%, rgba(255,255,255,.12), transparent 70%),
      radial-gradient(520px 360px at 88% 102%, rgba(255,255,255,.06), transparent 70%);
    background-attachment: fixed;
  }
  button { font: inherit; color: inherit; cursor: pointer; border: 0; background: none; }
    
  /* header */
  .head { display: flex; align-items: center; gap: 14px; }
  .logo { width: 44px; height: 44px; border-radius: 13px; background: #000; border: 1px solid var(--line); display: grid; place-items: center; }
  .logo svg { width: 28px; height: 28px; }
  .head h1 { margin: 0; font-size: 20px; letter-spacing: -.01em; }
  .head p { margin: 1px 0 0; font-size: 11.5px; color: var(--muted); }
  .badge { margin-left: auto; font-size: 11px; color: var(--muted); padding: 6px 12px; border-radius: 99px; background: rgba(255,255,255,.06); border: 1px solid var(--line); }

  .card { background: var(--card); border: 1px solid var(--line); border-radius: 16px; padding: 20px; box-shadow: inset 0 1px 0 rgba(255,255,255,.06); }
  .label { font-size: 11px; font-weight: 600; letter-spacing: .08em; color: var(--muted); margin-bottom: 14px; }
  .field { display: flex; align-items: center; gap: 10px; background: var(--field); border: 1px solid var(--line); border-radius: 12px; padding: 7px 7px 7px 14px; min-width: 0; }
  .field:focus-within { border-color: rgba(255,255,255,.85); box-shadow: 0 0 0 2px rgba(255,255,255,.25); }
  .field svg { flex: none; }
  .field input { flex: 1; min-width: 0; background: none; border: 0; outline: 0; color: var(--text); font: inherit; font-size: 13.5px; padding: 8px 0; }
  .btn-s { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 600; padding: 8px 12px; border-radius: 9px; background: rgba(255,255,255,.07); border: 1px solid rgba(255,255,255,.12); }
  .btn-s:hover { background: rgba(255,255,255,.13); }

  .strip { display: flex; align-items: center; gap: 14px; margin-top: 12px; padding: 12px; border-radius: 12px; background: rgba(0,0,0,.28); border: 1px solid rgba(255,255,255,.06); min-width: 0; }
  .thumb { flex: none; width: 74px; height: 42px; border-radius: 7px; position: relative; overflow: hidden; background: radial-gradient(70% 90% at 18% 20%, rgba(190,194,204,.34), transparent 70%), radial-gradient(75% 95% at 88% 90%, rgba(160,165,176,.30), transparent 70%), radial-gradient(60% 70% at 55% 50%, rgba(20,22,28,.45), transparent 75%), #3a3d45; }
  .thumb::after { content: attr(data-dur); position: absolute; right: 3px; bottom: 3px; font-size: 9px; padding: 1px 4px; border-radius: 4px; background: rgba(0,0,0,.7); }
  .strip .t { min-width: 0; flex: 1; }
  .strip .t b { display: block; font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .strip .t span { font-size: 11px; color: var(--muted); }
  .pill { flex: none; font-size: 11px; font-weight: 600; color: var(--green); padding: 5px 12px; border-radius: 99px; background: rgba(52,209,122,.12); border: 1px solid rgba(52,209,122,.35); }

  .seg { display: inline-flex; padding: 3px; gap: 2px; border-radius: 10px; background: rgba(0,0,0,.3); border: 1px solid rgba(255,255,255,.07); }
  .seg button { padding: 7px 14px; border-radius: 8px; font-size: 12px; font-weight: 600; color: var(--muted); display: inline-flex; gap: 7px; align-items: center; }
  .seg button.on { background: rgba(255,255,255,.12); color: var(--text); }
  .sub { font-size: 11.5px; color: var(--muted); margin: 16px 0 8px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; }
  .chip { padding: 8px 13px; border-radius: 9px; font-size: 12px; font-weight: 600; background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.11); }
  .chip:hover { background: rgba(255,255,255,.12); }
  .chip.on { background: var(--accent); border-color: var(--accent); }
  .sw-row { display: flex; gap: 22px; flex-wrap: wrap; margin-top: 18px; }
  .sw { display: inline-flex; align-items: center; gap: 10px; font-size: 13px; }
  .track { width: 34px; height: 20px; border-radius: 99px; background: rgba(255,255,255,.14); position: relative; transition: background .15s; flex: none; }
  .track::after { content: ""; position: absolute; top: 3px; left: 3px; width: 14px; height: 14px; border-radius: 50%; background: #fff; transition: transform .15s; }
  .sw[aria-pressed="true"] .track { background: var(--accent); }
  .sw[aria-pressed="true"] .track::after { transform: translateX(14px); }
  .divider { height: 1px; background: #232733; margin: 18px 0; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .row small { display: block; font-size: 11px; color: var(--muted); margin-top: 2px; }

  .save { display: flex; gap: 10px; }
  .save .field { flex: 1; padding: 6px 14px; }
  .save .field input { padding: 8px 0; }

  .dl { display: flex; align-items: center; justify-content: center; gap: 10px; height: 56px; border-radius: 14px; background: var(--accent); font-weight: 600; font-size: 15px; box-shadow: inset 0 1px 0 rgba(255,255,255,.22); }
  .dl:hover { background: var(--accent-h); }
  .foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 11.5px; color: var(--muted); flex-wrap: wrap; }
  .foot .st { display: flex; align-items: center; gap: 8px; }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); }
  .foot nav { display: flex; gap: 4px; }
  .foot nav button { display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px; border-radius: 8px; color: var(--text); font-size: 11.5px; }
  .foot nav button:hover, .foot nav button.on { background: rgba(255,255,255,.12); }

  /* Tracks window */
  .tracks { width: min(640px, 100%); display: none; flex-direction: column; gap: 12px; animation: slide .28s cubic-bezier(.2,.8,.2,1); }
  .tracks.open { display: flex; }
  @keyframes slide { from { opacity: 0; transform: translateX(18px); } to { opacity: 1; transform: none; } }
  @media (prefers-reduced-motion: reduce) { .tracks { animation: none; } }
  .tracks .strip { margin: 0; background: var(--panel); border-color: var(--line); }
  .tracks .close { flex: none; width: 30px; height: 30px; border-radius: 8px; color: var(--muted); }
  .tracks .close:hover { background: rgba(255,255,255,.1); color: var(--text); }
  .tlabel { font-size: 11px; font-weight: 600; letter-spacing: .08em; color: var(--muted); padding-left: 4px; }
  .list { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 6px 0 10px; max-height: min(620px, 70vh); overflow-y: auto; }
  .sec { font-size: 11px; font-weight: 600; letter-spacing: .08em; color: var(--muted); padding: 12px 16px 6px; }
  .it { display: flex; align-items: center; gap: 12px; padding: 6px 16px; font: 12px/1.4 var(--mono); cursor: pointer; }
  .it:hover { background: #161B26; }
  .it input { appearance: none; width: 16px; height: 16px; flex: none; border: 1.5px solid #4a5160; border-radius: 4px; background: var(--panel); display: grid; place-items: center; margin: 0; cursor: pointer; }
  .it input:checked { background: var(--accent); border-color: var(--accent); }
  .it input:checked::after { content: ""; width: 4px; height: 8px; border: solid var(--on-accent); border-width: 0 2px 2px 0; transform: translateY(-1px) rotate(45deg); }
  .it input:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .it.drm { color: var(--muted); cursor: not-allowed; }
  .it.drm input { border-color: #2a303c; cursor: not-allowed; }
  .tag { padding: 1px 7px; border-radius: 6px; font: 600 10.5px var(--font); background: rgba(255,255,255,.08); color: var(--text); }
  .tag.sur { background: rgba(255,255,255,.16); color: #F2F4F8; }
  .tag.atmos { background: rgba(245,165,36,.2); color: #ffd28a; }
  .tag.hdr { background: rgba(167,139,250,.2); color: #d9cdff; }
  .note { font-size: 11px; color: var(--amber); padding: 0 16px; }
  .bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .bar .count { flex: 1; font-size: 11.5px; color: var(--muted); min-width: 120px; }
  .bar .go { background: var(--accent); padding: 9px 16px; border-radius: 9px; font-weight: 600; font-size: 12.5px; }
  .bar .go:disabled { background: #232733; color: var(--muted); cursor: not-allowed; }
  .bar .go:not(:disabled):hover { background: var(--accent-h); }
  .bar .alt { background: #161B26; padding: 9px 12px; border-radius: 9px; font-size: 11.5px; }
  .bar .alt:hover { background: #1F2633; }
  .hint { text-align: center; color: var(--muted); font-size: 11.5px; margin-top: 18px; }
  kbd { font: 600 10.5px var(--mono); padding: 1px 6px; border-radius: 5px; background: rgba(255,255,255,.1); }

  /* ---- Fullscreen 16:9 app: designed at 1280x720, scaled to fill the screen ---- */
  .app { position: absolute; left: 50%; top: 50%; width: 1219px; height: 686px; transform-origin: center; display: grid; grid-template-columns: 500px 1fr; gap: 32px; padding: 22px 40px 8px; }
  .left { display: flex; flex-direction: column; gap: 12px; min-height: 0; }
  .right { display: flex; flex-direction: column; gap: 12px; min-height: 0; }
  .left .card { padding: 14px 18px; }
  .left .label { margin-bottom: 10px; }
  .left .sub { margin: 12px 0 7px; }
  .left .sw-row { margin-top: 14px; }
  .left .divider { margin: 14px 0; }
  .left .dl { height: 50px; }
  .left .save-card { margin-top: 0; }
  .save { gap: 8px; }
  .save .field { padding: 6px 10px; gap: 8px; }
  /* long pill selectors with a sliding highlight */
  .pseg { position: relative; display: grid; grid-template-columns: repeat(var(--n), 1fr); padding: 4px; border-radius: 999px; background: rgba(0,0,0,.32); border: 1px solid var(--line); }
  .pseg .ind { position: absolute; top: 4px; bottom: 4px; left: 4px; width: calc((100% - 8px) / var(--n)); border-radius: 999px; background: var(--accent); box-shadow: inset 0 1px 0 rgba(255,255,255,.22); transition: transform .32s cubic-bezier(.2,.8,.2,1); }
  .pseg button { position: relative; z-index: 1; height: 34px; border-radius: 999px; font-size: 12.5px; font-weight: 600; color: var(--muted); transition: color .2s; }
  .pseg button:hover { color: var(--text); }
  .pseg button.on { color: var(--on-accent); }
  .pseg button:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 1px; }
  @media (prefers-reduced-motion: reduce) { .pseg .ind { transition: none; } }
  /* bottom bar spans both columns */
  .app { grid-template-rows: minmax(0, 1fr) auto; row-gap: 14px; }
  .bottom { grid-column: 1 / -1; display: flex; flex-direction: column; gap: 8px; }
  .bottom .status { margin: 0; }
  .bottom .save-card { padding: 12px 18px; display: flex; align-items: center; gap: 18px; margin: 0; }
  .bottom .save-card .label { margin: 0; white-space: nowrap; }
  .bottom .save { flex: 1; min-width: 0; }
  .right .strip { position: relative; }
  .format-card .sub.first { margin-top: 0; }
  .emb { display: flex; gap: 8px 16px; flex-wrap: wrap; }
  .emb .sw { gap: 8px; user-select: none; }
  .sw[hidden] { display: none; }
  .sw:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 3px; border-radius: 8px; }
  .acts { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }
  .acts .btn-s { margin: 0; height: 34px; padding: 0 14px; justify-content: center; white-space: nowrap; }
  .acts .btn-s:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .acts #qbtn { width: 34px; padding: 0; }
  /* thumbnail download: appears over the preview on hover / keyboard focus */
  .thumb::after { pointer-events: none; }
  .thumb-dl { position: absolute; inset: 0; display: grid; place-items: center; background: rgba(0,0,0,.5); opacity: 0; transition: opacity .15s; }
  .thumb:hover .thumb-dl, .thumb-dl:focus-visible { opacity: 1; }
  .thumb-dl svg { color: #fff; filter: drop-shadow(0 1px 3px rgba(0,0,0,.6)); transition: transform .15s; }
  .thumb-dl:hover svg { transform: scale(1.12); }
  .thumb-dl:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: -3px; }
  @media (hover: none) { .thumb-dl { opacity: 1; background: rgba(0,0,0,.35); } }
  @media (prefers-reduced-motion: reduce) { .thumb-dl { transition: none; } }
  .acts #qbtn svg { flex: none; }
  .qi.queued .st { color: #C9CED8; }
  .meta-pop { position: absolute; z-index: 6; top: calc(100% + 8px); right: 0; width: 360px; padding: 14px 16px; border-radius: 14px; background: var(--panel); border: 1px solid var(--line); box-shadow: 0 16px 40px rgba(0,0,0,.55); display: grid; grid-template-columns: auto 1fr; gap: 9px 18px; font-size: 12.5px; }
  .meta-pop[hidden] { display: none; }
  .meta-pop dt { color: var(--muted); }
  .meta-pop dd { margin: 0; text-align: right; font: 600 12px var(--mono); }
  .meta-pop .mh { grid-column: 1 / -1; font-size: 11px; font-weight: 600; letter-spacing: .08em; color: var(--muted); margin-top: 4px; }
  .meta-pop .mh:first-child { margin-top: 0; }
  .meta-pop .sep { grid-column: 1 / -1; height: 1px; background: var(--line); }
  /* downloads queue */
  .qhead { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 2px; }
  .qhead .count { font-size: 11.5px; color: var(--muted); }
  .qhead .qr { display: flex; align-items: center; gap: 10px; }
  .qhead .clr { background: #161B26; padding: 5px 10px; border-radius: 8px; font-size: 11.5px; font-weight: 600; border: 1px solid var(--line); }
  .qhead .clr[hidden] { display: none; }
  .qhead .clr:hover { background: #1F2633; }
  .qhead .clr:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .queue { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding-right: 2px; }
  .queue .empty { flex: none; padding: 14px; text-align: center; font-size: 12px; color: var(--muted); border: 1px dashed var(--line); border-radius: 12px; }
  .qi { flex: none; display: grid; grid-template-columns: auto 1fr auto auto; gap: 3px 12px; align-items: center; padding: 10px 14px; border-radius: 12px; background: var(--panel); border: 1px solid var(--line); }
  .qi .th { grid-column: 1; grid-row: 1 / span 2; width: 64px; height: 36px; border-radius: 6px; background: radial-gradient(70% 90% at 18% 20%, rgba(190,194,204,.34), transparent 70%), radial-gradient(75% 95% at 88% 90%, rgba(160,165,176,.30), transparent 70%), radial-gradient(60% 70% at 55% 50%, rgba(20,22,28,.45), transparent 75%), #3a3d45; border: 1px solid rgba(255,255,255,.08); }
  .qi .n { grid-column: 2; grid-row: 1; font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .qi .d { grid-column: 2; grid-row: 2; font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .qi .x, .qi .pz { grid-row: 1 / span 2; width: 28px; height: 28px; border-radius: 8px; color: var(--muted); }
  .qi .x { grid-column: 4; }
  .qi .pz { grid-column: 3; font-size: 11px; }
  .qi .pz[hidden] { display: none; }
  .qi .pz:hover { background: rgba(255,255,255,.1); color: var(--text); }
  .qi .pz:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .qi.paused .st { color: var(--amber); }
  .qi .x:hover { background: rgba(255,255,255,.1); color: var(--text); }
  .qi .x:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .qi .pb { grid-column: 1 / -1; height: 5px; border-radius: 99px; background: rgba(255,255,255,.1); overflow: hidden; margin-top: 4px; }
  .qi .pb i { display: block; height: 100%; width: 0; background: var(--accent); transition: width .25s linear; }
  .qi .st { grid-column: 1 / -1; font: 11px var(--mono); color: var(--muted); }
  .qi.done .st { color: var(--green); }
  .qi.done .pb i { background: var(--green); }
  .status { margin-top: auto; display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: var(--muted); padding-left: 4px; }
  .status .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); }
  .status.err { color: var(--red); }
  .status.err .dot { background: var(--red); }
  .dl-s { flex: none; display: inline-flex; align-items: center; gap: 7px; padding: 0 14px; border-radius: 12px; background: var(--accent); font-weight: 600; font-size: 13px; box-shadow: inset 0 1px 0 rgba(255,255,255,.22); }
  .dl-s:hover { background: var(--accent-h); }
  .dl-s:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .pop .menu { display: flex; flex-direction: column; gap: 2px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line); }
  .pop .menu button { text-align: left; padding: 8px 10px; border-radius: 8px; font-size: 12.5px; }
  .pop .menu button:hover { background: rgba(255,255,255,.1); }
  .right .strip { margin: 0; background: var(--panel); }
  .right .strip { gap: 18px; padding: 14px; }
  .right .strip .thumb { width: 192px; height: 108px; border-radius: 10px; }
  .right .strip .thumb::after { font-size: 11px; right: 6px; bottom: 6px; padding: 2px 6px; }
  .right .strip .t b { font-size: 16px; line-height: 1.3; white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  .right .strip .t span { display: block; margin-top: 6px; font-size: 12.5px; }
  .right .list { flex: none; max-height: 230px; }
  .right .bar { padding-top: 2px; }

  /* corner info menu */
  .about { position: fixed; top: 12px; left: 12px; z-index: 10; display: flex; align-items: center; gap: 8px; }
  .about .pop { left: 0; right: auto; top: 40px; }
  .about-wrap { position: relative; }
  .scrim { position: fixed; inset: 0; background: rgba(0,0,0,.5); z-index: 20; opacity: 0; pointer-events: none; transition: opacity .2s; }
  .scrim.open { opacity: 1; pointer-events: auto; }
  .drawer { position: fixed; top: 0; left: 0; bottom: 0; width: 240px; z-index: 21; background: var(--panel); border-right: 1px solid var(--line); padding: 14px 12px; transform: translateX(-100%); transition: transform .22s ease, visibility 0s linear .22s; display: flex; flex-direction: column; gap: 4px; visibility: hidden; }
  .drawer.open { transform: none; visibility: visible; box-shadow: 16px 0 40px rgba(0,0,0,.5); }
  .drawer .dh { display: flex; align-items: center; justify-content: space-between; padding: 2px 4px 12px; font-weight: 700; font-size: 15px; }
  .drawer a { display: flex; align-items: center; gap: 12px; padding: 9px 10px; border-radius: 9px; color: var(--muted); text-decoration: none; font-size: 14px; font-weight: 500; }
  .drawer a svg { flex: none; }
  .drawer a:hover { background: rgba(255,255,255,.07); color: var(--text); }
  .drawer a.active { color: #fff; font-weight: 600; }
  .drawer .nb { background: #fff !important; color: #0B0D12 !important; }
  .drawer { width: 260px; }
  .sbox { margin-top: auto; border-top: 1px solid var(--line); padding-top: 8px; }
  .drawer .spanel { position: static; width: auto; padding: 6px 6px 10px; background: none; border: 0; box-shadow: none; }
  .drawer .spanel[hidden] { display: none; }
  .setbtn { width: 100%; display: flex; align-items: center; gap: 12px; padding: 9px 10px; border-radius: 9px; color: var(--muted); font-size: 14px; font-weight: 500; text-align: left; }
  .setbtn:hover, .setbtn[aria-expanded="true"] { background: rgba(255,255,255,.07); color: var(--text); }
  .setbtn:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 1px; }
  .setbtn.on::after { content: ""; margin-left: auto; width: 8px; height: 8px; border-radius: 50%; background: var(--green); }
  .drawer a:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 1px; }
  .drawer .nb { margin-left: auto; background: #fff; color: #0B0D12; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 99px; }
  .info-btn { width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center; color: var(--muted); background: rgba(255,255,255,.06); border: 1px solid var(--line); }
  .info-btn:hover, .info-btn[aria-expanded="true"] { color: var(--text); background: rgba(255,255,255,.13); }
  .info-btn:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .pop { position: absolute; top: 40px; right: 0; width: 320px; padding: 16px; border-radius: 14px; background: var(--panel); border: 1px solid var(--line); box-shadow: 0 16px 40px rgba(0,0,0,.55); }
  .pop .head { align-items: flex-start; }
  .pop .head h1 { font-size: 16px; }
  .pop .ver { display: flex; justify-content: space-between; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); font-size: 11.5px; color: var(--muted); }
  .pop .ver b { font: 600 11.5px var(--mono); color: var(--text); }
  .left { gap: 16px; }
  .thead .count { font-size: 11.5px; color: var(--muted); white-space: nowrap; }
  .thead { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .thead .alt { background: #161B26; padding: 7px 12px; border-radius: 9px; font-size: 11.5px; font-weight: 600; border: 1px solid var(--line); }
  .thead .alt:hover { background: #1F2633; }

  .tog { display: inline-flex; align-items: center; gap: 8px; padding: 5px 0; border-radius: 8px; color: var(--muted); }
  .tog:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .tog svg { transition: transform .3s cubic-bezier(.2,.8,.2,1); }
  .tog[aria-expanded="false"] svg { transform: rotate(-90deg); }
  .tog .tlabel { padding: 0; color: inherit; }
  .tbody { flex: none; display: grid; grid-template-rows: 1fr; opacity: 1;
    transition: grid-template-rows .35s cubic-bezier(.2,.8,.2,1), opacity .3s ease; }
  .tbody.closed { grid-template-rows: 0fr; opacity: 0; pointer-events: none; }
  .tin .list { transition: transform .35s cubic-bezier(.2,.8,.2,1); }
  .tbody.closed .list { transform: translateY(-40px); }
  .tin { min-height: 0; overflow: hidden; display: flex; flex-direction: column; gap: 12px; }
  @media (prefers-reduced-motion: reduce) { .tbody, .tin .list, .tog svg { transition: none; } }
  .info-btn { position: relative; }
  .info-btn.on::after { content: ""; position: absolute; top: 3px; right: 3px; width: 8px; height: 8px; border-radius: 50%; background: var(--green); border: 1.5px solid var(--bg); }
  .dl, .dl-s { color: var(--on-accent); }
  .dl svg, .dl-s svg { stroke: var(--on-accent); }
  .pseg .ind, .dl-s, .dl { box-shadow: none; }
  .sw[aria-pressed="true"] .track::after { background: var(--on-accent); }
  /* frosted tinted-glass sidebar */
  .drawer { background: linear-gradient(160deg, rgba(120,130,170,.20), rgba(13,16,23,.55) 55%, rgba(60,70,110,.18)); -webkit-backdrop-filter: blur(22px) saturate(1.6); backdrop-filter: blur(22px) saturate(1.6); border-right: 1px solid rgba(255,255,255,.16); box-shadow: inset -1px 0 0 rgba(255,255,255,.05); }
  .drawer.open { box-shadow: 16px 0 40px rgba(0,0,0,.45), inset -1px 0 0 rgba(255,255,255,.05); }
  .drawer a:hover, .setbtn:hover, .setbtn[aria-expanded="true"] { background: rgba(255,255,255,.10); }
  .drawer .sbox { border-top-color: rgba(255,255,255,.14); }
  .scrim { background: rgba(0,0,0,.35); -webkit-backdrop-filter: blur(3px); backdrop-filter: blur(3px); }
  @supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) { .drawer { background: rgba(13,16,23,.96); } }
  /* slide back out the same way it came in: keep it visible until the slide finishes */
  .drawer.open { transition: transform .22s ease, visibility 0s; }
  @media (prefers-reduced-motion: reduce) { .drawer, .drawer.open, .scrim { transition: none; } }
  /* plain X, no circle */
  #menu, #menuclose { width: 30px; height: 30px; border-radius: 8px; background: none; border: 0; box-shadow: none; }
  #menu:hover, #menu[aria-expanded="true"], #menuclose:hover { background: rgba(255,255,255,.10); color: var(--text); }

  /* tab pages */
  .view { position: fixed; inset: 0; z-index: 5; overflow: auto; background: var(--bg); background-image: radial-gradient(520px 360px at 12% -2%, rgba(255,255,255,.12), transparent 70%), radial-gradient(520px 360px at 88% 102%, rgba(255,255,255,.06), transparent 70%); padding: 64px 24px 32px; }
  .view[hidden] { display: none; }
  .vin { max-width: 720px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
  .vin h2 { margin: 0; font-size: 22px; letter-spacing: -.01em; }
  .vin .sub { margin: -8px 0 4px; color: var(--muted); font-size: 13px; }
  .vin .field input, .vin select, .vin input[type=time], .vin input[type=date] { color: var(--text); font: inherit; font-size: 13.5px; }
  .vin select, .vin input[type=time], .vin input[type=date] { background: var(--field); border: 1px solid var(--line); border-radius: 10px; padding: 9px 10px; color-scheme: dark; }
  .vrow { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  .vrow > label { display: flex; flex-direction: column; gap: 5px; font-size: 11px; font-weight: 600; letter-spacing: .06em; color: var(--muted); }
  .btn-w { background: var(--accent); color: var(--on-accent); font-weight: 600; font-size: 13px; padding: 10px 16px; border-radius: 10px; }
  .btn-w:hover { background: var(--accent-h); }
  .btn-w:focus-visible, .li button:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .vlist { display: flex; flex-direction: column; gap: 8px; }
  .li { display: flex; align-items: center; gap: 12px; padding: 12px 14px; border-radius: 12px; background: var(--card); border: 1px solid var(--line); min-width: 0; }
  .li .lt { flex: 1; min-width: 0; }
  .li .lt b { display: block; font-size: 13.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .li .lt span { font-size: 11.5px; color: var(--muted); }
  .li button { font-size: 12px; font-weight: 600; padding: 6px 10px; border-radius: 8px; background: rgba(255,255,255,.07); border: 1px solid rgba(255,255,255,.12); }
  .li button:hover { background: rgba(255,255,255,.14); }
  .vempty { text-align: center; padding: 22px; border: 1px dashed var(--line); border-radius: 14px; color: var(--muted); font-size: 13px; }
  .drop { text-align: center; padding: 38px 20px; border: 1.5px dashed rgba(255,255,255,.22); border-radius: 16px; color: var(--muted); font-size: 13.5px; }
  .drop b { display: block; color: var(--text); font-size: 15px; margin-bottom: 4px; }
  .pill { font-size: 10.5px; font-weight: 700; letter-spacing: .06em; padding: 3px 8px; border-radius: 99px; background: rgba(255,255,255,.1); color: var(--muted); }
  .vrow[hidden], .vin [hidden] { display: none !important; }
  .vin .pill { border: 1px solid var(--line); color: var(--muted); background: rgba(255,255,255,.08); font-size: 11.5px; padding: 5px 12px; letter-spacing: 0; }
  .vin .pill:empty { display: none; }
  #plh-clear, #hi-clear { background: none; border: 0; padding: 4px 6px; color: var(--muted); }
  #plh-clear:hover, #hi-clear:hover { background: none; color: var(--text); text-decoration: underline; }
  .li.pick { cursor: pointer; }
  .li .lt b.open { cursor: pointer; }
  .li .lt b.open:hover { text-decoration: underline; }
  .li.pick:hover { background: rgba(255,255,255,.09); }
  .li .xbtn { width: 28px; height: 28px; padding: 0; display: grid; place-items: center; background: none; border: 0; color: var(--muted); border-radius: 8px; }
  .li .xbtn:hover { background: rgba(255,255,255,.12); color: var(--text); }
  #view-playlists .field { min-height: 52px; padding: 8px 8px 8px 16px; border-radius: 14px; }
  #pl-load { align-self: center; width: 36px; height: 36px; padding: 0; justify-content: center; background: none; box-shadow: none; color: var(--muted); border-radius: 9px; }
  #pl-load svg { width: 18px; height: 18px; stroke: currentColor; }
  #pl-load:hover { background: rgba(255,255,255,.10); color: var(--text); }
  .drop { padding: 18px 16px; font-size: 12.5px; border-radius: 12px; }
  #cv-pick { color: var(--text); font-size: inherit; text-decoration: underline; text-underline-offset: 3px; padding: 0; }
  #cv-pick:hover { color: #fff; }
  #cv-pick:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 3px; border-radius: 4px; }
  .cvgrid { display: grid; grid-template-columns: 1fr 210px; gap: 16px; align-items: stretch; }
  .cvgrid .drop { min-height: 260px; display: flex; align-items: center; justify-content: center; flex-wrap: wrap; gap: 4px; }
  .cvopts { display: flex; flex-direction: column; gap: 14px; }
  .cvopts .vrow { flex-direction: column; align-items: stretch; gap: 14px; }
  .cvopts select { width: 100%; }
  .cvopts .btn-w { width: 100%; }
  @media (max-width: 620px) { .cvgrid { grid-template-columns: 1fr; } .cvgrid .drop { min-height: 160px; } }
  .cvgrid { grid-template-columns: 1fr 300px; }
  .cvgrid .drop { min-height: 250px; }
  .cvopts { gap: 18px; }
  .vl { font-size: 12px; font-weight: 600; color: var(--muted); margin: 0 0 8px 2px; }
  .cvbot { margin-top: auto; display: flex; flex-direction: column; gap: 10px; }
  .cvbot .pill { align-self: flex-start; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cvbot .btn-w { width: 100%; height: 44px; border-radius: 999px; }
  @media (max-width: 620px) { .cvgrid { grid-template-columns: 1fr; } }
  .cvbot .btn-p { height: 44px; border-radius: 999px; background: rgba(255,255,255,.07); border: 1px solid var(--line); font-size: 13px; font-weight: 600; width: 100%; }
  .cvbot .btn-p:hover, .cvbot .btn-p[aria-expanded="true"] { background: rgba(255,255,255,.14); }
  .cvbot .btn-p:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .cvprev { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  .cvprev[hidden] { display: none; }
  .cvprev figure { margin: 0; }
  .cvprev canvas, .cvprev img { display: block; width: 100%; aspect-ratio: 16/9; object-fit: cover; border-radius: 12px; border: 1px solid var(--line); background: #000; }
  .cvprev figcaption { margin-top: 7px; font-size: 12px; font-weight: 600; color: var(--muted); }
  .cvinfo { grid-column: 1 / -1; margin: 0; font-size: 12.5px; color: var(--muted); }
  .cvaudio { grid-column: 1 / -1; padding: 22px; border: 1px dashed var(--line); border-radius: 14px; color: var(--muted); font-size: 13px; text-align: center; }
  @media (max-width: 620px) { .cvprev { grid-template-columns: 1fr; } }
  .cvcust { display: flex; align-items: center; gap: 12px; margin-top: 12px; padding: 0 4px; }
  .cvcust[hidden] { display: none; }
  .cvcust input { flex: 1; min-width: 0; height: 4px; accent-color: #fff; cursor: pointer; }
  .cvcust output { width: 40px; text-align: right; font-size: 12.5px; font-weight: 600; font-variant-numeric: tabular-nums; }
  #cv-q button { font-size: 12px; }
  .logbox { font: 12px/1.7 var(--mono); background: rgba(0,0,0,.35); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; height: 340px; overflow: auto; white-space: pre-wrap; word-break: break-word; }
  .logbox:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .logbox .t { color: #6B7280; }
  .logbox .INFO { color: var(--muted); } .logbox .WARN { color: var(--amber); } .logbox .ERROR { color: var(--red); }
  .logbox .lv { display: inline-block; width: 5.5ch; font-weight: 700; }
  .txtbtn { background: none; border: 0; padding: 4px 8px; font-size: 12px; font-weight: 600; color: var(--muted); border-radius: 6px; }
  .txtbtn:hover { color: var(--text); text-decoration: underline; }
  .txtbtn:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 1px; }
  .sgrp .label { margin-bottom: 6px; }
  .srow { padding: 12px 0; border-top: 1px solid var(--line); }
  .sgrp .label + .srow { border-top: 0; }
  .vin .pill { }
  .brow { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 12px; font-size: 12.5px; }
  .brow[hidden], .brow select[hidden] { display: none; }
  .bstat { display: inline-flex; align-items: center; gap: 7px; color: var(--muted); }
  .bstat svg { flex: none; color: var(--green); }
  .bstat.none svg { color: var(--amber); }
  .brow select { background: var(--field); border: 1px solid var(--line); border-radius: 9px; padding: 7px 10px; color: var(--text); font: inherit; font-size: 12.5px; color-scheme: dark; }
  .brow select:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }
  .srow .brow + * { }

  /* ---- wired-up additions ---- */
  .toast { position: fixed; left: 50%; bottom: 22px; transform: translate(-50%, 16px); z-index: 60; max-width: min(560px, 90vw); padding: 11px 18px; border-radius: 12px; background: var(--panel); border: 1px solid var(--line); box-shadow: 0 16px 40px rgba(0,0,0,.55); font-size: 12.5px; line-height: 1.45; opacity: 0; pointer-events: none; transition: opacity .2s, transform .28s cubic-bezier(.2,.8,.2,1); }
  .toast.show { opacity: 1; transform: translate(-50%, 0); }
  .toast.err { border-color: rgba(248,113,113,.5); color: #fecaca; }
  .toast.warn { border-color: rgba(245,165,36,.5); color: #fde3b0; }
  .toast.ok { border-color: rgba(52,209,122,.45); }
  .strip .pill { flex: none; font-size: 11px; font-weight: 600; letter-spacing: 0; padding: 5px 12px; border: 1px solid var(--line); color: var(--muted); background: rgba(255,255,255,.08); }
  .strip .pill.ok { color: var(--green); background: rgba(52,209,122,.12); border-color: rgba(52,209,122,.35); }
  .strip .pill.err { color: var(--red); background: rgba(248,113,113,.12); border-color: rgba(248,113,113,.4); }
  .strip .pill.busy { color: var(--amber); background: rgba(245,165,36,.12); border-color: rgba(245,165,36,.35); animation: pulse 1.1s ease-in-out infinite; }
  .strip .pill[hidden] { display: none; }
  .thumb { background-size: cover; background-position: center; }
  .thumb[data-dur=""]::after { display: none; }
  .pseg.off { opacity: .36; pointer-events: none; }
  .pseg { transition: opacity .2s; }
  .qi .th { background-size: cover; background-position: center; }
  .qi { animation: qin .24s cubic-bezier(.2,.8,.2,1); }
  @keyframes qin { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: none; } }
  @keyframes pulse { 50% { opacity: .5; } }
  .qi.err .st { color: var(--red); white-space: normal; }
  .qi.err .pb i { background: var(--red); }
  .qi.cancelled .st { color: var(--muted); }
  .qi.running .pb i.busy { animation: pulse 1.1s ease-in-out infinite; }
  .qi .st { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .qi .pz.open { font-size: 13px; }
  @media (prefers-reduced-motion: reduce) { .qi, .toast, .strip .pill.busy, .qi.running .pb i.busy { animation: none; transition: none; } }
  .hintline { font-size: 11px; color: var(--muted); padding: 2px 16px 6px; }
  .empty-list { padding: 18px 16px; font-size: 12px; color: var(--muted); }
  .li input[type=checkbox] { accent-color: #fff; width: 16px; height: 16px; flex: none; }
  .vin select, .vin input[type=time], .vin input[type=date] { cursor: pointer; }
  .cvbot button.pill { cursor: pointer; text-align: left; }
  .cvbot button.pill:hover { background: rgba(255,255,255,.16); }
  .cvbot .pill.err { color: var(--red); } .cvbot .pill.ok { color: var(--green); }
  .thead .qr { display: flex; align-items: center; gap: 10px; }
  .abrow { display: flex; gap: 8px; align-items: center; }
  .btn-s:disabled { opacity: .5; cursor: default; }
  .btn-s:focus-visible, .thead .alt:focus-visible { outline: 2px solid rgba(255,255,255,.75); outline-offset: 2px; }

  /* top tab bar (the menu), same colour as the window background */
  .about, .scrim, .drawer .dh, .drawer a svg { display: none; }
  .drawer, .drawer.open { top: 0; left: 0; right: 0; bottom: auto; width: auto; height: 46px; flex-direction: row; align-items: stretch; gap: 2px; padding: 0 12px; transform: none; visibility: visible; transition: none; background: var(--bg); border: 0; box-shadow: none; -webkit-backdrop-filter: none; backdrop-filter: none; }
  .drawer a, .drawer .setbtn { width: auto; gap: 6px; padding: 3px 9px 0; border-radius: 0; border-bottom: 3px solid transparent; text-transform: uppercase; font-size: 13.5px; font-weight: 700; white-space: nowrap; color: #D5D9E0; }
  .drawer a:hover, .drawer a.active, .drawer .setbtn:hover { background: none; color: #fff; }
  .drawer a.active { border-bottom-color: #fff; }
  .drawer .sbox { display: flex; margin: 0; padding: 0; border: 0; }
  .drawer .setbtn.on::after { margin-left: 0; }
  .navb { align-self: center; width: 28px; height: 28px; font-size: 18px; color: #D5D9E0; border-radius: 7px; flex: none; }
  .navb:hover:not(:disabled) { background: rgba(255,255,255,.1); }
  .navb:disabled { opacity: .3; cursor: default; }
  #nav-fwd { margin-right: 10px; }
  .view { top: 46px; padding-top: 24px; }
</style></head><body>
<div class="toast" id="toast" role="status" aria-live="polite"></div>

<div class="about">
  <button id="menu" class="info-btn" type="button" aria-label="Open menu" aria-controls="drawer" aria-expanded="false" title="Menu (C)"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg></button>
</div>
<div class="scrim" id="scrim"></div>
<nav class="drawer" id="drawer" aria-label="Main menu">
  <button class="navb" id="nav-back" type="button" aria-label="Back" title="Back" disabled>←</button><button class="navb" id="nav-fwd" type="button" aria-label="Forward" title="Forward" disabled>→</button>
  <div class="dh"><span>Menu</span><button id="menuclose" class="info-btn" type="button" aria-label="Close menu"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
  <a href="#" class="active"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>Download</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h13M3 12h13M3 18h7"/><path d="M19 8v9"/><circle cx="17" cy="17" r="2"/></svg>Playlists</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h13l-3-3M20 16H7l3 3"/></svg>Converter</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/></svg>History</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.700 5.700l1-1"/></svg>Saved Links</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 18a9 9 0 1 1 16 0"/><path d="M12 14l4-4"/></svg>Speed Test</a>
  <a href="#" class=""><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/></svg>Logs</a>
  <div class="sbox">
    <a href="#" id="info" class="setbtn"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>Settings</a>
  </div>
</nav>
<section class="view" id="view-playlists" hidden><div class="vin">
  <h2>Playlists</h2><p class="sub">Paste a playlist or channel link, then pick which videos to download.</p>
  <label class="field"><input id="pl-url" placeholder="https://youtube.com/playlist?list=…" spellcheck="false"><button class="dl-s" id="pl-load" type="button" aria-label="Download" title="Download"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg></button></label>
  <div class="vlist" id="pl-list"><div class="vempty">No playlist loaded yet. Paste a link above and press Download.</div></div>
  <div class="vrow" id="pl-actions" hidden><button class="btn-w" id="pl-send" type="button">Download selected</button><span class="pill" id="pl-count"></span><button class="txtbtn" id="pl-all" type="button">Select none</button></div>
  <div class="vrow" style="justify-content:space-between;margin-top:10px"><span class="label" style="margin:0">RECENT PLAYLISTS</span><button class="btn-s" id="plh-clear" type="button">Clear</button></div>
  <div class="vlist" id="pl-hist"></div>
</div></section>
<section class="view" id="view-converter" hidden><div class="vin">
  <h2>Converter</h2><p class="sub">Convert files you already have, no download needed.</p>
  <div class="cvgrid">
  <div class="drop" id="cv-drop"><span id="cv-dt">Drop a file here or</span> <button id="cv-pick" type="button">choose one</button><input id="cv-file" type="file" hidden></div>
  <div class="cvopts">
    <div><div class="vl">Convert to</div><div class="pseg" id="cv-fmt" role="radiogroup" aria-label="Convert to"></div></div>
    <div><div class="vl">Quality</div><div class="pseg" id="cv-q" role="radiogroup" aria-label="Quality"></div>
      <div class="cvcust" id="cv-cust" hidden><input type="range" id="cv-slide" min="1" max="100" value="70" aria-label="Custom quality"><output id="cv-sv" for="cv-slide">70%</output></div></div>
    <div class="cvbot"><button class="pill" id="cv-status" type="button" hidden></button><button class="btn-p" id="cv-prev-btn" type="button" aria-expanded="false" aria-controls="cv-prev">Preview</button><button class="btn-w" id="cv-go" type="button">Convert</button></div>
  </div>
  </div>
  <div class="cvprev" id="cv-prev" hidden>
    <figure><canvas id="cv-a"></canvas><figcaption>Original</figcaption></figure>
    <figure><img id="cv-b" alt="Preview after conversion"><figcaption id="cv-bc">After conversion</figcaption></figure>
    <p class="cvinfo" id="cv-info"></p>
  </div>
</div></section>
<section class="view" id="view-history" hidden><div class="vin">
  <h2>History</h2><p class="sub">Everything you've downloaded.</p>
  <div class="pseg" id="hi-tabs" role="radiogroup" aria-label="History type" style="max-width:360px"></div>
  <div class="vrow"><button class="btn-s" id="hi-clear" type="button">Clear videos</button></div>
  <div class="vlist" id="hi-list"></div>
</div></section>
<section class="view" id="view-saved" hidden><div class="vin">
  <h2>Saved Links</h2><p class="sub">Keep links for later and send them to Download when you're ready.</p>
  <label class="field"><input id="sv-url" placeholder="Paste a link to save" spellcheck="false"><button class="btn-s" id="sv-add" type="button">Save</button></label>
  <div class="vlist" id="sv-list"></div>
</div></section>
<section class="view" id="view-speed" hidden><div class="vin">
  <h2>Speed Test</h2><p class="sub">Check your internet speed. Takes about 15 seconds and uses your data allowance, a lot of it on fast connections.</p>
  <div class="card">
    <div class="row srow" style="border-top:0"><div>Download<small>How fast you receive</small></div><b id="st-down">-</b></div>
    <div class="row srow"><div>Upload<small>How fast you send</small></div><b id="st-up">-</b></div>
    <div class="row srow"><div>Ping<small>Response time, lower is better</small></div><b id="st-ping">-</b></div>
  </div>
  <p class="sub" id="st-msg" role="status"></p>
  <div class="vrow"><button class="btn-w" id="st-go" type="button">Start test</button></div>
</div></section>
<section class="view" id="view-logs" hidden><div class="vin">
  <h2>Logs</h2><p class="sub">What the app has been doing. Handy if a download fails.</p>
  <div class="pseg" id="lg-tabs" role="radiogroup" aria-label="Log level" style="max-width:420px"></div>
  <div class="vrow" style="justify-content:flex-end;gap:6px"><button class="txtbtn" id="lg-copy" type="button">Copy</button><button class="txtbtn" id="lg-clear" type="button">Clear</button></div>
  <div class="logbox" id="lg-box" role="log" tabindex="0"></div>
</div></section>
<section class="view" id="view-settings" hidden><div class="vin">
  <h2>Settings</h2><p class="sub">Change how the app behaves. Everything is saved automatically.</p>
  <div class="card sgrp">
    <div class="label">GENERAL</div>
    <div class="row srow"><div>Download folder<small id="set-dir">Where finished files are saved</small></div><button class="btn-s" id="set-open" type="button">Open folder</button></div>
    <div class="srow"><div class="row"><div>Use my browser login<small>Uses your browser's saved cookies (your login data). Only if a video is blocked or age-restricted</small></div><button class="sw" id="login" type="button" aria-pressed="false" aria-label="Use my browser login"><span class="track"></span></button></div>
      <div class="brow" id="br-row" hidden>
        <span class="bstat" id="br-stat" role="status"></span>
        <select id="br-sel" aria-label="Browser to use" hidden></select>
        <button class="txtbtn" id="br-again" type="button">Check again</button>
      </div>
    </div>
    <div class="row srow"><div>Fullscreen<small>Press F or F11 anywhere to toggle, Esc to leave</small></div><button class="btn-s" id="fs" type="button" title="Fullscreen (F)">Toggle</button></div>
  </div>
  <div class="card sgrp">
    <div class="label">DOWNLOADS</div>
    <div class="row srow"><div>Simultaneous downloads<small>How many items download at the same time</small></div><select id="s-par" aria-label="Simultaneous downloads"><option>1</option><option>2</option><option>3</option><option>4</option><option>5</option><option>6</option></select></div>
    <div class="row srow"><div>Maximum speed<small>Downloads many pieces at once. Your connection and the site still set the limit</small></div><button class="sw" id="s-turbo" type="button" aria-pressed="false" aria-label="Maximum speed"><span class="track"></span></button></div>
    <div class="row srow"><div>Notify when a download finishes<small>Plays a sound and shows a message</small></div><button class="sw" id="s-notify" type="button" aria-pressed="true" aria-label="Notify when a download finishes"><span class="track"></span></button></div>
    <div class="row srow"><div>Overwrite existing files<small>Off: a file that already exists is skipped</small></div><button class="sw" id="s-over" type="button" aria-pressed="false" aria-label="Overwrite existing files"><span class="track"></span></button></div>
    <div class="row srow"><div>Embed thumbnail and metadata<small>Adds the cover picture and tags (needs ffmpeg)</small></div><button class="sw" id="s-embed" type="button" aria-pressed="true" aria-label="Embed thumbnail and metadata"><span class="track"></span></button></div>
  </div>
  <div class="card sgrp">
    <div class="label">KEYBOARD SHORTCUTS</div>
    <div id="keys"></div>
    <div class="row srow"><div><small>Click a shortcut, then press the new keys. Esc cancels, Backspace removes it.</small></div><button class="btn-s" id="keys-reset" type="button">Reset to default</button></div>
  </div>
  <div class="card sgrp">
    <div class="label">ABOUT</div>
    <div class="row srow"><div>Flowlogoless Downloader<small id="ab-app">Early build, so things may change</small><small id="ab-up" style="color:var(--green)"></small></div><button class="btn-s" id="ab-check" type="button">Check for updates</button></div>
    <div class="row srow"><div>yt-dlp<small id="ab-yt">Version unknown</small></div><button class="btn-s" id="ab-upd" type="button">Update yt-dlp</button></div>
    <div class="row srow"><div>ffmpeg<small id="ab-ff">Checking…</small></div></div>
    <div class="row srow"><div>Uninstall<small id="ab-un">Remove the app from this PC</small></div><button class="btn-s" id="ab-uninstall" type="button" style="color:var(--red)">Uninstall…</button></div>
  </div>
</div></section>
<div class="app" id="app">
  <section class="left" aria-label="Flowlogoless Downloader">

    <div class="card">
      <div class="label">LINK</div>
      <label class="field" for="url">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#A3A9B5" stroke-width="2" stroke-linecap="round"><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/></svg>
        <input id="url" placeholder="Paste a video, playlist or Steam link" spellcheck="false" autocomplete="off">
        </label>
    </div>

    <div class="card format-card">
      <div class="label">FORMAT</div>
      <div class="sub first">Container</div>
      <div class="pseg" id="conts" role="radiogroup" aria-label="Container format"></div>
      <div class="sub">Video codec</div>
      <div class="pseg" id="codecs" role="radiogroup" aria-label="Video codec"></div>
      <div class="sub">Audio codec</div>
      <div class="pseg" id="acodecs" role="radiogroup" aria-label="Audio codec"></div>
      <div class="sub">Quality</div>
      <div class="pseg" id="chips" role="radiogroup" aria-label="Quality"></div>
      <div id="opts">
        <div class="sub">Options</div>
        <div class="emb">
          <button class="sw" id="e-audio" type="button" aria-pressed="false" title="Save only the sound, no picture"><span class="track"></span><span>Audio only</span></button>
          <button class="sw" id="e-subs" type="button" aria-pressed="false" title="Download English subtitles and add them to the video"><span class="track"></span><span>Subtitles</span></button>
          <button class="sw" id="e-list" type="button" aria-pressed="false" hidden title="Download every video in the playlist, not just this one"><span class="track"></span><span id="llabel">Download whole playlist</span></button>
        </div>
      </div>
    </div>
  </section>

  <aside class="right" aria-label="Tracks">
    <div class="strip">
      <div class="thumb" id="thumb" data-dur="">
        <button class="thumb-dl" id="tbtn" type="button" aria-label="Download thumbnail" title="Download thumbnail">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>
        </button>
      </div>
      <div class="t"><b id="vtitle">Paste a link to begin</b><span id="vsub">Its title, picture and best quality show up here</span>
        <div class="acts">
          <button class="btn-s meta-btn" id="metabtn" type="button" aria-expanded="false" aria-controls="metapop">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h16M4 12h16M4 18h10"/></svg>Metadata
          </button>
          <button class="btn-s" id="qbtn" type="button" aria-label="Add to queue" title="Add to queue">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>
          </button>
        </div>
      </div>
      <span class="pill" id="spill" hidden></span>
      <div class="meta-pop" id="metapop" role="dialog" aria-label="Metadata" hidden></div>
    </div>
    <div class="thead">
      <button class="tog" id="tog" type="button" aria-expanded="false" aria-controls="tbody" aria-label="Show tracks">
        <span class="tlabel">TRACKS</span>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>
      </button>
      <span class="qr"><span class="count" id="count"></span><button class="alt" id="surbtn" type="button" hidden title="Tick every 5.1, 7.1 and Atmos audio track">Tick surround</button></span>
    </div>
    <div class="tbody closed" id="tbody" inert><div class="tin">
    <div class="list" id="list"></div>
    </div></div>
    <div class="qhead"><span class="tlabel">DOWNLOADS</span><span class="qr"><span class="count" id="qcount">Nothing running</span><button class="clr" id="qclear" type="button" hidden>Clear finished</button></span></div>
    <div class="queue" id="queue"><div class="empty" id="qempty">Press Download and it shows up here.</div></div>
  </aside>

  <div class="bottom">
    <div class="status" id="ffs" role="status"><i class="dot"></i><span id="fft">ffmpeg ready · MP3 and HD enabled</span></div>

    <div class="card save-card">
      <div class="label">SAVE TO</div>
      <div class="save">
        <label class="field" for="dir"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#A3A9B5" stroke-width="2" stroke-linejoin="round"><rect x="3" y="8" width="18" height="11" rx="2"/><path d="M3 8V7l1-1.5h5L11 8"/></svg><input id="dir" value="" spellcheck="false"></label>
        <button class="btn-s" id="browse" type="button" style="padding:0 14px;border-radius:12px">Browse…</button>
        <button class="dl-s" id="dlbtn" type="button"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>Download</button>
      </div>
    </div>
  </div>
</div>

<script>
(() => {
"use strict";
/* =====================================================================
   Flowlogoless Downloader UI
   - Inside the app this talks to the Python engine over a local connection
     and gets progress back as events (window.flowEvent).
   - Opened in a normal browser it falls back to a small demo engine, so the design
     can still be previewed and clicked through.
   ===================================================================== */
const $ = id => document.getElementById(id);
const esc = t => String(t).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));

/* ---------- bridge ---------- */
let API = null, DEMO = false;
const EV = {};
window.flowEvent = (name, p) => { try { if (EV[name]) EV[name](p); } catch (e) { console.error(name, e); } };
async function call(name, ...a) {
  try { return await API[name](...a); }
  catch (e) { console.error(name, e); toast("Something went wrong: " + ((e && e.message) || e), "err"); return null; }
}

/* ---------- toast ---------- */
let toastT;
function toast(text, kind) {
  const t = $("toast"); t.textContent = text; t.className = "toast show " + (kind || "info");
  clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("show"), kind === "err" ? 6500 : 3800);
}
EV.toast = p => toast(p.text, p.kind);

/* ---------- state ---------- */
const S = {
  settings: { folder: "", login: false, browser: "", notify: true, overwrite: false, embed: true, subs: false, parallel: 3, turbo: false,
              fmt: { container: "MP4", vcodec: "Auto", acodec: "Auto", quality: "Best", audio_only: false } },
  ffmpeg: true, ytdlp: "?", frozen: false, browsers: [],
  lists: { history: { Videos: [], Audio: [], Playlists: [] }, saved: [], plhist: [] },
};
let LOGS = [];
let saveT;
const saveSettings = patch => { const { fmt, ...rest } = patch; Object.assign(S.settings, rest); if (fmt) S.settings.fmt = { ...S.settings.fmt, ...fmt }; call("set_settings", patch); };
const setFmt = (k, v) => saveSettings({ fmt: { [k]: v } });
const saveLists = () => { clearTimeout(saveT); saveT = setTimeout(() => call("set_lists", S.lists), 150); };

/* ---------- segmented selector with a sliding highlight ---------- */
function makeSeg(el, items, start, onpick) {
  el.style.setProperty("--n", items.length);
  const ind = document.createElement("span"); ind.className = "ind"; el.appendChild(ind);
  const btns = items.map((t, i) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = t; b.setAttribute("role", "radio");
    b.onclick = () => { select(i); if (onpick) onpick(i, t); };
    el.appendChild(b); return b;
  });
  function select(i) {
    ind.style.transform = `translateX(${i * 100}%)`;
    btns.forEach((b, k) => { b.classList.toggle("on", k === i); b.setAttribute("aria-checked", k === i); });
  }
  ind.style.transition = "none"; select(start); ind.offsetWidth; ind.style.transition = "";
  return {
    set(v, instant) {
      const i = typeof v === "number" ? v : items.indexOf(v); if (i < 0) return;
      if (instant) { ind.style.transition = "none"; select(i); ind.offsetWidth; ind.style.transition = ""; } else select(i);
    },
    value() { return (el.querySelector(".on") || {}).textContent || ""; },
  };
}
function bindSwitch(el, on, cb) {
  el.setAttribute("aria-pressed", on ? "true" : "false");
  el.onclick = () => { const v = el.getAttribute("aria-pressed") !== "true"; el.setAttribute("aria-pressed", v ? "true" : "false"); if (cb) cb(v); };
}
const isOn = el => el.getAttribute("aria-pressed") === "true";
function setSwitch(el, v) { el.setAttribute("aria-pressed", v ? "true" : "false"); }

const segCont = makeSeg($("conts"), ["MP4", "MKV", "WebM", "MOV"], 0, (i, t) => setFmt("container", t));
const segVc = makeSeg($("codecs"), ["Auto", "H.265", "H.264", "VP9", "AV1"], 0, (i, t) => setFmt("vcodec", t));
const segAc = makeSeg($("acodecs"), ["Auto", "AAC", "Opus", "MP3", "FLAC"], 0, (i, t) => setFmt("acodec", t));
const segQ = makeSeg($("chips"), ["Best", "8K", "4K", "1440p", "1080p+", "1080p", "720p", "480p", "360p"], 0, (i, t) => setFmt("quality", t));

/* ---------- scaling the 1219x686 layout to the window, fullscreen ---------- */
const app = $("app");
function fit() { const h = innerHeight - 46, s = Math.min(innerWidth / 1219, h / 686); app.style.top = 46 + h / 2 + "px"; app.style.transform = `translate(-50%,-50%) scale(${s})`; }
addEventListener("resize", fit); fit();
function toggleFs() {
  if (window.__FLOW__) { call("fullscreen"); return; }   // the app window
  document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen().catch(() => {});
}
$("fs").onclick = toggleFs;
const typing = e => /INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || e.target.isContentEditable;
addEventListener("keydown", e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "F11") { e.preventDefault(); toggleFs(); }
});

/* ---------- menu drawer and pages ---------- */
const info = $("info"), drawer = $("drawer");
const VIEWS = { "Download": null, "Playlists": "playlists", "Converter": "converter", "History": "history", "Saved Links": "saved", "Speed Test": "speed", "Logs": "logs", "Settings": "settings" };
let currentView = null;
function showView(name) {
  currentView = name;
  document.querySelectorAll(".view").forEach(v => v.hidden = v.id !== "view-" + name);
  if (name === "logs") drawLogs();
  if (name === "history") drawHist();
  if (name === "settings") refreshAbout();
}
drawer.querySelectorAll("a").forEach(a => a.addEventListener("click", e => {
  e.preventDefault();
  drawer.querySelector(".active")?.classList.remove("active"); a.classList.add("active");
  showView(VIEWS[a.textContent.replace(/\d+$/, "").trim()]);
  if (!navMoving && trail[at] !== a) { trail.splice(at + 1, Infinity, a); at++; }
  syncNav();
}));
const trail = [drawer.querySelector("a")]; let at = 0, navMoving = false;
function syncNav() { $("nav-back").disabled = at === 0; $("nav-fwd").disabled = at === trail.length - 1; }
function step(n) { at += n; navMoving = true; trail[at].click(); navMoving = false; }
$("nav-back").onclick = () => step(-1);
$("nav-fwd").onclick = () => step(1);
function toDownload(url) {
  drawer.querySelector("a").click();
  if (url) { urlIn.value = url; urlIn.dispatchEvent(new Event("input", { bubbles: true })); }
}

/* ---------- small helpers ---------- */
function item(title, sub, btns) {
  const d = document.createElement("div"); d.className = "li";
  d.innerHTML = `<div class="lt"><b>${esc(title)}</b><span>${esc(sub)}</span></div>`;
  btns.forEach(([label, fn]) => { const b = document.createElement("button"); b.type = "button"; b.textContent = label; b.onclick = fn; d.append(b); });
  return d;
}
const XSVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
const DLSVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>';
function iconBtn(svg, label, fn) {
  const b = document.createElement("button"); b.type = "button"; b.className = "xbtn"; b.innerHTML = svg;
  b.title = label; b.setAttribute("aria-label", label); b.onclick = fn; return b;
}
function when(ts) {
  if (!ts) return "";
  const d = new Date(ts), now = new Date(), day = 864e5;
  const t0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (ts >= t0) return "Today " + hm;
  if (ts >= t0 - day) return "Yesterday";
  if (ts >= t0 - 6 * day) return d.toLocaleDateString([], { weekday: "short" });
  return d.toLocaleDateString();
}
const mbs = v => v ? (v / 1048576).toFixed(1) + " MB/s" : "";
const mmss = s => (s == null || s < 0) ? "" : (s >= 3600 ? Math.floor(s / 3600) + ":" + String(Math.floor(s % 3600 / 60)).padStart(2, "0") : String(Math.floor(s / 60)).padStart(2, "0")) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
function copyText(txt, done) {
  const fallback = () => { const t = document.createElement("textarea"); t.value = txt; t.style.cssText = "position:fixed;opacity:0"; document.body.append(t); t.select(); try { document.execCommand("copy"); } catch (e) {} t.remove(); done(); };
  try { navigator.clipboard.writeText(txt).then(done, fallback); } catch (e) { fallback(); }
}

/* =====================================================================
   DOWNLOAD PAGE: link, preview strip, tracks
   ===================================================================== */
const urlIn = $("url"), vtitle = $("vtitle"), vsub = $("vsub"), thumbEl = $("thumb"), spill = $("spill");
const elist = $("e-list"), eaudio = $("e-audio"), esubs = $("e-subs"), llabel = $("llabel");
const list = $("list"), count = $("count"), tog = $("tog"), tbody = $("tbody");
const BASE = { title: "Paste a link to begin", sub: "Its title, picture and best quality show up here" };
const MAXROWS = 40;           // a playlist this short is shown as tickable videos in TRACKS
let L = null;                 // the link as the engine described it
let rid = 0, debounce = null, wasList = false, AO = false;
let pageRows = [], vidRows = [], audRows = [];

const looksLikeUrl = u => /^https?:\/\/\S+\.\S+/i.test(u);
const steamMatch = u => u.match(/store\.steampowered\.com\/app\/(\d+)/i);
const isListUrl = u => (/\/playlist(\?|\/|$)/i.test(u) && !/[?&]v=/i.test(u)) || /[?&]list=/i.test(u) || !!steamMatch(u);

function setPill(kind, text) { spill.className = "pill " + kind; spill.textContent = text || ""; spill.hidden = kind === "idle"; }
function renderStrip() {
  if (!L) {
    vtitle.textContent = BASE.title; vsub.textContent = BASE.sub; thumbEl.dataset.dur = "";
    thumbEl.style.backgroundImage = ""; setPill("idle"); return;
  }
  vtitle.textContent = L.title || ""; vsub.textContent = L.sub || "";
  thumbEl.dataset.dur = L.state === "ready" ? (L.playlist ? `${L.n} videos` : (L.dur || "")) : "";
  thumbEl.style.backgroundImage = L.thumb ? `url("${L.thumb}")` : "";
  if (L.state === "checking") setPill("busy", "Checking…");
  else if (L.state === "ready") setPill("ok", "✓ Ready");
  else setPill("err", "✕ Not found");
}

const hq = v => (v.h ? v.h + "p" : "video") + (v.fps > 30 ? v.fps : "");
function mkRow(text, tag, tagCls, drm, data) {
  const l = document.createElement("label"); l.className = "it" + (drm ? " drm" : "");
  const c = document.createElement("input"); c.type = "checkbox"; c.disabled = !!drm; Object.assign(c.dataset, data || {});
  const s = document.createElement("span"); s.textContent = text; l.append(c, s);
  if (tag) { const g = document.createElement("span"); g.className = "tag " + (tagCls || ""); g.textContent = tag; l.append(g); }
  list.appendChild(l); c.onchange = onTrackChange; return c;
}
function sec(t) { const d = document.createElement("div"); d.className = "sec"; d.textContent = t; list.appendChild(d); }
function line(t, cls) { const d = document.createElement("div"); d.className = cls; d.textContent = t; list.appendChild(d); }

function renderTracks() {
  list.replaceChildren(); pageRows = []; vidRows = []; audRows = [];
  $("surbtn").hidden = true;
  if (!L || L.state !== "ready") { line(L && L.state === "checking" ? "Looking up this link…" : "Paste a link and its tracks show up here.", "empty-list"); updateCount(); return; }
  if (L.playlist) {
    if (L.entries.length && L.entries.length <= MAXROWS) {
      sec(steamMatch(urlIn.value) ? "VIDEOS" : "PLAYLIST VIDEOS");
      L.entries.forEach(e => pageRows.push(mkRow(e.title, e.dur || "", "", false, { i: e.i })));
      pageRows.forEach(c => c.checked = true);
    } else line(`${L.n} videos. Turn on "Download whole playlist", or pick videos on the Playlists page.`, "empty-list");
  } else {
    if (L.vids.length) {
      sec("VIDEO · optional, replaces the quality chips");
      L.vids.forEach(v => {
        const text = [hq(v), v.codec, v.tbr ? v.tbr + " kbps" : "", v.audio ? "with audio" : "", v.ext].filter(Boolean).join(" · ");
        vidRows.push(mkRow(text, v.drm ? "DRM protected" : (v.premium ? "Premium" : (v.hdr || "")), v.hdr ? "hdr" : "", v.drm, { id: v.id, audio: v.audio ? "1" : "" }));
      });
    }
    if (L.auds.length) {
      sec("AUDIO");
      L.auds.forEach(a => {
        const text = [a.lang, a.codec, a.tbr ? a.tbr + " kbps" : "", a.ext].filter(Boolean).join(" · ");
        const cls = a.rank >= 4 ? "atmos" : a.rank >= 1 ? "sur" : "";
        audRows.push(mkRow(text, a.drm ? "DRM protected" : (a.layout || ""), cls, a.drm, { id: a.id, lang: a.lang || "", rank: a.rank || 0 }));
      });
      line("Tick nothing and the best audio is picked for you. Tick several to merge them into one file.", "hintline");
      $("surbtn").hidden = !L.auds.some(a => a.rank >= 2 && !a.drm);
    }
    if (!L.vids.length && !L.auds.length) line("No separate tracks were reported for this link.", "empty-list");
    if (!S.ffmpeg && (L.vids.length || L.auds.length)) line("Merging tracks needs ffmpeg. Without it only single-file formats work.", "note");
  }
  updateCount();
}
function updateCount() {
  if (!L || L.state !== "ready") { count.textContent = ""; return; }
  if (pageRows.length) { count.textContent = `${pageRows.length} videos (${pageRows.filter(r => r.checked).length} selected)`; return; }
  const a = audRows.filter(r => r.checked).length, v = vidRows.filter(r => r.checked).length;
  count.textContent = (vidRows.length || audRows.length) ? `${vidRows.length} video · ${audRows.length} audio` + (a + v ? ` · ${a + v} selected` : "") : "";
}
function onTrackChange() {
  if (pageRows.length) setSwitch(elist, pageRows.every(c => c.checked));
  updateCount(); if (!metapop.hidden) renderMeta();
}
$("surbtn").onclick = () => { audRows.forEach(c => { if (!c.disabled && +c.dataset.rank >= 2) c.checked = true; }); onTrackChange(); };

function setTracks(o) {
  tbody.classList.toggle("closed", !o); tbody.toggleAttribute("inert", !o);
  tog.setAttribute("aria-expanded", o); tog.setAttribute("aria-label", o ? "Hide tracks" : "Show tracks");
}
tog.onclick = () => setTracks(tog.getAttribute("aria-expanded") !== "true");

function renderAll() { renderStrip(); renderTracks(); if (!metapop.hidden) renderMeta(); }

function syncList() {
  const u = urlIn.value, steam = steamMatch(u), isList = isListUrl(u);
  if (isList && !wasList) setSwitch(elist, !!steam || (/\/playlist(\?|\/|$)/i.test(u) && !/[?&]v=/i.test(u)));
  elist.hidden = !isList; wasList = isList;
  llabel.textContent = steam ? "Download all trailers" : "Download whole playlist";
}
function checkLink() {
  clearTimeout(debounce);
  const url = urlIn.value.trim();
  if (!url) { rid++; L = null; renderAll(); return; }
  if (!looksLikeUrl(url)) return;
  const my = ++rid;
  L = { state: "checking", title: url, sub: "Looking up this link…" };
  renderAll();
  call("check_link", url, isOn(elist) && isListUrl(url), my);
}
urlIn.addEventListener("input", () => { syncList(); clearTimeout(debounce); debounce = setTimeout(checkLink, 650); });
addEventListener("paste", e => {
  if (typing(e) || currentView) return;
  const t = ((e.clipboardData || window.clipboardData).getData("text") || "").trim();
  if (t) { urlIn.value = t; urlIn.focus(); urlIn.dispatchEvent(new Event("input", { bubbles: true })); }
});
EV.link = p => {
  if (p.rid !== rid) return;
  L = p;
  if (p.state === "ready" && p.playlist && !isOn(elist)) setSwitch(elist, true);
  renderAll();
};
EV.thumb = p => { if (p.rid !== rid || !L) return; L.thumb = p.data; renderStrip(); };

bindSwitch(elist, false, on => {
  if (pageRows.length) { pageRows.forEach((c, i) => c.checked = on || i === 0); onTrackChange(); }
  else if (urlIn.value.trim() && looksLikeUrl(urlIn.value.trim())) checkLink();   // single video <-> whole playlist
});
function setAudioOnly(on) {
  AO = on;
  ["conts", "codecs", "chips"].forEach(id => $(id).classList.toggle("off", on));
  $("dlbtn").lastChild.textContent = on ? "Download audio" : "Download";
}
bindSwitch(eaudio, false, on => { setAudioOnly(on); setFmt("audio_only", on); });
bindSwitch(esubs, false, on => saveSettings({ subs: on }));

/* ---------- metadata popover ---------- */
const metabtn = $("metabtn"), metapop = $("metapop");
const nf = n => n.toLocaleString("en-US");
function renderMeta() {
  const rows = [];
  if (!L || L.state !== "ready") rows.push(["h", "NO LINK YET"], ["Paste a link", "to see its details"]);
  else if (L.playlist) rows.push(["h", "PLAYLIST"], ["Title", L.title], ["Videos", String(L.n)], ["Selected", String(pageRows.filter(r => r.checked).length || "-")]);
  else {
    const vids = L.vids.filter(v => !v.drm);
    const best = vids.reduce((a, b) => (b.h > a.h || (b.h === a.h && b.tbr > a.tbr)) ? b : a, vids[0] || null);
    const sel = audRows.filter(r => r.checked).map(r => L.auds.find(a => a.id === r.dataset.id)).filter(Boolean);
    const uniq = a => [...new Set(a.filter(Boolean))];
    rows.push(["h", "SOURCE"], ["Duration", L.dur || "-"], ["Channel", L.uploader || "-"],
      ["Best video", best ? hq(best) + (best.codec ? " · " + best.codec : "") + (best.hdr ? " · " + best.hdr : "") : "-"],
      ["Video bitrate (best)", best && best.tbr ? nf(best.tbr) + " kbps" : "-"],
      ["Video codecs", uniq(vids.map(v => v.codec)).join(", ") || "-"],
      ["Audio tracks detected", String(L.auds.length)], ["s"],
      ["h", sel.length ? "SELECTED AUDIO" : "AUDIO (automatic)"]);
    const shown = sel.length ? sel : L.auds.filter(a => !a.drm).slice(0, 1);
    rows.push(["Audio bitrate", shown.length ? (shown.reduce((n, a) => n + (a.tbr || 0), 0) ? nf(shown.reduce((n, a) => n + (a.tbr || 0), 0)) + " kbps" + (shown.length > 1 ? " (total)" : "") : "-") : "-"],
      ["Audio codec", uniq(shown.map(a => a.codec)).join(", ") || "-"],
      ["Channels", uniq(shown.map(a => a.layout || "Stereo")).join(", ") || "-"],
      ["Language", uniq(shown.map(a => a.lang)).join(", ") || "-"]);
  }
  rows.push(["s"], ["h", "OUTPUT"], ["Format", describeFmt()]);
  metapop.replaceChildren();
  rows.forEach(([k, v]) => {
    if (k === "s") { const d = document.createElement("div"); d.className = "sep"; metapop.append(d); return; }
    if (k === "h") { const d = document.createElement("div"); d.className = "mh"; d.textContent = v; metapop.append(d); return; }
    const dt = document.createElement("dt"), dd = document.createElement("dd"); dt.textContent = k; dd.textContent = v; metapop.append(dt, dd);
  });
}
function setMeta(o) { if (o) renderMeta(); metapop.hidden = !o; metabtn.setAttribute("aria-expanded", o); }
metabtn.onclick = e => { e.stopPropagation(); setMeta(metapop.hidden); };
metapop.onclick = e => e.stopPropagation();
addEventListener("click", e => { if (!e.target.closest(".tbody")) setMeta(false); });   // ticking tracks keeps it open so you see the numbers change
addEventListener("keydown", e => { if (e.key === "Escape") setMeta(false); });

/* =====================================================================
   DOWNLOAD QUEUE
   "Add to queue" remembers the current choices; Download starts everything queued.
   ===================================================================== */
const queue = $("queue"), qempty = $("qempty"), qcount = $("qcount"), qclear = $("qclear");
const items = [], byId = {};
let seq = 0;
const newId = () => "j" + Date.now().toString(36) + (++seq);
const ACTIVE = ["running", "pausing", "waiting", "cancelling"];

function describeFmt() {
  const f = S.settings.fmt;
  return AO ? ["Audio only", f.acodec !== "Auto" ? f.acodec : "best quality"].join(" · ")
            : [f.container, f.vcodec !== "Auto" && f.vcodec, f.acodec !== "Auto" && f.acodec, f.quality].filter(Boolean).join(" · ");
}
function setCount() {
  const n = s => items.filter(i => i.state === s).length;
  const run = ACTIVE.filter(s => s !== "waiting").reduce((a, s) => a + n(s), 0), wait = n("waiting");
  qcount.textContent = [n("queued") && `${n("queued")} queued`, run && `${run} running`, wait && `${wait} waiting`, n("paused") && `${n("paused")} paused`, n("error") && `${n("error")} failed`].filter(Boolean).join(" · ") || "Nothing running";
  qempty.hidden = queue.querySelector(".qi") !== null;
  qclear.hidden = !items.some(i => ["done", "cancelled", "error"].includes(i.state));
}
qclear.onclick = () => {
  for (let k = items.length - 1; k >= 0; k--) if (["done", "cancelled", "error"].includes(items[k].state)) { delete byId[items[k].id]; items[k].el.remove(); items.splice(k, 1); }
  setCount();
};

function specFor(t) {
  const f = S.settings.fmt;
  const vids = t.exact ? vidRows.filter(r => r.checked) : [], auds = t.exact ? audRows.filter(r => r.checked) : [];
  const langs = {}; auds.forEach(r => langs[r.dataset.id] = r.dataset.lang);
  return {
    kind: AO ? "audio" : "video", url: t.url, title: t.title, folder: $("dir").value.trim(),
    container: f.container, vcodec: f.vcodec, acodec: f.acodec, quality: f.quality, audio_only: AO,
    playlist: !!t.playlist, playlist_items: t.items || null,
    video_ids: vids.map(r => r.dataset.id), audio_ids: auds.map(r => r.dataset.id), audio_langs: langs,
    video_has_audio: vids.some(r => r.dataset.audio === "1"), thumb_url: (L && L.thumb_url) || "",
  };
}
// what a click on Add / Download acts on
function targets() {
  const url = urlIn.value.trim();
  if (!url) return [];
  if (L && L.state === "ready" && L.playlist) {
    if (pageRows.length) {
      return pageRows.filter(c => c.checked).map(c => {
        const e = L.entries.find(x => x.i === +c.dataset.i);
        return e.url ? { url: e.url, title: `${L.title} — ${e.title}` } : { url, playlist: true, items: String(e.i), title: `${L.title} — ${e.title}` };
      }).map(t => ({ ...t, thumb: L.thumb }));
    }
    return [{ url, title: L.title, playlist: true, items: isOn(elist) ? null : "1", thumb: L.thumb }];
  }
  return [{ url, title: (L && L.state === "ready" ? L.title : url), exact: true, thumb: L && L.thumb }];
}

function buildItem(spec, state, thumb) {
  const el = document.createElement("div"); el.className = "qi " + state;
  const th = document.createElement("div"); th.className = "th"; th.setAttribute("aria-hidden", "true");
  if (thumb) th.style.backgroundImage = `url("${thumb}")`;
  const n = document.createElement("div"); n.className = "n"; n.textContent = spec.kind === "thumb" ? "Thumbnail · " + spec.title : spec.title; n.title = spec.title;
  const d = document.createElement("div"); d.className = "d";
  d.textContent = spec.kind === "thumb" ? "Picture" : (spec.audio_only ? ["Audio only", spec.acodec !== "Auto" && spec.acodec].filter(Boolean).join(" · ") : [spec.container, spec.vcodec !== "Auto" && spec.vcodec, spec.acodec !== "Auto" && spec.acodec, spec.quality].filter(Boolean).join(" · ")) + (spec.audio_ids.length ? ` · ${spec.audio_ids.length} audio` : "") + (spec.playlist && !spec.playlist_items ? " · whole playlist" : "");
  const x = document.createElement("button"); x.type = "button"; x.className = "x"; x.textContent = "✕"; x.setAttribute("aria-label", "Remove from queue");
  const pz = document.createElement("button"); pz.type = "button"; pz.className = "pz"; pz.hidden = true; pz.textContent = "❚❚"; pz.setAttribute("aria-label", "Pause"); pz.title = "Pause";
  const pb = document.createElement("div"); pb.className = "pb"; const bar = document.createElement("i"); pb.append(bar);
  const st = document.createElement("div"); st.className = "st";
  el.append(th, n, pz, x, d, pb, st); queue.prepend(el);
  const it = { id: newId(), spec, el, st, bar, x, pz, state, pct: 0, path: "" };
  byId[it.id] = it; items.push(it);
  pz.onclick = () => {
    if (it.state === "running" || it.state === "waiting") { it.state = "pausing"; st.textContent = "Pausing…"; call("pause", it.id); }
    else if (it.state === "paused") { it.state = "running"; el.classList.remove("paused"); setPz(it, "❚❚", "Pause"); st.textContent = "Resuming…"; call("resume", it.id); setCount(); }
    else if (it.state === "done" && it.path) call("show_file", it.path);
  };
  x.onclick = () => {
    if (it.state === "queued") { el.remove(); items.splice(items.indexOf(it), 1); delete byId[it.id]; }
    else if (ACTIVE.includes(it.state) || it.state === "paused") {
      if (spec.kind === "thumb") { it.state = "cancelled"; el.classList.add("cancelled"); st.textContent = "Cancelled"; x.remove(); pz.remove(); }
      else { it.state = "cancelling"; st.textContent = "Cancelling…"; call("cancel", it.id); }
    }
    setCount();
  };
  return it;
}
function setPz(it, glyph, label) { it.pz.textContent = glyph; it.pz.setAttribute("aria-label", label); it.pz.title = label; }
function startItem(it) {
  it.state = "running"; it.el.classList.remove("queued"); it.pz.hidden = it.spec.kind === "thumb"; it.st.textContent = "Starting…"; setCount();
  call("start", it.id, it.spec).then(ok => { if (ok === false && it.state === "running") { /* the engine sends the reason as an event */ } });
}
function addHistory(it) {
  const s = it.spec; if (s.kind === "thumb") return;
  const kind = s.audio_only ? "Audio" : (s.playlist && !s.playlist_items ? "Playlists" : "Videos");
  const desc = s.audio_only ? ["Audio", s.acodec !== "Auto" && s.acodec].filter(Boolean).join(" · ") : [s.container, s.quality].join(" · ");
  S.lists.history[kind].unshift({ t: s.title, d: desc, ts: Date.now(), url: s.url, path: it.path });
  S.lists.history[kind].length = Math.min(S.lists.history[kind].length, 200);
  saveLists(); if (currentView === "history") drawHist();
}
EV.job = p => {
  const it = byId[p.id]; if (!it) return;
  const bar = it.bar;
  switch (p.state) {
    case "waiting":
      if (it.state === "pausing") break;
      it.state = "waiting"; it.st.textContent = p.text || "Waiting…"; break;
    case "running": {
      if (it.state === "pausing" || it.state === "cancelling") break;
      if (it.state !== "running") { it.state = "running"; it.el.classList.remove("paused", "queued"); }
      if (p.pct != null) { it.pct = p.pct; bar.style.width = p.pct + "%"; }
      bar.classList.toggle("busy", !!p.busy);
      const bits = [p.busy ? "" : Math.round(it.pct) + "%", mbs(p.speed), p.eta != null ? mmss(p.eta) + " left" : ""].filter(Boolean);
      it.st.textContent = p.busy ? p.text : ((p.text || "") + bits.join(" · ")) || "Starting…";
      break;
    }
    case "paused":
      it.state = "paused"; it.el.classList.add("paused"); setPz(it, "▶", "Resume"); it.pz.hidden = false;
      it.st.textContent = p.text || `Paused at ${Math.round(it.pct)}%`; break;
    case "done":
      it.state = "done"; it.path = p.path || ""; bar.classList.remove("busy"); bar.style.width = "100%";
      it.el.classList.remove("paused"); it.el.classList.add("done"); it.st.textContent = "✓ Done";
      it.x.remove(); if (it.path) { it.pz.hidden = false; it.pz.className = "pz open"; it.pz.textContent = "↗"; it.pz.title = "Show in folder"; it.pz.setAttribute("aria-label", "Show in folder"); } else it.pz.remove();
      addHistory(it);
      if (S.settings.notify) toast("Finished: " + it.spec.title, "ok");
      break;
    case "error":
      it.state = "error"; it.el.classList.remove("paused"); it.el.classList.add("err"); bar.classList.remove("busy");
      it.st.textContent = "✕ " + (p.text || "Failed"); it.pz.remove(); it.x.textContent = "✕"; it.x.onclick = () => { it.el.remove(); items.splice(items.indexOf(it), 1); delete byId[it.id]; setCount(); };
      toast(p.text || "A download failed", "err"); break;
    case "cancelled":
      it.state = "cancelled"; it.el.classList.remove("paused"); it.el.classList.add("cancelled"); bar.classList.remove("busy");
      it.st.textContent = "Cancelled"; it.x.remove(); it.pz.remove(); break;
  }
  setCount();
};

const qbtn = $("qbtn");
qbtn.onclick = () => {
  const ts = targets();
  if (!ts.length) { if (!urlIn.value.trim()) { toast("Paste a link first.", "warn"); urlIn.focus(); } else setTracks(true); return; }
  if (!checkBlock()) return;
  ts.slice().reverse().forEach(t => { const it = buildItem(specFor(t), "queued", t.thumb); it.st.textContent = "Queued · starts when you press Download"; });
  setCount();
  const icon = qbtn.querySelector("path");
  icon.setAttribute("d", "M5 12.5l4.5 4.5L19 7.5"); qbtn.title = "Added";
  clearTimeout(qbtn._t); qbtn._t = setTimeout(() => { icon.setAttribute("d", "M12 5v14M5 12h14"); qbtn.title = "Add to queue"; }, 1200);
};
function checkBlock() {
  // several tracks are merged by ffmpeg, so without it only a single pick works
  const n = vidRows.filter(r => r.checked).length + audRows.filter(r => r.checked).length;
  if (!S.ffmpeg && n > 1) { toast("Merging tracks needs ffmpeg. Pick a single track or install ffmpeg.", "warn"); return false; }
  return true;
}
$("dlbtn").onclick = () => {
  const waiting = items.filter(i => i.state === "queued").reverse();   // oldest first
  if (waiting.length) { waiting.forEach(startItem); return; }
  const ts = targets();
  if (!ts.length) {
    if (!urlIn.value.trim()) { toast("Paste a link first.", "warn"); urlIn.focus(); }
    else { toast("Tick at least one video in Tracks.", "warn"); setTracks(true); }
    return;
  }
  if (!checkBlock()) return;
  ts.slice().reverse().forEach(t => startItem(buildItem(specFor(t), "running", t.thumb)));
};
// thumbnail download: runs straight away as its own item in the queue
$("tbtn").onclick = () => {
  if (!L || L.state !== "ready" || !L.thumb_url) { toast("No thumbnail yet. Paste a link first.", "warn"); return; }
  const it = buildItem({ kind: "thumb", title: L.title, url: urlIn.value.trim(), folder: $("dir").value.trim(), thumb_url: L.thumb_url, audio_ids: [] }, "queued", L.thumb);
  startItem(it);
};

/* save-to folder */
$("browse").onclick = async () => {
  const d = await call("pick_folder", $("dir").value.trim());
  if (d) { $("dir").value = d; saveSettings({ folder: d }); $("set-dir").textContent = d; }
};
$("dir").addEventListener("change", () => { saveSettings({ folder: $("dir").value.trim() }); $("set-dir").textContent = $("dir").value.trim(); });

/* ffmpeg status line */
function setFfmpeg(ok) {
  S.ffmpeg = ok; $("ffs").classList.toggle("err", !ok);
  $("fft").textContent = ok ? "ffmpeg ready · MP3 and HD enabled" : "ffmpeg not found · MP3 and HD disabled";
  $("ab-ff").textContent = ok ? "Found. MP3, HD merging and the Converter are available" : "Not found. Put ffmpeg.exe next to the app (or install ffmpeg) for MP3, HD and the Converter";
}

/* =====================================================================
   PLAYLISTS PAGE
   ===================================================================== */
let PL = null, PLrid = 0;
function drawPlh() {
  const l = $("pl-hist"); l.innerHTML = "";
  const rows = S.lists.plhist;
  if (!rows.length) { l.innerHTML = '<div class="vempty">No recent playlists yet. Ones you load show up here.</div>'; return; }
  rows.forEach((r, i) => {
    const row = item(r.t, `${r.u} · ${r.n} videos · ${when(r.ts)}`, []);
    row.classList.add("pick"); row.title = "Click to load this playlist";
    row.onclick = () => { $("pl-url").value = r.u; $("pl-load").click(); };
    const x = document.createElement("button"); x.type = "button"; x.className = "xbtn"; x.setAttribute("aria-label", "Remove " + r.t); x.title = "Remove"; x.innerHTML = XSVG;
    x.onclick = e => { e.stopPropagation(); rows.splice(i, 1); saveLists(); drawPlh(); };
    row.append(x); l.append(row);
  });
}
$("plh-clear").onclick = () => { S.lists.plhist = []; saveLists(); drawPlh(); };
function plCount() {
  const n = document.querySelectorAll("#pl-list input:checked").length, t = PL ? PL.entries.length : 0;
  $("pl-count").textContent = n + " of " + t + " selected"; $("pl-all").textContent = n === t ? "Select none" : "Select all";
}
function renderPl(msg) {
  const l = $("pl-list"); l.innerHTML = "";
  if (!PL) { l.innerHTML = `<div class="vempty">${esc(msg || "No playlist loaded yet. Paste a link above and press Download.")}</div>`; $("pl-actions").hidden = true; return; }
  PL.entries.forEach((e, i) => {
    const lb = document.createElement("label"); lb.className = "li"; lb.style.cursor = "pointer";
    lb.innerHTML = `<input type="checkbox" checked data-i="${i}"><div class="lt"><b>${esc(e.title)}</b><span>Video ${e.i}${e.dur ? " · " + esc(e.dur) : ""}</span></div>`;
    lb.querySelector("input").onchange = plCount; l.append(lb);
  });
  $("pl-actions").hidden = false; plCount();
}
$("pl-load").onclick = () => {
  const u = $("pl-url").value.trim();
  if (!u) { $("pl-url").focus(); return; }
  PL = null; renderPl("Loading the playlist…"); $("pl-actions").hidden = true;
  call("load_playlist", u, ++PLrid);
};
$("pl-url").onkeydown = e => { if (e.key === "Enter") $("pl-load").click(); };
EV.playlist = p => {
  if (p.rid !== PLrid) return;
  if (p.state === "error") { PL = null; renderPl("Couldn't load that playlist: " + p.error); return; }
  const u = $("pl-url").value.trim();
  PL = { url: u, title: p.title, entries: p.entries };
  S.lists.plhist = S.lists.plhist.filter(r => r.u !== u);
  S.lists.plhist.unshift({ t: p.title, u, n: p.entries.length, ts: Date.now() }); S.lists.plhist.length = Math.min(S.lists.plhist.length, 30);
  saveLists(); drawPlh(); renderPl();
};
$("pl-all").onclick = () => { const boxes = [...document.querySelectorAll("#pl-list input")]; const all = boxes.every(b => b.checked); boxes.forEach(b => b.checked = !all); plCount(); };
$("pl-send").onclick = () => {
  if (!PL) return;
  const picked = [...document.querySelectorAll("#pl-list input:checked")].map(b => PL.entries[+b.dataset.i]);
  if (!picked.length) { toast("Tick at least one video.", "warn"); return; }
  picked.slice().reverse().forEach(e => {
    const t = e.url ? { url: e.url, title: e.title } : { url: PL.url, playlist: true, items: String(e.i), title: e.title };
    startItem(buildItem(specFor(t), "running", null));
  });
  toast(`Added ${picked.length} video${picked.length > 1 ? "s" : ""} to the downloads.`, "ok");
  toDownload();
};

/* =====================================================================
   CONVERTER PAGE
   ===================================================================== */
const cvFile = $("cv-file");
let cvCur = null, cvSrc = null, cvBusy = false;
function cvSet(o) {
  cvCur = o || null; cvSrc = null;
  $("cv-dt").textContent = o ? o.name : "Drop a file here or";
  $("cv-pick").textContent = o ? "change" : "choose one";
  setCvStatus("", ""); if (!$("cv-prev").hidden) cvRender();
}
$("cv-pick").onclick = async () => {
  if (DEMO) { cvFile.click(); return; }
  const r = await call("pick_file"); if (r) cvSet(r);
};
cvFile.onchange = () => { const f = cvFile.files[0]; if (f) cvSet({ name: f.name, size: f.size, file: f }); };
const drop = $("cv-drop");
drop.ondragover = e => { e.preventDefault(); drop.style.borderColor = "#fff"; };
drop.ondragleave = () => drop.style.borderColor = "";
drop.ondrop = async e => {
  e.preventDefault(); drop.style.borderColor = "";
  const f = e.dataTransfer.files[0]; if (!f) return;
  if (DEMO) { cvSet({ name: f.name, size: f.size, file: f }); return; }
  toast("Reading " + f.name + "…", "info");
  try {
    const r = await fetch("/upload?name=" + encodeURIComponent(f.name), { method: "POST", headers: { "X-Token": window.__FLOW__ }, body: f });
    const o = await r.json(); if (o) cvSet(o); else toast("Couldn't read that file.", "warn");
  } catch (err) { toast("Couldn't read that file.", "warn"); }
};
EV.dropfile = p => {
  if (!p) return;
  if (currentView === "converter") cvSet(p); else toast("Open the Converter page, then drop the file there.", "info");
};
addEventListener("dragover", e => e.preventDefault());   // never let a stray drop navigate away from the app
addEventListener("drop", e => e.preventDefault());
const segCvFmt = makeSeg($("cv-fmt"), ["MP4", "MKV", "WebM", "MP3"], 0);
const segCvQ = makeSeg($("cv-q"), ["Best", "High", "Medium", "Small", "Custom"], 0);
function setCvStatus(kind, text, path) {
  const b = $("cv-status"); b.hidden = !text; b.textContent = text || ""; b.className = "pill " + kind; b._path = path || "";
  b.title = path ? "Show the file" : "";
}
$("cv-status").onclick = () => { const p = $("cv-status")._path; if (p) call("show_file", p); };
$("cv-go").onclick = () => {
  const b = $("cv-go");
  if (cvBusy) { call("conv_cancel"); return; }
  if (!cvCur) { b.textContent = "Choose a file first"; clearTimeout(b._t); b._t = setTimeout(() => b.textContent = "Convert", 1800); return; }
  if (!cvCur.path && !DEMO) { toast("Couldn't read that file's location. Choose it again.", "warn"); return; }
  call("convert", { path: cvCur.path || "", fmt: segCvFmt.value(), quality: segCvQ.value(), custom: +$("cv-slide").value });
};
EV.conv = p => {
  const b = $("cv-go");
  if (p.state === "running") { cvBusy = true; b.textContent = "Cancel"; setCvStatus("", "Converting… " + (p.text || ""), ""); }
  else {
    cvBusy = false; b.textContent = "Convert";
    if (p.state === "done") { setCvStatus("ok", "✓ " + p.text, p.path); toast("Converted: " + (p.text || ""), "ok"); }
    else setCvStatus(p.state === "error" ? "err" : "", p.text || "", "");
    if (p.state === "error") toast(p.text, "err");
  }
};

// quality preview: shows roughly how the picture looks at each quality
const Q = { Best: { f: 1, j: 1, pct: 100, kbps: 320 }, High: { f: .75, j: .85, pct: 60, kbps: 192 }, Medium: { f: .5, j: .55, pct: 35, kbps: 128 }, Small: { f: .3, j: .3, pct: 18, kbps: 64 } };
const W = 640, H = 360;
function customQ() {
  const t = $("cv-slide").value / 100;
  return { f: .2 + .8 * t, j: .15 + .85 * t, pct: Math.round(5 + 95 * t * t), kbps: Math.round((32 + 288 * t) / 8) * 8 };
}
function sampleFrame() {
  const c = document.createElement("canvas"); c.width = W; c.height = H; const g = c.getContext("2d");
  const sky = g.createLinearGradient(0, 0, 0, H); sky.addColorStop(0, "#1b2a6b"); sky.addColorStop(.6, "#e0764a"); sky.addColorStop(1, "#f6c667");
  g.fillStyle = sky; g.fillRect(0, 0, W, H);
  g.fillStyle = "#fff6d0"; g.beginPath(); g.arc(470, 150, 46, 0, 7); g.fill();
  g.fillStyle = "#1a1d33"; g.beginPath(); g.moveTo(0, H); g.lineTo(0, 250); g.quadraticCurveTo(160, 170, 320, 250); g.quadraticCurveTo(480, 180, W, 240); g.lineTo(W, H); g.fill();
  g.strokeStyle = "rgba(255,255,255,.55)"; g.lineWidth = 1;
  for (let x = 0; x <= W; x += 16) { g.beginPath(); g.moveTo(x, 270); g.lineTo(x, H); g.stroke(); }
  for (let y = 270; y <= H; y += 12) { g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke(); }
  g.fillStyle = "#fff"; g.font = "600 26px sans-serif"; g.fillText("Sample frame", 24, 52);
  g.font = "13px sans-serif"; g.fillText("Fine detail like this text and lines gets soft at lower quality", 24, 76);
  return c;
}
function fitFrame(src, sw, sh) {
  const c = document.createElement("canvas"); c.width = W; c.height = H; const g = c.getContext("2d");
  g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
  const r = Math.max(W / sw, H / sh); g.drawImage(src, (W - sw * r) / 2, (H - sh * r) / 2, sw * r, sh * r);
  return c;
}
function loadSource() {
  return new Promise(res => {
    if (cvSrc) return res(cvSrc);
    const o = cvCur;
    if (!o) return res(cvSrc = sampleFrame());
    if (o.frame) { const im = new Image(); im.onload = () => res(cvSrc = fitFrame(im, im.width, im.height)); im.onerror = () => res(cvSrc = "audio"); im.src = o.frame; return; }
    const f = o.file;
    if (!f) return res(cvSrc = o.path ? "audio" : sampleFrame());
    const url = URL.createObjectURL(f);
    if (f.type.startsWith("image/")) { const im = new Image(); im.onload = () => { res(cvSrc = fitFrame(im, im.width, im.height)); URL.revokeObjectURL(url); }; im.onerror = () => res(cvSrc = sampleFrame()); im.src = url; }
    else if (f.type.startsWith("video/")) { const v = document.createElement("video"); v.muted = true; v.preload = "metadata"; v.onloadedmetadata = () => { v.currentTime = Math.min(1, (v.duration || 2) / 2); }; v.onseeked = () => { res(cvSrc = fitFrame(v, v.videoWidth, v.videoHeight)); URL.revokeObjectURL(url); }; v.onerror = () => res(cvSrc = sampleFrame()); v.src = url; }
    else res(cvSrc = "audio");
  });
}
const mb = n => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
async function cvRender() {
  const fmt = segCvFmt.value(), q = segCvQ.value(), o = q === "Custom" ? customQ() : Q[q];
  const prev = $("cv-prev"), inf = $("cv-info");
  prev.querySelectorAll(".cvaudio").forEach(n => n.remove());
  const src = await loadSource();
  const audioOnly = fmt === "MP3" || src === "audio";
  prev.querySelectorAll("figure").forEach(f => f.hidden = audioOnly);
  if (audioOnly) {
    const d = document.createElement("div"); d.className = "cvaudio";
    d.textContent = fmt === "MP3" ? "MP3 is audio only, so there's no picture. " + q + " quality means about " + o.kbps + " kbps." : "This file has no picture to show.";
    prev.insertBefore(d, inf);
    inf.textContent = cvCur ? "Estimated size: about " + o.pct + "% of the original (" + mb(cvCur.size * o.pct / 100) + ")." : "";
    return;
  }
  const a = $("cv-a"); a.width = W; a.height = H; a.getContext("2d").drawImage(src, 0, 0);
  const t = document.createElement("canvas"); t.width = Math.round(W * o.f); t.height = Math.round(H * o.f);
  t.getContext("2d").drawImage(src, 0, 0, t.width, t.height);
  $("cv-b").src = t.toDataURL("image/jpeg", o.j);
  $("cv-bc").textContent = "After conversion · " + fmt + " · " + q;
  inf.textContent = "Rough preview of the picture at this quality. " + (cvCur ? "Estimated size: about " + o.pct + "% of the original (" + mb(cvCur.size * o.pct / 100) + ")." : "Estimated size: about " + o.pct + "% of the original.");
}
$("cv-prev-btn").onclick = () => {
  const prev = $("cv-prev"), open = prev.hidden;
  prev.hidden = !open; $("cv-prev-btn").setAttribute("aria-expanded", open);
  if (open) cvRender();
};
["cv-fmt", "cv-q"].forEach(id => $(id).addEventListener("click", () => {
  $("cv-cust").hidden = segCvQ.value() !== "Custom";
  if (!$("cv-prev").hidden) cvRender();
}));
$("cv-slide").oninput = () => { $("cv-sv").textContent = $("cv-slide").value + "%"; if (!$("cv-prev").hidden) cvRender(); };

/* =====================================================================
   HISTORY, SAVED LINKS, LOGS
   ===================================================================== */
const segHi = makeSeg($("hi-tabs"), ["Videos", "Audio", "Playlists"], 0);
const NONE = { Videos: "No video downloads yet.", Audio: "No audio downloads yet.", Playlists: "No playlist downloads yet." };
function drawHist() {
  const tab = segHi.value(), l = $("hi-list"), rows = S.lists.history[tab] || [];
  l.innerHTML = ""; $("hi-clear").textContent = "Clear " + tab.toLowerCase(); $("hi-clear").hidden = !rows.length;
  if (!rows.length) { l.innerHTML = '<div class="vempty">' + NONE[tab] + ' Finished downloads show up here.</div>'; return; }
  rows.forEach((r, i) => {
    const row = item(r.t, [r.d, when(r.ts)].filter(Boolean).join(" · "), []);
    const name = row.querySelector("b");
    if (r.path) {
      name.className = "open"; name.title = "Show in folder"; name.tabIndex = 0; name.setAttribute("role", "button");
      name.onclick = () => call("show_file", r.path);
      name.onkeydown = e => { if (e.key === "Enter") name.onclick(); };
    }
    row.append(iconBtn(DLSVG, "Download again", () => toDownload(r.url)),
               iconBtn(XSVG, "Remove", () => { rows.splice(i, 1); saveLists(); drawHist(); }));
    l.append(row);
  });
}
$("hi-tabs").addEventListener("click", drawHist);
$("hi-clear").onclick = () => { S.lists.history[segHi.value()] = []; saveLists(); drawHist(); };

function drawSaved() {
  const l = $("sv-list"); l.innerHTML = "";
  if (!S.lists.saved.length) { l.innerHTML = '<div class="vempty">No saved links yet.</div>'; return; }
  S.lists.saved.forEach((u, i) => {
    const row = item(u, "Saved link", []);
    row.append(iconBtn(DLSVG, "Download", () => toDownload(u)),
               iconBtn(XSVG, "Delete", () => { S.lists.saved.splice(i, 1); saveLists(); drawSaved(); }));
    l.append(row);
  });
}
$("sv-add").onclick = () => {
  const v = $("sv-url").value.trim(); if (!v) { $("sv-url").focus(); return; }
  S.lists.saved = S.lists.saved.filter(x => x !== v); S.lists.saved.unshift(v); $("sv-url").value = ""; saveLists(); drawSaved();
};
$("sv-url").onkeydown = e => { if (e.key === "Enter") $("sv-add").click(); };

const segLg = makeSeg($("lg-tabs"), ["All", "Info", "Warnings", "Errors"], 0);
const LV = { Info: "INFO", Warnings: "WARN", Errors: "ERROR" };
function drawLogs() {
  const f = LV[segLg.value()], box = $("lg-box");
  const rows = LOGS.filter(r => !f || r.l === f);
  box.innerHTML = rows.length ? rows.map(r => `<div class="${r.l}"><span class="t">${esc(r.t)}</span>  <span class="lv">${r.l}</span> ${esc(r.m)}</div>`).join("") : '<div class="INFO">Nothing here.</div>';
  box.scrollTop = box.scrollHeight;
}
EV.log = r => { LOGS.push(r); if (LOGS.length > 1500) LOGS.shift(); if (currentView === "logs") drawLogs(); };
$("lg-tabs").addEventListener("click", drawLogs);
$("lg-clear").onclick = () => { LOGS = []; call("clear_logs"); drawLogs(); };
$("lg-copy").onclick = () => { const b = $("lg-copy"); copyText(LOGS.map(r => `${r.t}  ${r.l}  ${r.m}`).join("\n"), () => { b.textContent = "Copied"; setTimeout(() => b.textContent = "Copy", 1200); }); };

/* =====================================================================
   KEYBOARD SHORTCUTS AND UNINSTALL
   ===================================================================== */
const ACTIONS = [
  ["download", "Download", "Enter", () => $("dlbtn").click()],
  ["fullscreen", "Fullscreen", "F", toggleFs],
  ["back", "Back", "Alt+ArrowLeft", () => $("nav-back").click()],
  ["forward", "Forward", "Alt+ArrowRight", () => $("nav-fwd").click()],
  ["settings", "Open Settings", "Ctrl+,", () => [...drawer.querySelectorAll("a")].pop().click()],
  ["folder", "Open download folder", "Ctrl+O", () => $("set-open").click()],
];
let recording = null;
const keyOf = id => { const k = (S.settings.keys || {})[id]; return k !== undefined ? k : ACTIONS.find(a => a[0] === id)[2]; };
function combo(e) {
  if (["Control", "Alt", "Shift", "Meta", "AltGraph"].includes(e.key)) return "";
  const k = e.key === " " ? "Space" : e.key.length === 1 ? e.key.toUpperCase() : e.key;
  return (e.ctrlKey ? "Ctrl+" : "") + (e.altKey ? "Alt+" : "") + (e.shiftKey ? "Shift+" : "") + k;
}
function drawKeys() {
  const box = $("keys"); box.innerHTML = "";
  ACTIONS.forEach(([id, label]) => {
    const row = document.createElement("div"); row.className = "row srow";
    const name = document.createElement("div"); name.textContent = label;
    const b = document.createElement("button"); b.type = "button"; b.className = "btn-s";
    b.textContent = recording === id ? "Press keys…" : keyOf(id).replace("Arrow", "") || "Not set";
    b.onclick = () => { recording = id; drawKeys(); };
    row.append(name, b); box.append(row);
  });
}
addEventListener("keydown", e => {
  if (recording) {                       // choosing a new shortcut
    e.preventDefault(); e.stopImmediatePropagation();
    const c = e.key === "Escape" ? null : e.key === "Backspace" ? "" : combo(e);
    if (c === "" && e.key !== "Backspace") return;                    // only Ctrl/Alt/Shift so far
    if (c === "Tab" || c === "F11") { toast("That key is reserved.", "warn"); return; }
    if (c !== null) {
      const keys = { ...(S.settings.keys || {}) };
      if (c) ACTIONS.forEach(a => { if (a[0] !== recording && keyOf(a[0]) === c) keys[a[0]] = ""; });   // one key, one action
      keys[recording] = c; saveSettings({ keys });
    }
    recording = null; drawKeys(); return;
  }
  const c = combo(e); if (!c || e.repeat) return;
  const act = ACTIONS.find(a => keyOf(a[0]) === c); if (!act) return;
  const plain = !e.ctrlKey && !e.altKey;
  if (plain && typing(e) && !(act[0] === "download" && e.target === urlIn && c === "Enter")) return;   // let people type
  if ((c === "Enter" || c === "Space") && /BUTTON|^A$/.test(e.target.tagName)) return;               // that key presses the button
  if (act[0] === "download" && currentView) return;                   // only on the Download page
  e.preventDefault(); act[3]();
}, true);
$("keys-reset").onclick = () => { recording = null; saveSettings({ keys: {} }); drawKeys(); };
document.addEventListener("click", e => { if (recording && !e.composedPath().includes($("keys"))) { recording = null; drawKeys(); } });
$("ab-uninstall").onclick = async () => { const r = await call("uninstall_app"); if (r && !r.ok) toast(r.text, "warn"); };

/* =====================================================================
   APP UPDATES
   ===================================================================== */
let upState = null;   // the newer version found, if any
async function checkUpdate(manual) {
  const b = $("ab-check"); b.disabled = true;
  if (manual) b.textContent = "Checking…";
  const r = await call("check_app_update");
  b.disabled = false;
  upState = r && r.state === "new" ? r : null;
  b.textContent = upState ? (r.installed ? "Update now" : "Get update") : "Check for updates";
  $("ab-up").textContent = upState ? "A new version is available" : "";
  if (manual && r && !upState) toast({ current: "You have the newest version.", off: "Update checks only work in the GitHub build.", error: r.text }[r.state], r.state === "current" ? "ok" : "warn");
}
$("ab-check").onclick = async () => {
  if (!upState) return checkUpdate(true);
  if (items.some(i => ACTIVE.includes(i.state)) && !confirm("Updating closes the app and stops your downloads. Continue?")) return;
  const b = $("ab-check"), label = b.textContent; b.disabled = true; b.textContent = "Downloading…";
  const r = await call("install_update");
  if (r) toast(r.text, r.ok ? "info" : "err");
  if (!r || !r.ok || !upState.installed) { b.disabled = false; b.textContent = label; }
};

/* =====================================================================
   SPEED TEST PAGE
   ===================================================================== */
let stBusy = false;
const stSpeed = v => v == null ? "-" : v + " Mbps (" + (v / 8).toFixed(1) + " MB/s)";
$("st-go").onclick = () => { call(stBusy ? "speed_cancel" : "speed_test"); };
EV.speed = p => {
  stBusy = p.state === "running";
  $("st-go").textContent = stBusy ? "Cancel" : "Start test";
  if (p.state === "running") {
    if (p.phase === "ping" && p.ping == null) ["st-down", "st-up", "st-ping"].forEach(id => $(id).textContent = "-");
    if (p.ping != null) $("st-ping").textContent = p.ping + " ms";
    if (p.mbps != null) $("st-" + p.phase).textContent = stSpeed(p.mbps);
    $("st-msg").textContent = ({ ping: "Checking ping…", down: "Testing download…", up: "Testing upload…" })[p.phase];
  } else if (p.state === "done") {
    $("st-down").textContent = stSpeed(p.down); $("st-up").textContent = stSpeed(p.up); $("st-ping").textContent = p.ping + " ms";
    $("st-msg").textContent = "Done.";
  } else $("st-msg").textContent = p.state === "error" ? p.text : "Cancelled.";
};

/* =====================================================================
   SETTINGS PAGE
   ===================================================================== */
const login = $("login"), brRow = $("br-row"), brStat = $("br-stat"), brSel = $("br-sel");
const CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const WARN = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 8v5M12 17h.01"/><circle cx="12" cy="12" r="9"/></svg>';
let brRun = 0;
async function checkBrowsers(rescan) {
  const run = ++brRun;
  brStat.className = "bstat"; brStat.textContent = "Checking for browsers…"; brSel.hidden = true;
  if (rescan) { const r = await call("scan_browsers"); if (r) S.browsers = r.browsers; }
  await sleep(250);
  if (run !== brRun) return;
  const found = S.browsers;
  brSel.innerHTML = ""; found.forEach(n => brSel.add(new Option(n, n)));
  if (S.settings.browser && found.includes(S.settings.browser)) brSel.value = S.settings.browser;
  else if (found.length) saveSettings({ browser: found[0] });
  if (!found.length) { brStat.className = "bstat none"; brStat.innerHTML = WARN + "No supported browser found"; }
  else if (found.length === 1) brStat.innerHTML = CHECK + "Using " + found[0];
  else { brStat.innerHTML = CHECK + "Found " + found.length + " browsers. Pick one:"; brSel.hidden = false; }
}
brSel.onchange = () => saveSettings({ browser: brSel.value });
$("br-again").onclick = () => checkBrowsers(true);
function syncBrowser() { const on = isOn(login); brRow.hidden = !on; info.classList.toggle("on", on); if (on) checkBrowsers(false); }
bindSwitch(login, false, on => { saveSettings({ login: on }); syncBrowser(); if (urlIn.value.trim()) checkLink(); });

bindSwitch($("s-turbo"), false, on => saveSettings({ turbo: on }));
bindSwitch($("s-notify"), true, on => saveSettings({ notify: on }));
bindSwitch($("s-over"), false, on => saveSettings({ overwrite: on }));
bindSwitch($("s-embed"), true, on => saveSettings({ embed: on }));
$("s-par").onchange = () => saveSettings({ parallel: +$("s-par").value });
$("set-open").onclick = () => call("open_folder", $("dir").value.trim());

function refreshAbout() {
  $("ab-yt").textContent = "Version " + S.ytdlp + (S.frozen ? " · built into this app" : "");
  $("ab-app").textContent = "Alpha · early build, so things may change";
}
$("ab-upd").onclick = () => call("update_ytdlp");
EV.update = p => {
  const b = $("ab-upd");
  if (p.state === "running") { b.disabled = true; b.textContent = "Updating…"; return; }
  b.disabled = false; b.textContent = "Update yt-dlp";
  if (p.text) toast(p.text, p.state === "done" ? "ok" : "err");
};

/* =====================================================================
   START-UP
   ===================================================================== */
async function boot(api, demo) {
  API = api; DEMO = demo;
  const d = await call("init");
  if (d) {
    S.settings = { ...S.settings, ...d.settings, fmt: { ...S.settings.fmt, ...(d.settings.fmt || {}) } };
    S.ytdlp = d.ytdlp; S.frozen = d.frozen; if (!d.installed) $("ab-un").textContent = "Only for the installed app. A portable .exe can just be deleted"; S.browsers = d.browsers || []; S.appVersion = d.app_version;
    S.lists = { history: { Videos: [], Audio: [], Playlists: [], ...(d.lists.history || {}) }, saved: d.lists.saved || [], plhist: d.lists.plhist || [] };
    LOGS = d.logs || [];
    setFfmpeg(!!d.ffmpeg);
  }
  const s = S.settings, f = s.fmt;
  segCont.set(f.container, true); segVc.set(f.vcodec, true); segAc.set(f.acodec, true); segQ.set(f.quality, true);
  $("dir").value = s.folder || ""; $("set-dir").textContent = s.folder || "Where finished files are saved";
  setSwitch(esubs, !!s.subs); setSwitch(eaudio, !!f.audio_only); setAudioOnly(!!f.audio_only);
  setSwitch(login, !!s.login); setSwitch($("s-notify"), s.notify !== false); setSwitch($("s-over"), !!s.overwrite); setSwitch($("s-turbo"), !!s.turbo); setSwitch($("s-embed"), s.embed !== false);
  $("s-par").value = String(s.parallel || 3);
  syncBrowser(); refreshAbout(); drawKeys(); drawPlh(); drawHist(); drawSaved(); drawLogs(); renderAll(); setCount(); renderPl();
  if (!DEMO) checkUpdate(false);
  if (DEMO) toast("Preview mode: this is the design with sample data. Open the app to download for real.", "info");
}

/* ---------- demo engine (used only when this page is opened in a plain browser) ---------- */
function demoApi() {
  const mkV = (id, h, fps, codec, tbr, hdr, audio, drm) => ({ id, h, fps, codec, tbr, hdr: hdr || "", audio: !!audio, drm: !!drm, ext: codec === "VP9" ? "webm" : "mp4" });
  const mkA = (id, lang, codec, tbr, layout, rank) => ({ id, lang, codec, tbr, layout, rank, drm: false, ext: "m4a" });
  const VIDS = [mkV("137", 2160, 60, "H.265", 17578, "HDR10"), mkV("313", 2160, 60, "VP9", 17578), mkV("308", 1440, 60, "VP9", 5716), mkV("299", 1080, 60, "H.264", 3508), mkV("22", 720, 30, "H.264", 1496, "", true), mkV("drm1", 2160, 30, "H.265", 0, "Dolby Vision", false, true)];
  const AUDS = [mkA("a-atmos", "en", "E-AC-3", 768, "Atmos", 4), mkA("a-71", "en", "AC-3", 640, "7.1", 3), mkA("a-51", "en", "E-AC-3", 640, "5.1", 2), mkA("a-st", "en", "AAC", 129, "Stereo", 0), mkA("a-fr", "fr", "E-AC-3", 448, "5.1", 2), mkA("a-ro", "ro", "AAC", 128, "Stereo", 0)];
  const STEAM = [["Official Trailer", "1:42"], ["Gameplay Trailer", "2:15"], ["Launch Trailer", "1:10"], ["Story Trailer", "1:55"], ["Developer Diary", "4:32"]];
  const t0 = Date.now(), hr = 36e5;
  const state = { settings: { folder: "C:\\Users\\you\\Downloads", login: false, browser: "Microsoft Edge", notify: true, overwrite: false, embed: true, subs: false, parallel: 3, fmt: { container: "MP4", vcodec: "Auto", acodec: "Auto", quality: "Best", audio_only: false } },
    lists: { history: { Videos: [{ t: "Avengers: Doomsday | Final Trailer", d: "MP4 · 1080p", ts: t0 - 2 * hr, url: "https://example.com/a" }, { t: "Hades II – Early Access Trailer", d: "MP4 · 1080p", ts: t0 - 30 * hr, url: "https://example.com/b" }], Audio: [{ t: "Lo-fi study mix", d: "Audio · MP3", ts: t0 - 80 * hr, url: "https://example.com/c" }], Playlists: [] },
      saved: ["https://store.steampowered.com/app/1145350/Hades_II/"], plhist: [{ t: "Hades II – Trailers", u: "https://youtube.com/playlist?list=PLhades2", n: 6, ts: t0 - 3 * hr }] } };
  const logs = [["14:02:03", "INFO", "App started"], ["14:02:04", "INFO", "ffmpeg ready · MP3 and HD enabled"], ["14:03:40", "WARN", "1608p not available for one video, using 1080p"], ["14:06:30", "ERROR", "Could not reach the video server. Check your connection and try again"]].map(([t, l, m]) => ({ t, l, m }));
  const timers = {};
  const emit = (n, p) => setTimeout(() => window.flowEvent(n, p), 0);
  const tick = (id, from) => {
    let pct = from || 0;
    timers[id] = setInterval(() => {
      pct = Math.min(100, pct + 2 + Math.random() * 5);
      if (pct >= 100) { clearInterval(timers[id]); emit("job", { id, state: "done", pct: 100, path: "" }); return; }
      emit("job", { id, state: "running", pct, speed: (6 + Math.random() * 6) * 1048576, eta: Math.round((100 - pct) / 7), text: "" });
    }, 250);
  };
  return {
    async init() { return { app_version: "demo", ytdlp: "2026.12.01", ffmpeg: !/[?&]ffmpeg=(missing|off|0)\b/i.test(location.search), frozen: false, settings: state.settings, browsers: ["Microsoft Edge", "Google Chrome", "Firefox"], lists: state.lists, logs }; },
    async set_settings() { return true; }, async set_lists() { return true; }, async clear_logs() { return true; },
    async pick_folder() { return null; }, async pick_file() { return null; }, async probe() { return null; },
    async open_folder() { emit("toast", { text: "Preview mode: this opens your folder in the real app.", kind: "info" }); return true; },
    async show_file() { emit("toast", { text: "Preview mode: this shows the file in the real app.", kind: "info" }); return true; },
    async fullscreen() { toggleFs(); return true; }, async leave_fullscreen() { return false; },
    async scan_browsers() { return { browsers: ["Microsoft Edge", "Google Chrome", "Firefox"], default: "Microsoft Edge" }; },
    async check_link(url, wantPl, id) {
      await sleep(550);
      const c = document.createElement("canvas"); c.width = 640; c.height = 360;
      const thumb = (() => { const g = c.getContext("2d"), s = g.createLinearGradient(0, 0, 640, 360); s.addColorStop(0, "#1b2a6b"); s.addColorStop(1, "#e0764a"); g.fillStyle = s; g.fillRect(0, 0, 640, 360); return c.toDataURL("image/jpeg", .7); })();
      if (!/^https?:\/\/\S+\.\S+/.test(url)) return;
      const steam = steamMatch(url);
      if (steam || (wantPl && isListUrl(url))) {
        const ents = steam ? STEAM.map(([t, d], i) => ({ i: i + 1, title: t, dur: d, url: null })) : Array.from({ length: 6 }, (_, i) => ({ i: i + 1, title: ["Opening cinematic", "Gameplay trailer", "Behind the scenes", "Soundtrack preview", "Launch announcement", "Developer diary #1"][i], dur: "3:1" + i, url: "https://example.com/v" + i }));
        const slug = steam ? decodeURIComponent((url.match(/\/app\/\d+\/([^/?#]*)/) || [])[1] || "Steam game").replace(/_/g, " ") : "Demo playlist";
        emit("link", { rid: id, state: "ready", playlist: true, n: ents.length, entries: ents, title: slug, uploader: "", sub: (steam ? "Steam · " : "Playlist · ") + ents.length + " videos", dur: "", vids: [], auds: [], thumb_url: "x" });
      } else emit("link", { rid: id, state: "ready", playlist: false, n: 1, entries: [], title: "Avengers: Doomsday | Final Trailer | In Theaters December 18", uploader: "Marvel Entertainment", best: "4K", dur: "3:15", sub: "Marvel Entertainment · up to 4K available", vids: VIDS, auds: AUDS, thumb_url: "x" });
      emit("thumb", { rid: id, data: thumb });
    },
    async load_playlist(url, id) {
      await sleep(500);
      emit("playlist", { rid: id, state: "ready", title: "Demo playlist", entries: Array.from({ length: 8 }, (_, i) => ({ i: i + 1, title: "Demo video " + (i + 1), dur: "2:4" + i, url: "https://example.com/v" + i })) });
    },
    async start(id, spec) { emit("job", { id, state: "running", pct: 0, text: "Starting…" }); if (spec.kind === "thumb") { setTimeout(() => emit("job", { id, state: "done", pct: 100, path: "" }), 500); return true; } tick(id); return true; },
    async pause(id) { clearInterval(timers[id]); emit("job", { id, state: "paused", pct: 40, text: "Paused" }); return true; },
    async resume(id) { tick(id, 40); return true; },
    async cancel(id) { clearInterval(timers[id]); emit("job", { id, state: "cancelled" }); return true; },
    async convert(spec) { let p = 0; emit("conv", { state: "running", pct: 0, text: "0%" }); timers.cv = setInterval(() => { p += 9; if (p >= 100) { clearInterval(timers.cv); emit("conv", { state: "done", pct: 100, path: "", text: "Saved demo (converted)." + spec.fmt.toLowerCase() }); } else emit("conv", { state: "running", pct: p, text: p + "%" }); }, 250); },
    async conv_cancel() { clearInterval(timers.cv); emit("conv", { state: "cancelled", text: "Cancelled" }); return true; },
    async uninstall_app() { return { ok: false, text: "Preview mode: this opens the uninstaller in the real app." }; }, async speed_test() { emit("speed", { state: "done", ping: 18, down: 94.2, up: 21.5 }); return true; }, async speed_cancel() { return true; },
    async update_ytdlp() { emit("update", { state: "running" }); setTimeout(() => emit("update", { state: "done", text: "Preview mode: nothing was changed." }), 900); },
  };
}

let booted = false;
function go(api, demo) { if (booted) return; booted = true; boot(api, demo); }
function httpApi() {
  const T = window.__FLOW__;
  const es = new EventSource("/events?t=" + encodeURIComponent(T));
  es.onmessage = e => { const m = JSON.parse(e.data); window.flowEvent(m.n, m.p); };
  return new Proxy({}, { get: (_, name) => (...a) => fetch("/api/" + name, { method: "POST", headers: { "X-Token": T, "Content-Type": "application/json" }, body: JSON.stringify(a) })
    .then(async r => { if (!r.ok) throw new Error(await r.text()); return r.json(); }) });
}
if (window.__FLOW__) go(httpApi(), false);
else setTimeout(() => go(demoApi(), true), 150);
})();

</script>
</body></html>
"""


def _enable_dpi_awareness() -> None:
    """Crisp dialogs on high-DPI Windows screens, and our own taskbar identity."""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Flowlogoless.Downloader")
        except Exception:  # noqa: BLE001
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def _paint_title_bar(window) -> None:
    """Give the Windows title bar the app's background colour (Windows 11; Windows 10 gets the dark bar)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = wintypes.HWND(window.native.Handle.ToInt64())
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        # 20: dark mode, 35: title bar colour, 34: border colour (colours are written 0x00BBGGRR)
        for attr, value in ((20, 1), (35, 0x000E0907), (34, 0x000E0907), (36, 0x00F8F4F2)):
            v = ctypes.c_int(value)
            set_attr(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:  # noqa: BLE001
        pass


def make_handler(api: Api, page: str, port: int):
    host_ok = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep the console quiet
            pass

        def _ok(self) -> bool:
            return self.headers.get("Host", "") in host_ok  # blocks DNS-rebinding tricks

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if not self._ok():
                return self._send(403, b"forbidden", "text/plain")
            if u.path in ("/", "/ui.html"):
                icon = f'<link rel="icon" href="data:image/png;base64,{LOGO_PNG}">'
                html = page.replace("</head>", f'{icon}<script>window.__FLOW__={json.dumps(api._token)};</script></head>', 1)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/events":
                if urllib.parse.parse_qs(u.query).get("t", [""])[0] != api._token:
                    return self._send(403, b"forbidden", "text/plain")
                q: queue.Queue = queue.Queue()
                with api._clients_lock:
                    api._clients.append(q)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(b": hi\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=10)
                            self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                        except queue.Empty:
                            self.wfile.write(b": hb\n\n")
                        self.wfile.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    with api._clients_lock:
                        if q in api._clients:
                            api._clients.remove(q)
                    self.close_connection = True
                return
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            if not self._ok() or self.headers.get("X-Token") != api._token:
                return self._send(403, b"forbidden", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            try:
                if u.path == "/upload":  # a file dropped on the Converter
                    name = safe_name(urllib.parse.parse_qs(u.query).get("name", ["file"])[0], 80)
                    api._updir.mkdir(parents=True, exist_ok=True)
                    dest = api._updir / f"{int(time.time())}_{name}"
                    with open(dest, "wb") as f:
                        left = n
                        while left > 0:
                            chunk = self.rfile.read(min(1 << 20, left))
                            if not chunk:
                                break
                            f.write(chunk)
                            left -= len(chunk)
                    res = api.probe(str(dest))
                    if res:
                        res["name"] = name
                    return self._send(200, json.dumps(res).encode("utf-8"))
                if not u.path.startswith("/api/"):
                    return self._send(404, b"not found", "text/plain")
                name = u.path[5:]
                fn = getattr(api, name, None) if not name.startswith("_") else None
                if not callable(fn):
                    return self._send(404, b"unknown call", "text/plain")
                args = json.loads(self.rfile.read(n) or b"[]")
                return self._send(200, json.dumps(fn(*args)).encode("utf-8"))
            except Exception as e:  # noqa: BLE001
                api.log("ERROR", f"Internal error in {u.path}: {e}")
                return self._send(500, str(e).encode("utf-8"), "text/plain")

    return Handler


def main() -> None:
    if "--make-icon" in sys.argv:
        i = sys.argv.index("--make-icon")
        make_icon(sys.argv[i + 1] if len(sys.argv) > i + 1 else "icon.ico")
        return
    _enable_dpi_awareness()
    try:
        import webview
    except ImportError:
        _fatal(APP_TITLE, "pywebview is not installed.\n\nRun:  pip install -r requirements.txt")
    api = Api()
    # A private connection between the window and the engine; it only listens on this PC.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)  # port picked first, handler set next
    port = server.server_address[1]
    server.RequestHandlerClass = make_handler(api, UI_HTML, port)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    api._window = webview.create_window(APP_TITLE, f"http://127.0.0.1:{port}/", width=1280, height=780,
                                        min_size=(900, 560), background_color="#07090E", text_select=True)
    api._window.events.shown += lambda: _paint_title_bar(api._window)
    try:
        # "edgechromium" stops Windows from silently falling back to the old Internet Explorer engine
        webview.start(gui="edgechromium" if os.name == "nt" else None)
    except Exception as e:  # noqa: BLE001
        _fatal(APP_TITLE, "The app window could not be created.\n\nOn Windows, install the free "
                          f"\"Microsoft Edge WebView2 Runtime\" and try again.\n\n{e}")
    api._on_closing()  # the window was closed
    os._exit(0)


def _run() -> None:
    """Start the app; if anything goes wrong, show it and save it (a windowed .exe would otherwise just vanish)."""
    for name in ("stdout", "stderr"):  # a windowed exe has no console; keep libraries from choking on that
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    try:
        main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        where = ""
        try:
            d = config_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / "crash.log").write_text(tb, "utf-8")
            where = f"\n\nSaved to: {d / 'crash.log'}"
        except OSError:
            pass
        _fatal(APP_TITLE, "The app hit an error and had to close.\n\n" + tb[-1200:] + where)


if __name__ == "__main__":
    _run()
