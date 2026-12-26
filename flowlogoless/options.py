from __future__ import annotations

from .config import AUDIO_ONLY_CODEC
from .config import DENO_PATH
from .config import FFMPEG_PATH
from .config import HAS_FFMPEG
from .config import THUMB_AUDIO
from .config import THUMB_CONTAINERS
from .config import VIDEO_QUALITIES
from .tracks import iso3
from pathlib import Path
import os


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
    if settings.get("overwrite") and not spec.get("resumed"):  # resuming keeps what is there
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
