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
- systemd deployment to Raspberry Pi.
- Python 3.12/3.13 runtime target.

## Next MVP Items

- Real progress updates while `yt-dlp` downloads.
- Playlist item selection with a strict item limit.
- Video trimming dialog: start time and end time.
- Per-user job locks so one user cannot start many downloads at once.
- Periodic cleanup for abandoned download folders.
