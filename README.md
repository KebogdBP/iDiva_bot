# Telegram Media Downloader Bot

MVP Telegram bot for downloading video and audio through `yt-dlp`.

## Features

- Accepts a URL in chat.
- Analyzes media metadata.
- Offers video or audio modes with inline buttons.
- Downloads video as MP4.
- Downloads audio as original format or MP3 320/192/128 kbps.
- Finds direct MP3/M4A/OGG/WAV links on regular web pages.
- Uses FFmpeg for merging and audio conversion.

## MVP Dialog

```text
User sends URL
Bot analyzes URL
Bot shows:
  Video
  Audio
  Find MP3 on page

Video:
  best / 1080p / 720p / 480p

Audio:
  original / MP3 320 / MP3 192 / MP3 128
```

## Local Run

Requires Python 3.12 or 3.13 and FFmpeg.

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

```bash
./deploy.sh
```

Useful server commands:

```bash
sudo systemctl status media-downloader-bot --no-pager -l
sudo journalctl -u media-downloader-bot -f
sudo systemctl restart media-downloader-bot
```

## Limits

`MAX_FILE_MB` protects Telegram delivery from oversized files. Playlist download and trimming are planned next, but intentionally not exposed in the first deployed MVP.
