"""Persistent retry records for media requests that could not be delivered."""

import json
import os
import time
import uuid
from pathlib import Path


class FailedDownloadStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, items: list[dict]) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, self.path)

    def add(self, *, chat_id: int, user_id: int, url: str, kind: str,
            quality: str, trim: dict | None = None) -> str:
        items = self._read()
        if len(items) >= 1000:
            raise RuntimeError("Failed download queue is full")
        request_id = uuid.uuid4().hex
        items.append({"id": request_id, "chat_id": chat_id, "user_id": user_id,
                      "url": url, "kind": kind, "quality": quality, "trim": trim,
                      "created": time.time(), "next_attempt": time.time() + 3600,
                      "attempts": 0})
        self._write(items)
        return request_id

    def due(self, now: float | None = None) -> list[dict]:
        current = time.time() if now is None else now
        return [item for item in self._read() if item["next_attempt"] <= current]

    def complete(self, request_id: str) -> None:
        self._write([item for item in self._read() if item["id"] != request_id])

    def defer(self, request_id: str, now: float | None = None) -> None:
        current = time.time() if now is None else now
        items = self._read()
        for item in items:
            if item["id"] == request_id:
                item["attempts"] += 1
                item["next_attempt"] = current + 6 * 3600
        self._write(items)
