import asyncio
import json
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import quote

from aiohttp import web


TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,}$")
METADATA_FILE = ".metadata.json"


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
        filename = f"download-{path.name}" if path.name == METADATA_FILE else path.name
        shared_path = token_dir / filename
        shutil.copy2(path, shared_path)
        expires_at = time.time() + self.ttl_seconds
        (token_dir / METADATA_FILE).write_text(
            json.dumps({"filename": filename, "title": title, "expires_at": expires_at}),
            encoding="utf-8",
        )
        async with self._lock:
            self._files[token] = SharedFile(
                path=shared_path.resolve(),
                title=title,
                expires_at=expires_at,
            )
        return token

    async def get(self, token: str) -> SharedFile | None:
        if not TOKEN_RE.fullmatch(token):
            return None
        async with self._lock:
            item = self._files.get(token) or self._load_from_disk(token)
            if not item:
                return None
            if item.expires_at <= time.time() or not item.path.exists():
                self._files.pop(token, None)
                shutil.rmtree(item.path.parent, ignore_errors=True)
                return None
            self._files[token] = item
            return item

    async def cleanup_expired(self) -> None:
        now = time.time()
        expired: list[SharedFile] = []
        async with self._lock:
            for item in self._load_all_from_disk().values():
                token = item.path.parent.name
                self._files.setdefault(token, item)
            for token, item in list(self._files.items()):
                if item.expires_at <= now or not item.path.exists():
                    expired.append(item)
                    self._files.pop(token, None)
        for item in expired:
            shutil.rmtree(item.path.parent, ignore_errors=True)

    def _load_from_disk(self, token: str) -> SharedFile | None:
        token_dir = (self.storage_dir / token).resolve()
        if not token_dir.is_relative_to(self.storage_dir):
            return None
        metadata_path = token_dir / METADATA_FILE
        if not metadata_path.exists():
            return None
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            file_path = (token_dir / metadata["filename"]).resolve()
            if not file_path.is_relative_to(token_dir):
                return None
            return SharedFile(
                path=file_path,
                title=str(metadata.get("title") or file_path.stem),
                expires_at=float(metadata["expires_at"]),
            )
        except Exception:
            return None

    def _load_all_from_disk(self) -> dict[str, SharedFile]:
        loaded = {}
        for token_dir in self.storage_dir.iterdir():
            if token_dir.is_dir() and TOKEN_RE.fullmatch(token_dir.name):
                item = self._load_from_disk(token_dir.name)
                if item:
                    loaded[token_dir.name] = item
        return loaded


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
