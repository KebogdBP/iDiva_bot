import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit


SENSITIVE_DETAIL_KEYS = {"url", "link", "token", "file_id"}


def _user_payload(user) -> dict:
    if not user:
        return {}
    return {
        "user_id": getattr(user, "id", None),
        "username": getattr(user, "username", None),
        "first_name": getattr(user, "first_name", None),
        "last_name": getattr(user, "last_name", None),
        "language_code": getattr(user, "language_code", None),
    }


def _chat_payload(chat) -> dict:
    if not chat:
        return {}
    return {
        "chat_id": getattr(chat, "id", None),
        "chat_type": getattr(chat, "type", None),
    }


def sanitize_detail(detail: dict | None = None) -> dict:
    if not detail:
        return {}
    sanitized = {}
    for key, value in detail.items():
        if value is None:
            continue
        if key in SENSITIVE_DETAIL_KEYS:
            sanitized[f"{key}_domain"] = urlsplit(str(value)).netloc or None
            continue
        sanitized[key] = value
    return sanitized


class AuditLogger:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()

    async def log(
        self,
        action: str,
        *,
        user=None,
        chat=None,
        status: str = "ok",
        detail: dict | None = None,
    ) -> None:
        event = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "action": action,
            "status": status,
            **_user_payload(user),
            **_chat_payload(chat),
            "detail": sanitize_detail(detail),
        }
        await asyncio.to_thread(self._write, event)

    def _write(self, event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock, self.path.open("a", encoding="utf-8") as file:
            file.write(line)
