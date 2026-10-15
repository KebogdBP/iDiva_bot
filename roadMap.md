# iDiva Bot Roadmap

This roadmap is written for a beginner developer. Each phase has a goal, tasks, expected result, and implementation notes.

## Phase 0: Repository And Environment

Goal: make the project easy to run locally and on the server.

Tasks:

- Keep the bot in its own repository: `KebogdBP/iDiva_bot`.
- Keep `.env` out of git.
- Use Python 3.12 or 3.13.
- Install FFmpeg on the server.
- Run tests with `pytest`.
- Document local run commands in `README.md`.

Expected result:

```text
python -m app
```

starts the bot when `.env` contains `TELEGRAM_BOT_TOKEN`.

Implementation notes:

- Use `.env.example` for variable names only.
- Never commit the real Telegram token.
- Use `python3.12 -m venv .venv` locally.
- On Raspberry Pi, use system Python 3.13.

## Phase 1: MVP Telegram Bot

Goal: users can send a link and receive video or audio.

Tasks:

- Implement `/start` and `/help`.
- Detect the first URL in a text message.
- Analyze the URL through `yt-dlp`.
- Store the last pending URL per Telegram user.
- Show inline buttons:
  - `Video`
  - `Audio`
  - `Find MP3 on page`
  - `Cancel`
- Implement video quality buttons:
  - `Best`
  - `1080p`
  - `720p`
  - `480p`
- Implement audio quality buttons:
  - `Original`
  - `MP3 320`
  - `MP3 192`
  - `MP3 128`
- Download the selected file.
- Send the file back to Telegram.
- Delete temporary files after successful send.

Expected result:

```text
User: https://youtube.com/...
Bot: Found title and duration. What to download?
User taps Audio -> MP3 192
Bot sends .mp3 file
```

Implementation notes:

- Telegram handlers live in `app/bot.py`.
- Download logic lives in `app/downloader.py`.
- Do not put `yt-dlp` implementation details inside Telegram handlers.
- Use `asyncio.to_thread()` for blocking `yt-dlp` work.

## Phase 2: Server Deployment

Goal: the bot runs permanently on Raspberry Pi.

Tasks:

- Upload project to `/srv/apps/media-downloader-bot`.
- Create server `.env` with `TELEGRAM_BOT_TOKEN`.
- Create Python venv on the server.
- Install requirements.
- Create systemd service `media-downloader-bot`.
- Enable service on boot.
- Check logs with `journalctl`.

Expected result:

```text
sudo systemctl status media-downloader-bot
```

shows the service as active.

Implementation notes:

- Use `deploy.sh`.
- The service runs in polling mode, so no public webhook is required.
- If the bot does not respond, check:
  - service logs;
  - Telegram token;
  - internet access from server;
  - whether another copy of the bot is already polling.

## Phase 3: Better Format Selection

Goal: show real formats instead of only fixed presets.

Tasks:

- Add a method to list available video formats.
- Normalize `yt-dlp` formats into a small internal model:
  - format id;
  - height;
  - extension;
  - has audio;
  - approximate size;
  - fps.
- Show only useful options to the user.
- Prefer formats that Telegram can play.
- Fall back to fixed presets when format extraction fails.

Expected result:

```text
Bot shows:
360p, 12 MB
720p, 44 MB
1080p, 95 MB
```

Implementation notes:

- Do not show dozens of technical `format_id` entries.
- Merge video-only formats with best audio automatically.
- Keep final output as MP4 when possible.

## Phase 4: Progress And Job Control

Goal: users understand that the bot is working.

Tasks:

- Add a progress hook for `yt-dlp`.
- Edit a Telegram status message every few seconds.
- Show:
  - percent;
  - speed;
  - ETA;
  - current stage.
- Add `/status`.
- Add `/cancel`.
- Prevent one user from launching too many jobs.
- Status: implemented in MVP.

Expected result:

```text
Downloading: 43%
Speed: 2.1 MB/s
ETA: 00:38
```

Implementation notes:

- Do not edit Telegram messages too often; Telegram may rate-limit edits.
- Keep progress state in memory for MVP.
- Later move jobs to Redis or SQLite.

## Phase 5: Video Trimming

Goal: users can download only part of a video.

Tasks:

- Add `Trim video` button.
- Ask for start time.
- Ask for end time.
- Validate time format:
  - seconds: `125`;
  - minutes: `2:05`;
  - hours: `1:30:45`.
- Download source media.
- Cut with FFmpeg.
- Send trimmed file.

Expected result:

```text
User chooses 720p
Bot asks start: 1:00
Bot asks end: 1:20
Bot sends 20-second clip
```

Implementation notes:

