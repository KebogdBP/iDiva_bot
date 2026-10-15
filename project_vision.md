# iDiva Bot: Project Vision

## 1. What This Project Is

iDiva Bot is a Telegram bot that helps users download media from public links.

The first version focuses on a simple user flow:

1. A user sends a link to the bot.
2. The bot analyzes the link.
3. The bot offers available actions: download video, download audio, or search for direct audio files on the page.
4. The user chooses a format and quality.
5. The bot downloads the media, converts it when needed, and sends the file back in Telegram.

The core downloading engine is `yt-dlp`. This gives the project broad platform support without writing a separate downloader for every website.

Expected platforms include:

- YouTube and YouTube Shorts
- TikTok
- Instagram
- VK
- Odnoklassniki
- SoundCloud
- Vimeo
- Twitch
- Facebook
- X/Twitter
- many other platforms supported by `yt-dlp`

The bot also has a fallback parser for regular pages that expose direct audio links such as `.mp3`, `.m4a`, `.ogg`, or `.wav`.

## 2. Why This Project Exists

Many users do not want to install console tools, browser extensions, or desktop programs just to save a video or extract audio. Telegram is already familiar, fast, and available on phones and desktops.

iDiva Bot turns a technical workflow into a short chat interaction.

Instead of:

```text
install Python
install yt-dlp
install FFmpeg
open terminal
learn format flags
download file
convert file
move file to phone
```

the user does:

```text
send link
tap quality
receive file
```

## 3. Product Principles

### Keep The First Flow Simple

The main screen is the chat. The bot should not ask unnecessary questions. For a normal video link, the user should quickly see:

```text
Video
Audio
Find MP3 on page
```

### Prefer Clear Choices Over Technical Terms

Users should see labels like:

```text
MP3 192
720p
Best
Original
```

They should not need to understand `format_id`, codecs, containers, or FFmpeg arguments.

### Be Honest About Limits

Telegram, websites, and the server all have limits. The bot should explain failures plainly:

- file is too large;
- site blocked extraction;
- video requires login or cookies;
- platform changed and `yt-dlp` needs an update;
- server is busy.

### Keep Secrets Out Of Git

The Telegram token must only live in `.env` files or server environment files. It must never be committed.

## 4. Current MVP Scope

The current MVP includes:

- Telegram polling bot using `aiogram`;
- URL detection in text messages;
- media metadata analysis through `yt-dlp`;
- video download as MP4;
- audio download as original format or MP3;
- direct audio parser for public pages;
- FFmpeg support;
- per-user job lock;
- progress/status messages;
- `/status` and `/cancel`;
- video trimming;
- regular YouTube playlists and bounded YouTube Mix downloads with immediate per-file delivery;
- max file size guard;
- systemd deployment script for Raspberry Pi;
- basic tests for helper functions.

The current MVP intentionally does not include:

- user accounts or payments;
- admin dashboard;
- cloud file hosting;
- database-backed job queue;
- cookies/proxy management UI.

These features are planned after the basic bot is stable.

## 5. User Scenarios

### Scenario A: Download Video

```text
User sends YouTube/TikTok/Instagram link
Bot analyzes link
Bot shows media title and duration
User taps Video
Bot shows Best / 1080p / 720p / 480p
User chooses quality
Bot downloads file
Bot sends video back to chat
```

### Scenario B: Download Audio

```text
User sends link
Bot analyzes link
User taps Audio
Bot shows Original / MP3 320 / MP3 192 / MP3 128
User chooses quality
Bot downloads best audio
Bot converts to MP3 if needed
Bot sends audio back to chat
```

### Scenario C: Find Direct Audio On Page

```text
User sends a web page URL
Bot analyzes link
User taps Find MP3 on page
Bot scans HTML for direct media links
Bot shows up to 10 audio files
User chooses one
Bot downloads and sends it
```

## 6. Technical Architecture

The project is intentionally small in MVP form:

```text
app/
├── __main__.py       app entrypoint
├── bot.py            Telegram handlers and inline keyboards
├── config.py         environment configuration
├── downloader.py     yt-dlp and file download service
└── audio_parser.py   direct audio link parser
```

### Telegram Layer

`app/bot.py` owns:

- `/start` and `/help`;
- text message handling;
- inline keyboards;
- callback handlers;
- sending final files to Telegram.

This layer should stay focused on Telegram. It should not contain detailed `yt-dlp` or FFmpeg logic.

### Downloader Layer

`app/downloader.py` owns:

- URL cleanup;
- metadata extraction;
- video download;
- audio download;
- MP3 conversion through `yt-dlp` postprocessors;
- file-size checks;
- cleanup of temporary folders.

This layer should be usable from tests or future APIs without Telegram.

### Direct Audio Parser

`app/audio_parser.py` owns:

- loading a public web page with `requests`;
- parsing HTML with BeautifulSoup;
- finding direct audio URLs;
- creating safe filenames.

This parser is a fallback. For popular platforms, `yt-dlp` remains the primary method.

## 7. Runtime And Dependencies

Target runtime:

```text
Python 3.12 or 3.13
FFmpeg and FFprobe
Linux server with systemd
```

Python dependencies:

```text
aiogram
python-dotenv
yt-dlp
requests
beautifulsoup4
pytest
```

Why Python 3.12/3.13:

- Raspberry Pi currently has Python 3.13.
- Local Python 3.14 caused dependency build issues with older `pydantic-core` from the current `aiogram` stack.
- Python 3.12/3.13 is a safer target for this MVP.

## 8. Deployment Model

The bot runs on the Raspberry Pi server as a systemd service:

```text
service name: media-downloader-bot
app path: /srv/apps/media-downloader-bot
run mode: Telegram polling
```

Polling mode is used for MVP because it does not require a public HTTPS webhook.

The deploy script:

1. creates the app directory on the server;
2. uploads source files with `rsync`;
3. creates a Python virtual environment;
4. installs requirements;
5. creates/updates a systemd service;
6. starts the service.

## 9. Security Notes

The bot downloads files from user-provided URLs, so the project must treat URLs as untrusted input.

MVP protections:

- no shell interpolation of user URLs;
- downloads happen inside generated temporary folders;
- file size is checked before sending;
- `.env` is ignored by git;
- Telegram token is stored outside committed files.

Future protections:

- per-user rate limits;
- per-chat allow/deny rules;
- maximum video duration;
- maximum playlist size;
- download timeout;
- server disk usage guard;
- separate worker user with restricted permissions;
- optional domain blocklist.

## 10. Legal And Platform Policy Notes

The bot should be used only for content the user has the right to download. It should not be marketed as a tool for bypassing paid access, private content, or DRM.

Some websites may block automated downloading or require login cookies. The bot should report these cases clearly instead of pretending every link can work.

## 11. Success Criteria For MVP

The MVP is successful when:

- the bot starts automatically after server reboot;
- `/start` works;
- a YouTube link can be analyzed;
- at least one video quality can be downloaded and returned;
- MP3 audio conversion works;
- temporary files are cleaned after sending;
- errors are understandable to a non-technical user;
- a new developer can run tests locally and understand the file structure.
