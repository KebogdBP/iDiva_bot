# Large Telegram Uploads

## Why Large Files Fail

The public Telegram Bot API endpoint at `https://api.telegram.org` limits bot uploads to about 50 MB.
When the bot tries to send a larger file, Telegram can return `Request Entity Too Large`.

To make the server upload large files back into the chat, run a local Telegram Bot API server and point the bot to it.
Telegram documents local Bot API mode as supporting uploads up to 2000 MB.

## Required Telegram Credentials

Local Bot API server requires:

- `TELEGRAM_API_ID`
- `TELEGRAM_API_HASH`

They are created at `https://my.telegram.org` under API development tools.
Do not commit these values to Git.

## Server Environment

For iDiva Bot, set:

```bash
TELEGRAM_API_BASE_URL=http://127.0.0.1:8081
TELEGRAM_UPLOAD_LIMIT_MB=1900
```

`TELEGRAM_UPLOAD_LIMIT_MB` is the maximum file size the bot tries to send into Telegram chat.
Every video sent with Telegram's player is checked for H.264/AAC compatibility, square pixels,
and rotation metadata. Compatible videos are passed through unchanged; only incompatible videos
are normalized with FFmpeg so Telegram preserves their display proportions.

Keep the existing proxy for media platforms:

```bash
OUTBOUND_PROXY_URL=http://127.0.0.1:10810
```

When `TELEGRAM_API_BASE_URL` is set, the bot talks to the local Bot API directly and does not proxy Telegram API requests through Xray.

## Docker Run Example

Use a Telegram Bot API Docker image that supports arm64 on Raspberry Pi.

```bash
docker run -d \
  --name idiva-telegram-bot-api \
  --restart unless-stopped \
  -e TELEGRAM_API_ID="$TELEGRAM_API_ID" \
  -e TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  -p 127.0.0.1:8081:8081 \
  -v /srv/apps/media-downloader-bot/telegram-bot-api-data:/data \
  ragnarok22/telegram-bot-api-docker
```

On the production VPS, `idiva-telegram-api.service` supervises this container through
`docker wait`. If the container exits or is stopped directly through Docker, systemd starts
it again after five seconds. The `idiva-bot.service` unit requires this supervisor so the bot
does not start before its local Telegram API.

Then check:

```bash
curl http://127.0.0.1:8081/bot$TELEGRAM_BOT_TOKEN/getMe
```

## Local File Path

In local mode, Telegram Bot API can return file paths under its container work directory,
for example `/var/lib/telegram-bot-api/<bot-token>/documents/file.docx`.
Because the bot process runs on the host, the host must see the same path.

For the current Raspberry Pi deployment, create a host symlink:

```bash
sudo mkdir -p /var/lib
sudo ln -sfn /srv/apps/media-downloader-bot/telegram-bot-api-data /var/lib/telegram-bot-api
sudo chown -R 101:101 /srv/apps/media-downloader-bot/telegram-bot-api-data
sudo find /srv/apps/media-downloader-bot/telegram-bot-api-data -type d -exec chmod 700 {} \;
sudo find /srv/apps/media-downloader-bot/telegram-bot-api-data -type f -exec chmod 600 {} \;
sudo setfacl -R -m u:kebogd:rX /srv/apps/media-downloader-bot/telegram-bot-api-data
sudo setfacl -R -d -m u:kebogd:rX /srv/apps/media-downloader-bot/telegram-bot-api-data
```

UID `101` is the `telegram-bot-api` user inside the current Docker image. The host user running
the Python bot, currently `kebogd`, only needs read access through ACL.

If ownership is set only to `kebogd`, local Telegram Bot API can fail to save new uploaded files and
return `Bad Request: wrong file_id or the file is temporarily unavailable` from `getFile`.
If the host path is missing, uploads sent to the bot can fail with `FileNotFoundError` when aiogram
tries to read the local Telegram Bot API file path.

## Fallback

If local Bot API is not configured or a file is still too large, the bot can still provide a direct download link from the server.
