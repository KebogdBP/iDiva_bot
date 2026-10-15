import asyncio
import os
from pathlib import Path
from types import SimpleNamespace


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app import bot as bot_module  # noqa: E402
from app.downloader import DownloadResult, PlaylistEntry, PlaylistInfo  # noqa: E402


class FakeMessage:
    def __init__(self) -> None:
        self.edits: list[str] = []
        self.answers: list[str] = []

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append(text)

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)


class FakeCallback:
    def __init__(self, user_id: int = 700) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.message = FakeMessage()


def playlist_info(count: int = 3) -> PlaylistInfo:
    return PlaylistInfo(
        title="Test playlist",
        entries=tuple(
            PlaylistEntry(
                index=index,
                url=f"https://youtube.com/watch?v={index}",
                title=f"Track {index}",
            )
            for index in range(1, count + 1)
        ),
        total_count=count,
        truncated=False,
    )


def test_playlist_download_sends_and_cleans_each_item_before_next(
    monkeypatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class FakeDownloader:
        async def download_audio(self, url, quality, **kwargs):
            index = url.rsplit("=", 1)[1]
            events.append(f"download:{index}")
            path = tmp_path / index / f"track-{index}.mp3"
            path.parent.mkdir()
            path.write_bytes(b"audio")
            return DownloadResult(path, f"Track {index}", "audio")

        def cleanup(self, path):
            events.append(f"cleanup:{path.parent.name}")
            path.unlink()

    class FakeDelivery:
        async def send_or_share_result(self, message, result):
            assert result.path.exists()
            events.append(f"send:{result.path.parent.name}")
            return True

    async def fake_audit(*args, **kwargs):
        return None

    async def fake_done(*args, **kwargs):
        events.append("done")

    monkeypatch.setattr(bot_module, "downloader", FakeDownloader())
    monkeypatch.setattr(bot_module, "delivery", FakeDelivery())
    monkeypatch.setattr(bot_module, "audit_callback", fake_audit)
    monkeypatch.setattr(bot_module, "answer_done_if_delivered", fake_done)
    callback = FakeCallback()

    asyncio.run(bot_module.run_playlist_download(callback, playlist_info(2), "a", "128"))

    assert events == [
        "download:1",
        "send:1",
        "cleanup:1",
        "download:2",
        "send:2",
        "cleanup:2",
        "done",
    ]
    assert any("Отправлено: 2" in edit for edit in callback.message.edits)


def test_playlist_download_continues_after_one_item_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    sent: list[str] = []

    class FakeDownloader:
        async def download_video(self, url, quality, **kwargs):
            index = url.rsplit("=", 1)[1]
            if index == "2":
                raise RuntimeError("unavailable")
            path = tmp_path / index / f"video-{index}.mp4"
            path.parent.mkdir()
            path.write_bytes(b"video")
            return DownloadResult(path, f"Video {index}", "video")

        def cleanup(self, path):
            path.unlink()

    class FakeDelivery:
        async def send_or_share_result(self, message, result):
            sent.append(result.path.parent.name)
            return True

    async def fake_audit(*args, **kwargs):
        return None

    async def fake_done(*args, **kwargs):
        return None

    monkeypatch.setattr(bot_module, "downloader", FakeDownloader())
    monkeypatch.setattr(bot_module, "delivery", FakeDelivery())
    monkeypatch.setattr(bot_module, "audit_callback", fake_audit)
    monkeypatch.setattr(bot_module, "answer_done_if_delivered", fake_done)
    callback = FakeCallback(user_id=701)

    asyncio.run(bot_module.run_playlist_download(callback, playlist_info(3), "v", "720"))

    assert sent == ["1", "3"]
    assert any("Отправлено: 2" in edit for edit in callback.message.edits)
    assert any("Пропущено: 1" in edit for edit in callback.message.edits)


def test_playlist_download_cleans_current_file_when_cancelled(
    monkeypatch,
    tmp_path: Path,
) -> None:
    cleaned: list[Path] = []
    delivered: list[Path] = []
    callback = FakeCallback(user_id=702)

    class FakeDownloader:
        async def download_audio(self, url, quality, **kwargs):
            path = tmp_path / "current" / "track.mp3"
            path.parent.mkdir()
            path.write_bytes(b"audio")
            bot_module.jobs.cancel(callback.from_user.id)
            return DownloadResult(path, "Track", "audio")

        def cleanup(self, path):
            cleaned.append(path)
            path.unlink()

    class FakeDelivery:
        async def send_or_share_result(self, message, result):
            delivered.append(result.path)
            return True

    async def fake_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(bot_module, "downloader", FakeDownloader())
    monkeypatch.setattr(bot_module, "delivery", FakeDelivery())
    monkeypatch.setattr(bot_module, "audit_callback", fake_audit)

    asyncio.run(bot_module.run_playlist_download(callback, playlist_info(2), "a", "128"))

    assert len(cleaned) == 1
    assert delivered == []
    assert any("Загрузка остановлена" in edit for edit in callback.message.edits)
