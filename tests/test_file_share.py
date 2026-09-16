import asyncio
import time
from pathlib import Path

from app.file_share import FileShareStore, build_download_url, file_size_mb, format_file_size


def test_build_download_url_escapes_filename() -> None:
    url = build_download_url("http://192.168.1.102:8088/", "token", "my file.mp4")

    assert url == "http://192.168.1.102:8088/download/token/my%20file.mp4"


def test_file_size_helpers(tmp_path: Path) -> None:
    path = tmp_path / "file.bin"
    path.write_bytes(b"x" * 2048)

    assert file_size_mb(path) == 2048 / 1024 / 1024
    assert format_file_size(path) == "2.0 KB"


def test_file_share_store_copies_file_and_expires(tmp_path: Path) -> None:
    async def run() -> None:
        source = tmp_path / "source.mp4"
        source.write_bytes(b"video")
        store = FileShareStore(ttl_seconds=3600, storage_dir=tmp_path / "shared")

        token = await store.register(source, "Video")
        shared = await store.get(token)

        assert shared is not None
        assert shared.path != source
        assert shared.path.exists()
        assert shared.path.read_bytes() == b"video"
        assert source.exists()

    asyncio.run(run())


def test_file_share_store_restores_file_from_disk(tmp_path: Path) -> None:
    async def run() -> None:
        source = tmp_path / "source.mp4"
        source.write_bytes(b"video")
        storage_dir = tmp_path / "shared"
        first_store = FileShareStore(ttl_seconds=3600, storage_dir=storage_dir)

        token = await first_store.register(source, "Video")
        restored_store = FileShareStore(ttl_seconds=3600, storage_dir=storage_dir)
        shared = await restored_store.get(token)

        assert shared is not None
        assert shared.title == "Video"
        assert shared.path.read_bytes() == b"video"

    asyncio.run(run())


def test_file_share_store_preserves_file_named_like_metadata(tmp_path: Path) -> None:
    async def run() -> None:
        source = tmp_path / ".metadata.json"
        source.write_bytes(b"real file")
        store = FileShareStore(ttl_seconds=3600, storage_dir=tmp_path / "shared")

        token = await store.register(source, "Metadata Named File")
        shared = await store.get(token)

        assert shared is not None
        assert shared.path.name == "download-.metadata.json"
        assert shared.path.read_bytes() == b"real file"

    asyncio.run(run())


def test_file_share_store_rejects_invalid_token(tmp_path: Path) -> None:
    async def run() -> None:
        store = FileShareStore(ttl_seconds=3600, storage_dir=tmp_path / "shared")

        assert await store.get("../bad") is None

    asyncio.run(run())


def test_file_share_store_removes_expired_files(tmp_path: Path) -> None:
    async def run() -> None:
        source = tmp_path / "source.mp4"
        source.write_bytes(b"video")
        store = FileShareStore(ttl_seconds=3600, storage_dir=tmp_path / "shared")

        token = await store.register(source, "Video")
        shared = await store.get(token)
        assert shared is not None

        store._files[token] = shared.__class__(path=shared.path, title=shared.title, expires_at=time.time() - 1)

        assert await store.get(token) is None
        assert not shared.path.parent.exists()

    asyncio.run(run())
