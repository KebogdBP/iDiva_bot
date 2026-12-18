import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendAudio, SendVideo

from app.config import Settings
from app.delivery import (
    RETURN_TO_SOURCE_CALLBACK,
    DeliveryService,
    answer_done_if_delivered,
)
from app.file_share import FileShareStore


class FakeMessage:
    def __init__(self) -> None:
        self.answers: list[str] = []
        self.audio_paths: list[Path] = []
        self.audio_options: list[dict] = []
        self.video_paths: list[Path] = []
        self.video_options: list[dict] = []
        self.document_paths: list[Path] = []
        self.reply_markups = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)
        self.reply_markups.append(kwargs.get("reply_markup"))

    async def answer_audio(self, file, caption: str, **kwargs) -> None:
        self.audio_paths.append(Path(file.path))
        self.audio_options.append(kwargs)
        self.answers.append(caption)

    async def answer_video(self, file, caption: str, **kwargs) -> None:
        self.video_paths.append(Path(file.path))
        self.video_options.append(kwargs)
        self.answers.append(caption)

    async def answer_document(self, file, caption: str) -> None:
        self.document_paths.append(Path(file.path))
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
        assert not any("Готово" in answer for answer in message.answers)
        assert "✨ Бросай новую ссылку" not in message.answers
        assert all(markup is None for markup in message.reply_markups)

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
        assert "✨ Бросай новую ссылку" in message.answers
        assert message.reply_markups[-1] is None

    asyncio.run(run())


def test_converted_wav_is_offered_to_telegram_audio_player(tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        path = tmp_path / "converted.wav"
        path.write_bytes(b"wave")
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Converted WAV", kind="audio")

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.audio_paths == [path]
        assert message.document_paths == []

    asyncio.run(run())


def test_media_cover_is_passed_to_telegram_as_thumbnail(tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        media = tmp_path / "covered.mp3"
        cover = tmp_path / "cover.jpg"
        media.write_bytes(b"audio")
        cover.write_bytes(b"image")
        message = FakeMessage()
        result = SimpleNamespace(path=media, title="Covered", kind="audio", thumbnail=cover)

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.audio_paths == [media]
        assert Path(message.audio_options[0]["thumbnail"].path) == cover

    asyncio.run(run())


def test_converted_webm_is_offered_to_telegram_video_player(tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        path = tmp_path / "converted.webm"
        path.write_bytes(b"webm")
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Converted WebM", kind="video")

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.video_paths == [path]
        assert message.video_options == [{"supports_streaming": True}]
        assert message.document_paths == []

    asyncio.run(run())


def test_done_message_can_offer_return_to_same_source() -> None:
    async def run() -> None:
        message = FakeMessage()

        await answer_done_if_delivered(message, True, reuse_source=True)

        assert message.answers == ["✨ Бросай новую ссылку"]
        markup = message.reply_markups[-1]
        assert markup.inline_keyboard[0][0].callback_data == RETURN_TO_SOURCE_CALLBACK
        assert "этой ссылке" in markup.inline_keyboard[0][0].text

    asyncio.run(run())


def test_send_or_share_result_sends_large_video_with_player(tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        service.settings = replace(
            service.settings,
            telegram_upload_limit_mb=10,
            public_base_url="http://192.168.1.102:8088",
        )
        path = tmp_path / "large.mp4"
        path.write_bytes(b"x" * 2 * 1024 * 1024)
        message = FakeMessage()
        result = SimpleNamespace(path=path, title="Large", kind="video")

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.video_paths == [path]
        assert message.video_options == [{"supports_streaming": True}]
        assert message.document_paths == []
        assert all("Ссылка будет доступна" not in answer for answer in message.answers)

    asyncio.run(run())


def test_send_video_passes_original_dimensions_to_telegram(tmp_path: Path) -> None:
    async def run() -> None:
        service = make_delivery(tmp_path)
        path = tmp_path / "widescreen.mp4"
        path.write_bytes(b"video")
        message = FakeMessage()
        result = SimpleNamespace(
            path=path,
            title="Widescreen",
            kind="video",
            width=1920,
            height=1080,
        )

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.video_options == [{
            "supports_streaming": True,
            "width": 1920,
            "height": 1080,
        }]

    asyncio.run(run())


def test_send_or_share_result_falls_back_to_document_when_video_is_rejected(tmp_path: Path) -> None:
    class RejectingVideoMessage(FakeMessage):
        async def answer_video(self, file, caption: str, **kwargs) -> None:
            raise TelegramBadRequest(
                method=SendVideo(chat_id=1, video="rejected"),
                message="Bad Request: VIDEO_CONTENT_TYPE_INVALID",
            )

    async def run() -> None:
        service = make_delivery(tmp_path)
        path = tmp_path / "unsupported.mp4"
        path.write_bytes(b"x" * 1024)
        message = RejectingVideoMessage()
        result = SimpleNamespace(path=path, title="Unsupported", kind="video")

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.video_paths == []
        assert message.document_paths == [path]

    asyncio.run(run())


def test_send_or_share_result_falls_back_to_document_when_audio_is_rejected(tmp_path: Path) -> None:
    class RejectingAudioMessage(FakeMessage):
        async def answer_audio(self, file, caption: str, **kwargs) -> None:
            raise TelegramBadRequest(
                method=SendAudio(chat_id=1, audio="rejected"),
                message="Bad Request: wrong type of the web page content",
            )

    async def run() -> None:
        service = make_delivery(tmp_path)
        path = tmp_path / "unsupported.flac"
        path.write_bytes(b"flac")
        message = RejectingAudioMessage()
        result = SimpleNamespace(path=path, title="Unsupported", kind="audio")

        delivered = await service.send_or_share_result(message, result)

        assert delivered is True
        assert message.audio_paths == []
        assert message.document_paths == [path]

    asyncio.run(run())