- Keep trimming logic outside handlers.
- Use FFmpeg with H.264 + AAC output for compatibility.
- Validate that end time is greater than start time.
- Status: implemented in MVP.

## Phase 6: Playlists

Goal: support playlist downloads without overwhelming the server.

Tasks:

- Detect playlists.
- Show playlist title and item count.
- Apply separate safety limits for audio and video playlists.
- Let user choose:
  - the current item;
  - a regular playlist;
  - the first 10 or 20 items from a dynamic YouTube Mix;
  - cancel.
- Send each file immediately after it is ready, then continue with the next item.
- Stop if total size becomes too large.

Expected result:

```text
Bot: Regular playlist found, 24 videos. Download all as MP3 192?
User: Confirm.
Bot downloads and sends every file sequentially.

Bot: YouTube Mix found.
User: Download the first 10 as MP3 192.
Bot downloads and sends 10 files sequentially.
```

Implementation notes:

- Playlists can be expensive.
- Always limit item count separately for audio and video; keep Mix explicitly bounded.
- Use `ignoreerrors=True` so one broken item does not fail the entire playlist.
- Status: implemented in MVP with regular playlist and YouTube Mix flows.

## Phase 7: Direct Audio Parser Improvements

Goal: make the fallback parser more useful.

Tasks:

- Show file sizes with `HEAD` requests when available.
- Add `Download all` for small lists.
- Add selection by ranges: `1,3,5` and `1-5`.
- Improve title detection from page markup.
- Support manually pasted direct MP3 links.

Expected result:

```text
Bot: Found 6 tracks.
User selects 1-3.
Bot sends selected tracks.
```

Implementation notes:

- This parser cannot handle every dynamic JavaScript site.
- For popular media platforms, use `yt-dlp`.

## Phase 8: Reliability And Limits

Goal: protect the Raspberry Pi from overload.

Tasks:

- Add max duration setting.
- Add max file size setting.
- Add max concurrent jobs.
- Add per-user cooldown.
- Add disk free space check.
- Add automatic cleanup of old download folders.
- Add structured logs.

Expected result:

The bot remains responsive even if users send heavy links.

Implementation notes:

- Raspberry Pi has limited CPU, RAM, and disk.
- FFmpeg can be CPU-heavy.
- Start with conservative limits.

## Phase 9: Cookies, Proxies, And Platform Fixes

Goal: improve support for platforms that block anonymous downloads.

Tasks:

- Add optional `cookies.txt` support.
- Add optional proxy env variable.
- Document how to refresh cookies.
- Add admin-only command to show extractor health.
- Keep `yt-dlp` easy to update.

Expected result:

The bot handles more YouTube/Instagram/TikTok edge cases.

Implementation notes:

- Cookies are sensitive. Do not commit them.
- Proxies can introduce privacy and security issues.
- Keep this feature admin-only.

## Phase 10: Persistent Queue

Goal: downloads survive bot restarts.

Tasks:

- Add SQLite database.
- Store jobs:
  - user id;
  - chat id;
  - URL;
  - selected mode;
  - selected quality;
  - status;
  - error;
  - created time;
  - updated time.
- Add worker loop.
- Retry temporary failures.
- Show job history.

Expected result:

If the bot restarts during a download, the user can still check job status.

Implementation notes:

- SQLite is enough for one Raspberry Pi.
- Redis/Celery can come later if traffic grows.

## Phase 11: Admin Features

Goal: give the owner control over the bot.

Tasks:

- Add admin IDs in `.env`.
- Add `/admin_status`.
- Add `/admin_jobs`.
- Add `/admin_cancel JOB_ID`.
- Add `/admin_limits`.
- Add usage statistics.

Expected result:

The owner can see what the bot is doing and stop bad jobs.

Implementation notes:

- Never show user tokens or secrets.
- Admin commands should be private-chat friendly.

## Phase 12: Public Polish

Goal: make the bot pleasant and understandable.

Tasks:

- Improve Russian copy.
- Add clear error messages.
- Add short onboarding.
- Add platform examples.
- Add graceful fallback when Telegram cannot send a large file.
- Add thumbnails or metadata previews where useful.

Expected result:

A non-technical user can use the bot without reading documentation.

## Development Checklist For Every Change

Before pushing:

```bash
pip install -r requirements-dev.txt
PYTHONPATH=. pytest -q
python -m compileall app
git status --short
```

Before deploying:

```bash
ssh rpi 'command -v ffmpeg; python3 --version'
./deploy.sh
ssh rpi 'sudo systemctl status media-downloader-bot --no-pager -l'
```

After deploying:

```bash
ssh rpi 'sudo journalctl -u media-downloader-bot -n 80 --no-pager'
```
