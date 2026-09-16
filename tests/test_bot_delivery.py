import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.delivery import DeliveryService, answer_done_if_delivered
from app.file_share import FileShareStore


class FakeMessage:
    def __init__(self) -> None:
        self.answers: list[str] = []
        self.audio_paths: list[Path] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)

    async def answer_audio(self, file, caption: str) -> None:
        self.audio_paths.append(Path(file.path))
        self.answers.append(caption)


def make_delivery(tmp_path: Path) -> DeliveryService:
    settings = Settings(
        telegram_bot_token="123:test",
        file_share_dir=str(tmp_path / "shared"),
    )
    store = FileShareStore(ttl_seconds=settings.file_share_ttl_hours * 3600, storage_dir=settings.file_share_dir)
    return DeliveryService(settings, store)


def test_send_or_share_result_reports_failure_without_public_base_url(monkeypatch, tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        service.settings = replace(service.settings, telegram_upload_limit_mb=1, public_base_url=None)
        path = tmp_path / "large.mp4"
        path.write_bytes(b"x" * 2 * 1024 * 1024)
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Large", kind="video")

        delivered = await service.send_or_share_result(message, result)
        await answer_done_if_delivered(message, delivered)

        assert delivered is False
        assert any("Прямая ссылка не настроена" in answer for answer in message.answers)
        assert "Готово." not in message.answers

    asyncio.run(run())


def test_send_or_share_result_reports_success_for_small_audio(monkeypatch, tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        service.settings = replace(service.settings, telegram_upload_limit_mb=49)
        path = tmp_path / "small.mp3"
        path.write_bytes(b"x" * 1024)
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Small", kind="audio")

        delivered = await service.send_or_share_result(message, result)
        await answer_done_if_delivered(message, delivered)

        assert delivered is True
        assert message.audio_paths == [path]
        assert "Готово." in message.answers

    asyncio.run(run())
