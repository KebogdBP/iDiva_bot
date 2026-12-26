# Telegram Media Downloader Bot

MVP Telegram bot for downloading video and audio through `yt-dlp`.

## Features

- Accepts a URL in chat.
- Shows video and audio actions immediately without waiting for a metadata request.
- Downloads video as MP4.
- Downloads audio as original format or MP3 320/192/128 kbps.
- Compresses audio to MP3 128/96/64 kbps.
- Accepts uploaded audio and video files for trimming, video-to-GIF conversion, compression, and format conversion.
- Converts uploaded audio to MP3, WAV, M4A, FLAC, OGG, or OPUS and uploaded video to MP4, WebM, MOV, or MKV.
- Extracts the audio track from an uploaded video as MP3, M4A, or WAV.
- Accepts static JPEG, PNG, WebP, BMP, GIF, and TIFF images.
- Converts images to PNG, JPEG, or WebP and offers light, balanced, or strong compression.
- Finds direct MP3/M4A/OGG/WAV links on regular web pages.
- Shows active job status with `/status`.
- Lets a user request cancellation with `/cancel`.
- Trims videos by start and end time.
- Converts trimmed video fragments to GIF.
- Distinguishes a regular YouTube playlist from a dynamic YouTube Mix.
- Sends playlist files one by one as soon as each download is ready.
- Downloads manual or automatically generated YouTube subtitles as readable UTF-8 TXT files.
- Exports 100 popular, 100 newest, or all available YouTube comments to UTF-8 TXT.
- Gives a direct download link when Telegram cannot accept a large file.
- Uses FFmpeg for merging and audio conversion.
- Uses the built-in `yt-dlp` downloader by default; `aria2c` remains optional for servers where benchmarks prove it is faster.

## MVP Dialog

```text
User sends URL
Bot analyzes URL
Bot shows:
  Video
  Audio
  Subtitles (YouTube)
  Comments (YouTube)
  Find MP3 on page

Video:
  best / 1080p / 720p / 480p
  full file / trim fragment
  trim fragment to GIF

Audio:
  original / MP3 320 / MP3 192 / MP3 128
  compress MP3: 128 / 96 / 64 kbps

Uploaded audio:
  save / trim / compress / convert to MP3, WAV, M4A, FLAC, OGG, or OPUS

Uploaded video:
  save / trim / compress / make GIF / convert to MP4, WebM, MOV, or MKV
  extract audio to MP3, M4A, or WAV

Playlist:
  current item / regular playlist
  current item / first 10 or 20 files from YouTube Mix
  regular playlists are inspected before confirmation
  every completed file is sent immediately

YouTube subtitles:
  choose an available manual or automatic language

YouTube comments:
  100 popular / 100 newest / all available comments

Image:
  save unchanged / convert to PNG, JPEG, or WebP
  light (2560 px) / balanced (1920 px) / strong (1280 px) compression
```

## Local Run

Requires Python 3.12 or 3.13, FFmpeg, and Deno 2.3 or newer. Deno is used by
`yt-dlp` to solve the JavaScript checks required by YouTube.

If YouTube requires a signed-in session, export only your own YouTube cookies
in Netscape format, store them outside the repository with mode `0600`, and
set `YOUTUBE_COOKIES_FILE` to their absolute path in `.env`. Keep this file
private and refresh it when the session expires. The bot process needs write
access to this file because `yt-dlp` saves updated cookies after each request.
For a systemd service with `ProtectSystem=strict`, allow writes only to the
private cookie directory with `ReadWritePaths`. Cookies do not guarantee
access if YouTube also restricts the server IP.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m app
```

Run tests locally with:

```bash
pip install -r requirements-dev.txt
PYTHONPATH=. pytest -q
```

## Server Run

The deployment uses a systemd service named `media-downloader-bot`.
The server must have `deno` available in `PATH`; `deploy.sh` checks this before
updating the application.

```bash
./deploy.sh
```

Useful server commands:

```bash
sudo systemctl status media-downloader-bot --no-pager -l
sudo journalctl -u media-downloader-bot -f
sudo systemctl restart media-downloader-bot
```

## Activity Audit

The bot writes structured JSONL events to `logs/audit.jsonl`. A link visit is
recorded when it is received, while every actual media operation records both
`media_download_started` and `media_download_finished`. The completion event
contains the Telegram user, media kind, selected quality, output title and
size, trim range when applicable, delivery result, and a shared `operation_id`
that connects it to the start event. Full source URLs and query parameters are
not stored; only the source domain is retained.

Playlist items, uploaded files, documents, subtitles, comments, failures, and
cancellations use the same audit file through their dedicated events.

## Limits

`MAX_FILE_MB` protects Telegram delivery from oversized files. `MAX_PLAYLIST_AUDIO_ITEMS` and `MAX_PLAYLIST_VIDEO_ITEMS` cap regular playlist queues so the server stays responsive. The defaults are 50 audio files and 20 video files; YouTube Mix is always explicitly limited to 10 or 20 files.
`TELEGRAM_UPLOAD_LIMIT_MB` controls when the bot stops trying to upload through Telegram and gives a direct download link instead.
`DOWNLOAD_CLEANUP_AGE_HOURS` controls when abandoned folders in `DOWNLOAD_DIR` are removed. The cleanup loop runs every `DOWNLOAD_CLEANUP_INTERVAL_SECONDS`.

Collecting all comments may take several minutes for a popular YouTube video. The bot asks for confirmation before starting this operation and still applies the global concurrent-job limit.

For files larger than the public Bot API limit, see [Large Telegram Uploads](docs/LARGE_TELEGRAM_UPLOADS.md).

## Direct Downloads

When `PUBLIC_BASE_URL` is configured, the bot starts a small HTTP server and can share large files directly:

```bash
PUBLIC_BASE_URL=http://192.168.1.102:8088
FILE_SHARE_HOST=0.0.0.0
FILE_SHARE_PORT=8088
FILE_SHARE_TTL_HOURS=24
```

The Telegram button opens the file in the browser, so the download goes to the current device: phone, tablet, or computer.

## GIF Fragments

The bot can convert a trimmed video fragment to GIF. GIF output is intentionally limited:

```bash
GIF_MAX_SECONDS=20
GIF_WIDTH=480
GIF_FPS=12
```

These defaults keep conversion practical on Raspberry Pi and reduce oversized GIF files.

## Network Proxy

If the server cannot reach Telegram or media platforms directly, set:

```bash
OUTBOUND_PROXY_URL=http://127.0.0.1:10810
```

The same proxy is used for Telegram API calls, `yt-dlp`, and direct audio page requests.

Set `SUPPORT_CHAT_ID` to a private Telegram chat ID when failed media downloads
should send a safe diagnostic alert with the source URL to the project owner.

To answer a user from the bot without revealing the owner's Telegram account,
reply to that alert in the same private chat with `/reply Your message`.
Only the configured owner can use this command, and it works only as a reply
to DIVA's own failure alert. DIVA confirms delivery or reports a Telegram error.
