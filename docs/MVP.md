# MVP

## Product

Telegram bot that receives a media URL and returns a downloadable audio or video file.

## Current Scope

- URL intake in private chats and groups.
- Metadata analysis through `yt-dlp`.
- Inline mode selection: video, audio, direct audio parser.
- Video quality presets: best, 1080p, 720p, 480p.
- Audio output presets: original, MP3 320, MP3 192, MP3 128.
- Direct audio fallback parser for pages with visible MP3/M4A/OGG/WAV links.
- File-size guard before sending to Telegram.
- Per-user active job lock.
- `/status` and `/cancel`.
- Progress updates for downloads.
- Video trimming by start and end time.
- GIF creation from a trimmed video fragment.
- Regular YouTube playlist detection with a confirmation step and separate audio/video safety limits.
- YouTube Mix detection with bounded choices for the first 10 or 20 items.
- Sequential playlist delivery: each completed file is sent immediately before the next starts.
- Direct HTTP download links for files that are too large for Telegram upload.
- Document MVP first slice:
  - PDF/DOCX/TXT/image file intake from Telegram documents.
  - Direct document links when the URL points to a supported file extension.
  - PDF info with page count.
  - PDF page extraction by ranges such as `1-3,5,8`.
- systemd deployment to Raspberry Pi.
- Python 3.12/3.13 runtime target.

## Post-MVP Items

- Rich playlist item selection by arbitrary indexes and ranges.
- Periodic cleanup for abandoned download folders.
- Persistent job queue through SQLite.
- Admin commands and usage limits.
