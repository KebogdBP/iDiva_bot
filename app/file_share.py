import asyncio
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import quote

from aiohttp import web


@dataclass(frozen=True)
class SharedFile:
    path: Path
    title: str
    expires_at: float


class FileShareStore:
    def __init__(self, ttl_seconds: int, storage_dir: str | Path) -> None:
        self.ttl_seconds = ttl_seconds
        self.storage_dir = Path(storage_dir).resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._files: dict[str, SharedFile] = {}
        self._lock = asyncio.Lock()

    async def register(self, path: Path, title: str) -> str:
        token = token_urlsafe(24)
        token_dir = self.storage_dir / token
        token_dir.mkdir(parents=True, exist_ok=True)
        shared_path = token_dir / path.name
        shutil.copy2(path, shared_path)
        async with self._lock:
            self._files[token] = SharedFile(
                path=shared_path.resolve(),
                title=title,
                expires_at=time.time() + self.ttl_seconds,
            )
        return token

    async def get(self, token: str) -> SharedFile | None:
        async with self._lock:
            item = self._files.get(token)
            if not item:
                return None
            if item.expires_at <= time.time() or not item.path.exists():
                self._files.pop(token, None)
                shutil.rmtree(item.path.parent, ignore_errors=True)
                return None
            return item

    async def cleanup_expired(self) -> None:
        now = time.time()
        expired: list[SharedFile] = []
        async with self._lock:
            for token, item in list(self._files.items()):
                if item.expires_at <= now or not item.path.exists():
                    expired.append(item)
                    self._files.pop(token, None)
        for item in expired:
            shutil.rmtree(item.path.parent, ignore_errors=True)


def file_size_mb(path: Path) -> float:
    return path.stat().st_size / 1024 / 1024


def format_file_size(path: Path) -> str:
    size = path.stat().st_size
    if size >= 1024 * 1024 * 1024:
        return f"{size / 1024 / 1024 / 1024:.2f} GB"
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def build_download_url(public_base_url: str, token: str, filename: str) -> str:
    return f"{public_base_url.rstrip('/')}/download/{token}/{quote(filename)}"


def create_share_app(store: FileShareStore) -> web.Application:
    app = web.Application()

    async def download(request: web.Request) -> web.StreamResponse:
        item = await store.get(request.match_info["token"])
        if not item:
            raise web.HTTPNotFound(text="Download link expired or file was removed")
        return web.FileResponse(
            item.path,
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(item.path.name)}"},
        )

    app.router.add_get("/download/{token}/{filename}", download)
    return app


async def start_file_share_server(host: str, port: int, store: FileShareStore) -> web.AppRunner:
    runner = web.AppRunner(create_share_app(store))
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    return runner


async def cleanup_expired_loop(store: FileShareStore, interval_seconds: int = 300) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        await store.cleanup_expired()
