import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app import bot as bot_module  # noqa: E402
from app.audio_parser import DirectAudioFile  # noqa: E402
from app.downloader import DownloadResult, TrimRequest  # noqa: E402


class FakeMessage:
    def __init__(self, user_id: int = 900) -> None:
        self.from_user = SimpleNamespace(id=user_id, username=f"user{user_id}")
        self.chat = SimpleNamespace(id=user_id, type="private")
        self.answers: list[str] = []
        self.edits: list[str] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append(text)


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def log(self, action, *, user, chat, status, detail) -> None:
        self.events.append({
            "action": action,
            "user": user,
            "chat": chat,
            "status": status,
            "detail": detail,
        })


class FakeDelivery:
    async def send_or_share_result(self, message, result) -> bool:
        assert result.path.exists()
        return True


class FakeCallback:
    def __init__(self, user_id: int, message: FakeMessage) -> None:
        self.from_user = SimpleNamespace(id=user_id, username=f"user{user_id}")
        self.message = message
        self.data = "direct:0"
        self.answered = False

    async def answer(self) -> None:
        self.answered = True


async def no_status_updates(*args, **kwargs) -> None:
    return None


async def no_done_message(*args, **kwargs) -> None:
    return None


@pytest.mark.parametrize("kind", ["video", "audio", "gif"])
def test_single_media_download_audits_start_and_delivery(
    monkeypatch,
    tmp_path: Path,
    kind: str,
) -> None:
    user_id = {"video": 901, "audio": 902, "gif": 903}[kind]
    extension = {"video": ".mp4", "audio": ".mp3", "gif": ".gif"}[kind]
    path = tmp_path / f"result{extension}"
    actor = SimpleNamespace(id=user_id, username=f"actor{user_id}")
    message = FakeMessage(user_id=9999)  # Callback messages are authored by the bot.
    captured_audit = FakeAudit()
    cleaned: list[Path] = []

    class FakeDownloader:
        async def download_video(self, *args, **kwargs):
            path.write_bytes(b"video")
            return DownloadResult(path, "Test video", "video")

        async def download_audio(self, *args, **kwargs):
            path.write_bytes(b"audio")
            return DownloadResult(path, "Test audio", "audio")

        async def download_gif(self, *args, **kwargs):
            path.write_bytes(b"gif")
            return DownloadResult(path, "Test GIF", "gif")

        def cleanup(self, result_path: Path) -> None:
            cleaned.append(result_path)
            result_path.unlink()

    monkeypatch.setattr(bot_module, "audit", captured_audit)
    monkeypatch.setattr(bot_module, "downloader", FakeDownloader())
    monkeypatch.setattr(bot_module, "delivery", FakeDelivery())
    monkeypatch.setattr(bot_module, "update_status_message", no_status_updates)
    monkeypatch.setattr(bot_module, "answer_done_if_delivered", no_done_message)

    url = "https://youtube.com/watch?v=private-id"
    if kind == "video":
        operation = bot_module.run_video_download(
            message, message, user_id, url, "720", audit_user=actor
        )
    elif kind == "audio":
        operation = bot_module.run_audio_download(
            message, message, user_id, url, "192", audit_user=actor
        )
    else:
        operation = bot_module.run_gif_download(
            message,
            message,
            user_id,
            url,
            "480",
            TrimRequest(start=10, end=15),
            audit_user=actor,
        )
    asyncio.run(operation)

    assert [event["action"] for event in captured_audit.events] == [
        "media_download_started",
        "media_download_finished",
    ]
    assert [event["status"] for event in captured_audit.events] == ["started", "ok"]
    assert all(event["user"] is actor for event in captured_audit.events)
    started, finished = captured_audit.events
    assert started["detail"]["operation_id"] == finished["detail"]["operation_id"]
    assert finished["detail"]["kind"] == kind
    assert finished["detail"]["title"] == f"Test {kind.upper() if kind == 'gif' else kind}"
    assert finished["detail"]["file_size"] > 0
    assert finished["detail"]["delivered"] is True
    assert cleaned == [path]


def test_failed_media_download_is_audited(monkeypatch) -> None:
    user_id = 904
    message = FakeMessage(user_id)
    captured_audit = FakeAudit()
    support_messages: list[tuple[int, str, dict]] = []

    class FakeBot:
        async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
            support_messages.append((chat_id, text, kwargs))

    class FailingDownloader:
        async def download_audio(self, *args, **kwargs):
            raise RuntimeError("source unavailable")

        def cleanup(self, path) -> None:
            raise AssertionError("Nothing should be cleaned")

    monkeypatch.setattr(bot_module, "audit", captured_audit)
    monkeypatch.setattr(bot_module, "downloader", FailingDownloader())
    monkeypatch.setattr(bot_module, "update_status_message", no_status_updates)
    monkeypatch.setattr(bot_module, "settings", SimpleNamespace(support_chat_id=777))
    monkeypatch.setattr(bot_module, "bot", FakeBot())

    asyncio.run(
        bot_module.run_audio_download(
            message,
            message,
            user_id,
            "https://youtube.com/watch?v=failed",
            "128",
        )
    )

    assert [event["status"] for event in captured_audit.events] == ["started", "error"]
    assert captured_audit.events[-1]["detail"]["error_type"] == "RuntimeError"
    assert "source unavailable" in captured_audit.events[-1]["detail"]["error"]
    assert len(support_messages) == 1
    support_chat_id, support_text, support_options = support_messages[0]
    assert support_chat_id == 777
    assert "https://youtube.com/watch?v=failed" in support_text
    assert "@user904" in support_text
    assert "RuntimeError" in support_text
    assert "source unavailable" not in support_text
    assert support_options["disable_web_page_preview"] is True
    assert "передала ссылку техподдержке" in message.answers[-1]


def test_direct_audio_download_is_audited(monkeypatch, tmp_path: Path) -> None:
    user_id = 905
    path = tmp_path / "track.mp3"
    message = FakeMessage(user_id=9999)
    callback = FakeCallback(user_id, message)
    captured_audit = FakeAudit()
    item = DirectAudioFile(
        url="https://media.example.com/private/track.mp3?token=secret",
        title="Track",
        filename="track.mp3",
    )

    class FakeDownloader:
        async def download_direct_audio(self, *args, **kwargs):
            path.write_bytes(b"audio")
            return DownloadResult(path, "Track", "audio")

        def cleanup(self, result_path: Path) -> None:
            result_path.unlink()

    monkeypatch.setattr(bot_module, "audit", captured_audit)
    monkeypatch.setattr(bot_module, "downloader", FakeDownloader())
    monkeypatch.setattr(bot_module, "delivery", FakeDelivery())
    monkeypatch.setattr(bot_module, "update_status_message", no_status_updates)
    monkeypatch.setattr(bot_module, "answer_done_if_delivered", no_done_message)
    bot_module.pending_direct_audio[user_id] = [item]
    try:
        asyncio.run(bot_module.download_direct_audio(callback))
    finally:
        bot_module.pending_direct_audio.pop(user_id, None)

    assert callback.answered is True
    assert [event["status"] for event in captured_audit.events] == ["started", "ok"]
    assert all(event["user"] is callback.from_user for event in captured_audit.events)
    assert captured_audit.events[-1]["detail"]["kind"] == "direct_audio"
    assert captured_audit.events[-1]["detail"]["title"] == "Track"
    assert captured_audit.events[-1]["detail"]["delivered"] is True
