from pathlib import Path

from app.telegram_files import copy_local_bot_api_path


def test_copy_local_bot_api_path_maps_absolute_api_path_to_host_storage(tmp_path: Path) -> None:
    token = "123:test"
    storage = tmp_path / "telegram"
    source_dir = storage / token / "music"
    source_dir.mkdir(parents=True)
    source = source_dir / "file_1.mp3"
    source.write_bytes(b"x" * 1024)
    destination = tmp_path / "downloads" / "audio.mp3"

    copied = copy_local_bot_api_path(
        f"/var/lib/telegram-bot-api/{token}/music/file_1.mp3",
        destination,
        root=storage,
    )

    assert copied is True
    assert destination.read_bytes() == source.read_bytes()


def test_copy_local_bot_api_path_accepts_relative_path(tmp_path: Path) -> None:
    storage = tmp_path / "telegram"
    source = storage / "123:test" / "videos" / "file_2.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video")
    destination = tmp_path / "downloads" / "video.mp4"

    copied = copy_local_bot_api_path(
        "123:test/videos/file_2.mp4",
        destination,
        root=storage,
    )

    assert copied is True
    assert destination.read_bytes() == b"video"


def test_copy_local_bot_api_path_rejects_path_outside_api_storage(tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")

    copied = copy_local_bot_api_path(
        str(outside),
        tmp_path / "out.txt",
        root=tmp_path / "telegram",
    )

    assert copied is False


def test_copy_local_bot_api_path_returns_false_when_file_is_missing(tmp_path: Path) -> None:
    copied = copy_local_bot_api_path(
        "/var/lib/telegram-bot-api/123:test/videos/missing.mp4",
        tmp_path / "out.mp4",
        root=tmp_path,
    )

    assert copied is False
