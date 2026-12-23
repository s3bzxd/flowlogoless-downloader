<div align="center">

# Flowlogoless Downloader

**A clean desktop app for [yt-dlp](https://github.com/yt-dlp/yt-dlp). Paste a link, pick a format, press Download.**

### [⬇ Download for Windows](../../releases/latest)

Windows 10 / 11 · Alpha

</div>

---

## Features

- **Instant preview:** thumbnail, title, length and best quality as soon as you paste a link
- **Your format:** MP4, MKV, WebM or MOV · H.264, H.265, VP9 or AV1 · AAC, Opus, MP3 or FLAC
- **Up to 8K,** plus **1080p+** for YouTube's "1080p Premium" bitrate (needs your own Premium account)
- **Audio only,** English subtitles and whole playlists
- **Track picker:** choose exact video and audio tracks, including surround and Atmos where offered
- **Download queue** with pause, resume and cancel
- **Converter** for your own files (MP4, MKV, WebM, MP3)
- **History, saved links, logs and a speed test**
- **Update check** in Settings when a new version is released

## Install

1. Open the [latest release](../../releases/latest).
2. Download the file ending in **Setup.exe** and run it.
3. If Windows SmartScreen appears, click **More info → Run anyway** (the app isn't code-signed).

Prefer no installation? Download the other `.exe` and just run it.

yt-dlp, ffmpeg and Deno are built in. The window uses Microsoft Edge WebView2, which most Windows PCs already have.

## How to use

1. Paste a video or playlist link.
2. Choose the format and quality.
3. Choose where to save, then press **Download**.

### 1080p Premium

In **Settings**, turn on **Use my browser login** and pick a browser signed in to your Premium account (Firefox works most reliably). Then choose **1080p+**. This uses your browser's cookies, and YouTube may restrict accounts used with download tools.

## Shortcuts

Change them in **Settings → Keyboard shortcuts**.

| Key | Action |
| --- | --- |
| `Enter` | Download |
| `F` / `F11` | Fullscreen |
| `Alt` + `←` / `→` | Back / forward |
| `Ctrl` + `,` | Settings |
| `Ctrl` + `O` | Open download folder |
| `Esc` | Leave fullscreen |

## Build it yourself

Fork this repository, open **Actions → Build app → Run workflow**, and the installer appears under **Releases**.

To run from source (Python 3.9+):

```
pip install yt-dlp pillow "pywebview>=6" deno
python flowlogoless_downloader.py
```

Install ffmpeg as well for HD video, MP3 and the Converter.

## Troubleshooting

- **A download fails:** update to the latest release, then check the **Logs** page.
- **A video is age-restricted or blocked:** try **Use my browser login**.

## Disclaimer

Only download content you own or have permission to save, and follow the terms of the site you use. This project isn't affiliated with YouTube, Steam or yt-dlp.
