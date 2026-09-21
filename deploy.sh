#!/usr/bin/env bash
set -euo pipefail

REMOTE="${REMOTE:-rpi}"
APP_NAME="${APP_NAME:-media-downloader-bot}"
REMOTE_DIR="${REMOTE_DIR:-/srv/apps/${APP_NAME}}"
SERVICE_NAME="${SERVICE_NAME:-${APP_NAME}}"
REMOTE_USER="${REMOTE_USER:-$(ssh "${REMOTE:-rpi}" "whoami")}"

if ! command -v rsync >/dev/null 2>&1; then
  echo "rsync is required" >&2
  exit 1
fi

if [ ! -f .env ]; then
  echo ".env is required. Create it from .env.example first." >&2
  exit 1
fi

if ! ssh "${REMOTE}" "command -v deno >/dev/null 2>&1"; then
  echo "Deno 2.3+ is required on the server for YouTube downloads." >&2
  exit 1
fi

ssh "${REMOTE}" "sudo install -d -o '${REMOTE_USER}' -g '${REMOTE_USER}' -m 0755 '${REMOTE_DIR}'"
if ! ssh "${REMOTE}" "test -f '${REMOTE_DIR}/.env'"; then
  rsync -az .env "${REMOTE}:${REMOTE_DIR}/.env"
  ssh "${REMOTE}" "chmod 600 '${REMOTE_DIR}/.env'"
fi

rsync -az --delete \
  --exclude ".venv" \
  --exclude ".venv.*" \
  --exclude ".env" \
  --exclude "__pycache__" \
  --exclude ".pytest_cache" \
  --exclude "deploy" \
  --exclude "downloads" \
  --exclude "logs" \
  --exclude "shared_downloads" \
  --exclude "telegram-bot-api-data" \
  --exclude "telegram-bot-api.env" \
  --exclude "*.pyc" \
  ./ "${REMOTE}:${REMOTE_DIR}/"

ssh "${REMOTE}" "cd '${REMOTE_DIR}' && \
  python3 -m venv .venv && \
  . .venv/bin/activate && \
  pip install --upgrade pip wheel && \
  pip install -r requirements.txt"

ssh "${REMOTE}" "cd '${REMOTE_DIR}' && \
  mkdir -p downloads shared_downloads logs && \
  sudo chown -R '${REMOTE_USER}:${REMOTE_USER}' downloads shared_downloads logs .venv"

ssh "${REMOTE}" "if [ -d '${REMOTE_DIR}/telegram-bot-api-data' ]; then \
  BOT_USER=\$(whoami); \
  sudo mkdir -p /var/lib; \
  sudo ln -sfn '${REMOTE_DIR}/telegram-bot-api-data' /var/lib/telegram-bot-api; \
  sudo chown -R 101:101 '${REMOTE_DIR}/telegram-bot-api-data'; \
  sudo find '${REMOTE_DIR}/telegram-bot-api-data' -type d -exec chmod 700 {} \\; ; \
  sudo find '${REMOTE_DIR}/telegram-bot-api-data' -type f -exec chmod 600 {} \\; ; \
  if command -v setfacl >/dev/null 2>&1; then \
    sudo setfacl -R -m u:\${BOT_USER}:rX '${REMOTE_DIR}/telegram-bot-api-data'; \
    sudo setfacl -R -m u:101:rwX '${REMOTE_DIR}/telegram-bot-api-data'; \
    sudo setfacl -R -d -m u:\${BOT_USER}:rX '${REMOTE_DIR}/telegram-bot-api-data'; \
    sudo setfacl -R -d -m u:101:rwX '${REMOTE_DIR}/telegram-bot-api-data'; \
  else \
    sudo find '${REMOTE_DIR}/telegram-bot-api-data' -type d -exec chmod 755 {} \\; ; \
    sudo find '${REMOTE_DIR}/telegram-bot-api-data' -type f -exec chmod 644 {} \\; ; \
  fi; \
fi"

ssh "${REMOTE}" "cat > /tmp/${SERVICE_NAME}.service <<'SERVICE'
[Unit]
Description=Telegram Media Downloader Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${REMOTE_USER}
Group=${REMOTE_USER}
WorkingDirectory=${REMOTE_DIR}
EnvironmentFile=${REMOTE_DIR}/.env
ExecStart=${REMOTE_DIR}/.venv/bin/python -m app
Restart=always
RestartSec=5
TimeoutStopSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=full
ReadWritePaths=${REMOTE_DIR}
RestrictSUIDSGID=true
LockPersonality=true

[Install]
WantedBy=multi-user.target
SERVICE
sudo mv /tmp/${SERVICE_NAME}.service /etc/systemd/system/${SERVICE_NAME}.service && \
sudo systemctl daemon-reload && \
sudo systemctl enable '${SERVICE_NAME}' && \
sudo systemctl restart '${SERVICE_NAME}' && \
sudo systemctl status '${SERVICE_NAME}' --no-pager -l"
