from __future__ import annotations

from .helpers import human_size
import re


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
