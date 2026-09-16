import asyncio
import importlib
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace


class FakeMessage:
    def __init__(self) -> None:
        self.answers: list[str] = []
        self.audio_paths: list[Path] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)

    async def answer_audio(self, file, caption: str) -> None:
        self.audio_paths.append(Path(file.path))
        self.answers.append(caption)


def import_bot_module(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("FILE_SHARE_DIR", str(tmp_path / "shared"))
    sys.modules.pop("app.bot", None)
    return importlib.import_module("app.bot")


def test_send_or_share_result_reports_failure_without_public_base_url(monkeypatch, tmp_path: Path) -> None:
    async def run() -> None:
        bot = import_bot_module(monkeypatch, tmp_path)
        bot.settings = replace(bot.settings, telegram_upload_limit_mb=1, public_base_url=None)
        path = tmp_path / "large.mp4"
        path.write_bytes(b"x" * 2 * 1024 * 1024)
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Large", kind="video")

        delivered = await bot.send_or_share_result(message, result)
        await bot.answer_done_if_delivered(message, delivered)

        assert delivered is False
        assert any("Прямая ссылка не настроена" in answer for answer in message.answers)
        assert "Готово." not in message.answers

    asyncio.run(run())


def test_send_or_share_result_reports_success_for_small_audio(monkeypatch, tmp_path: Path) -> None:
    async def run() -> None:
        bot = import_bot_module(monkeypatch, tmp_path)
        bot.settings = replace(bot.settings, telegram_upload_limit_mb=49)
        path = tmp_path / "small.mp3"
        path.write_bytes(b"x" * 1024)
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Small", kind="audio")

        delivered = await bot.send_or_share_result(message, result)
        await bot.answer_done_if_delivered(message, delivered)

        assert delivered is True
        assert message.audio_paths == [path]
        assert "Готово." in message.answers

    asyncio.run(run())
