from pathlib import Path
from types import SimpleNamespace

from app.telegram_files import copy_local_bot_api_file


def test_copy_local_bot_api_file_finds_recent_file_by_size_and_suffix(tmp_path: Path) -> None:
    token = "123:test"
    storage = tmp_path / "telegram"
    source_dir = storage / token / "music"
    source_dir.mkdir(parents=True)
    source = source_dir / "file_1.mp3"
    source.write_bytes(b"x" * 1024)
    destination = tmp_path / "downloads" / "audio.mp3"
    telegram_file = SimpleNamespace(file_size=1024, file_name="upload.mp3")

    copied = copy_local_bot_api_file(token, telegram_file, destination, root=storage)

    assert copied is True
    assert destination.read_bytes() == source.read_bytes()


def test_copy_local_bot_api_file_returns_false_without_match(tmp_path: Path) -> None:
    telegram_file = SimpleNamespace(file_size=1024, file_name="upload.mp3")

    assert copy_local_bot_api_file("123:test", telegram_file, tmp_path / "out.mp3", root=tmp_path) is False
