<div align="center">

# Flowlogoless Downloader

**A clean desktop app for [yt-dlp](https://github.com/yt-dlp/yt-dlp). Paste a link, pick a format, press Download.**

### [⬇ Download for Windows](../../releases/latest)

Windows 10 / 11 · Alpha

</div>

---

## Features

**Downloading**
- Preview with thumbnail, title, length and best quality
- MP4, MKV, WebM or MOV · H.264, H.265, VP9 or AV1
- 360p up to 8K, where available
- **1080p+** for YouTube’s Premium bitrate (needs your own Premium account)
- Audio only, in AAC, Opus, MP3 or FLAC
- Whole playlists or selected videos
- Track picker, including surround and Atmos where offered
- English subtitles, thumbnails, cover pictures and tags

**Queue**
- Pause, resume and cancel
- Up to 6 downloads at once
- Maximum speed option and automatic retries

**Tools**
- Converter for your own files (MP4, MKV, WebM, MP3) with drag and drop
- History, saved links, logs and a speed test
- Customizable keyboard shortcuts
- Update notifications

## Install

1. Open the [latest release](../../releases/latest).
2. Download **Flowlogoless Downloader Setup.exe** and run it.
3. If Windows SmartScreen appears, click **More info → Run anyway** (the app isn’t code-signed).

Prefer no installation? Download **Flowlogoless-Portable.zip**, extract it and run the `.exe` inside.

yt-dlp, ffmpeg and Deno are included. The window uses Microsoft Edge WebView2, which most Windows PCs already have.

## How to use

1. Paste a video or playlist link.
2. Choose the format and quality.
3. Choose where to save, then press **Download**.

### 1080p Premium

In **Settings**, turn on **Use my browser login** and pick a browser signed in to your Premium account (Firefox works most reliably). Then choose **1080p+**. This uses your browser’s cookies, and YouTube may restrict accounts used with download tools.

## Updates

The app checks for a new release when it starts and then every hour. A notification appears when there is one. To update, open **Settings** and press **Update now** (installed app) or **Get update** (portable).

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

Fork this repository, open **Actions → Build app → Run workflow**, tick **Publish release**, and the installer appears under **Releases**.

To run from source (Python 3.9+):

```
pip install -r requirements.txt
python main.py
```

Install ffmpeg as well for HD video, MP3 and the Converter.

## Troubleshooting

- **A download fails:** update to the latest release, then check the **Logs** page.
- **A video is age-restricted or blocked:** try **Use my browser login**.

## Disclaimer

Only download content you own or have permission to save, and follow the terms of the site you use. This project isn’t affiliated with YouTube, Steam or yt-dlp.

## License

[MIT](https://github.com/s3bzxd/flowlogoless-downloader/blob/main/.github/LICENSE). Bundled tools keep their own licenses, including a [GPL build of ffmpeg](https://github.com/yt-dlp/FFmpeg-Builds).
