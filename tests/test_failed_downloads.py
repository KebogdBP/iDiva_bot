import asyncio
from pathlib import Path
from types import SimpleNamespace

from app.failed_downloads import FailedDownloadStore


def test_failed_download_store_survives_restart_and_removes_delivered(tmp_path: Path):
    path = tmp_path / "failed.json"
    store = FailedDownloadStore(path)
    request_id = store.add(chat_id=10, user_id=20, url="https://example.org/video",
                           kind="video", quality="720")
    restarted = FailedDownloadStore(path)
    assert restarted.due(now=10**12)[0]["id"] == request_id
    assert path.stat().st_mode & 0o077 == 0
    restarted.complete(request_id)
    assert store.due(now=10**12) == []


def test_failed_download_is_queued_only_for_retryable_error(monkeypatch, tmp_path: Path):
    from app import bot as bot_module

    store = FailedDownloadStore(tmp_path / "failed.json")
    monkeypatch.setattr(bot_module, "failed_downloads", store)
    message = SimpleNamespace(chat=SimpleNamespace(id=10))
    bot_module.remember_failed_download(
        message, 20, "https://youtube.com/watch?v=abc", "video", "720", None,
        Exception("Sign in to confirm you're not a bot"),
    )
    bot_module.remember_failed_download(
        message, 20, "https://rutube.ru/video/abc", "video", "720", None,
        Exception("Видео недоступно по решению правообладателя"),
    )
    assert len(store.due(now=10**12)) == 1


def test_retry_delivers_file_and_removes_request(monkeypatch, tmp_path: Path):
    from app import bot as bot_module

    store = FailedDownloadStore(tmp_path / "failed.json")
    request_id = store.add(chat_id=10, user_id=20, url="https://example.org/video",
                           kind="video", quality="720")
    items = store._read()
    items[0]["next_attempt"] = 0
    store._write(items)
    monkeypatch.setattr(bot_module, "failed_downloads", store)
    result_path = tmp_path / "video.mp4"
    result_path.write_bytes(b"video")
    calls = []

    class Downloader:
        async def download_video(self, *args, **kwargs):
            return SimpleNamespace(path=result_path, kind="video", title="Video")

        def cleanup(self, path):
            calls.append("cleanup")

    class Delivery:
        async def send_or_share_result(self, chat, result):
            calls.append((chat.chat_id, result.title))
            return True

    async def send_message(chat_id, text, **kwargs):
        calls.append((chat_id, text))

    async def stop_after_first_iteration(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(bot_module, "downloader", Downloader())
    monkeypatch.setattr(bot_module, "delivery", Delivery())
    monkeypatch.setattr(bot_module.bot, "send_message", send_message)
    monkeypatch.setattr(bot_module.asyncio, "sleep", stop_after_first_iteration)
    try:
        asyncio.run(bot_module.retry_failed_downloads_loop())
    except asyncio.CancelledError:
        pass
    assert store.due(now=10**12) == []
    assert calls[0] == (10, "Video")
    assert calls[-1] == "cleanup"
