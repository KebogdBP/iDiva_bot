import asyncio
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

import yt_dlp
import requests

from .audio_parser import DirectAudioFile, find_direct_audio_links


URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


@dataclass(frozen=True)
class MediaInfo:
    url: str
    title: str
    duration: int | None
    is_playlist: bool


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    title: str
    kind: str


def extract_first_url(text: str) -> str | None:
    match = URL_RE.search(text)
    return match.group(0).strip() if match else None


def clean_single_video_url(url: str) -> str:
    url = re.sub(r"([&?])list=[^&]+", "", url)
    url = re.sub(r"([&?])start_radio=[^&]+", "", url)
    url = re.sub(r"([&?])index=[^&]+", "", url)
    return url.rstrip("?&")


def safe_name(value: str, fallback: str = "media") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip()
    return cleaned[:120] or fallback


def format_time(seconds: int | None) -> str:
    if seconds is None:
        return "неизвестно"
    h, m, s = int(seconds) // 3600, int(seconds) % 3600 // 60, int(seconds) % 60
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _base_opts() -> dict:
    opts: dict = {
        "retries": 5,
        "fragment_retries": 5,
        "quiet": True,
        "no_warnings": True,
    }
    for runtime in ("deno", "node", "bun", "qjs"):
        runtime_path = shutil.which(runtime)
        if runtime_path:
            opts["js_runtimes"] = {runtime: {"path": runtime_path}}
            opts["remote_components"] = ["ejs:github"]
            break
    return opts


class Downloader:
    def __init__(self, download_dir: str, max_file_mb: int) -> None:
        self.download_dir = Path(download_dir)
        self.max_file_mb = max_file_mb
        self.download_dir.mkdir(parents=True, exist_ok=True)

    async def analyze(self, url: str) -> MediaInfo:
        return await asyncio.to_thread(self._analyze_sync, url)

    async def download_video(self, url: str, quality: str) -> DownloadResult:
        return await asyncio.to_thread(self._download_video_sync, url, quality)

    async def download_audio(self, url: str, quality: str) -> DownloadResult:
        return await asyncio.to_thread(self._download_audio_sync, url, quality)

    async def find_direct_audio(self, url: str) -> tuple[list[DirectAudioFile], str]:
        return await asyncio.to_thread(find_direct_audio_links, url)

    async def download_direct_audio(self, file: DirectAudioFile) -> DownloadResult:
        return await asyncio.to_thread(self._download_direct_audio_sync, file)

    def assert_sendable(self, path: Path) -> None:
        size_mb = path.stat().st_size / 1024 / 1024
        if size_mb > self.max_file_mb:
            raise RuntimeError(f"Файл получился слишком большим: {size_mb:.1f} MB")

    def cleanup(self, path: Path) -> None:
        try:
            workdir = path.parent
            if workdir.is_relative_to(self.download_dir.resolve()):
                shutil.rmtree(workdir, ignore_errors=True)
        except Exception:
            pass

    def _analyze_sync(self, url: str) -> MediaInfo:
        opts = {**_base_opts(), "extract_flat": "in_playlist", "noplaylist": False}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = info.get("entries") if isinstance(info, dict) else None
        is_playlist = bool(entries)
        title = info.get("title") or info.get("playlist_title") or "Медиа"
        duration = info.get("duration")
        return MediaInfo(url=url, title=title, duration=duration, is_playlist=is_playlist)

    def _download_video_sync(self, url: str, quality: str) -> DownloadResult:
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        clean_url = clean_single_video_url(url)
        height = quality if quality != "best" else None
        if height:
            fmt = f"bestvideo[ext=mp4][height<={height}]+bestaudio[ext=m4a]/best[ext=mp4][height<={height}]/best[height<={height}]"
        else:
            fmt = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        opts = {
            **_base_opts(),
            "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
            "format": fmt,
            "merge_output_format": "mp4",
            "noplaylist": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(clean_url, download=True)
            filename = Path(ydl.prepare_filename(info)).with_suffix(".mp4")
        if not filename.exists():
            files = sorted(workdir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not files:
                raise RuntimeError("Файл не был создан")
            filename = files[0]
        self.assert_sendable(filename)
        return DownloadResult(filename, info.get("title", "video"), "video")

    def _download_audio_sync(self, url: str, quality: str) -> DownloadResult:
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        clean_url = clean_single_video_url(url)
        if quality == "original":
            opts = {
                **_base_opts(),
                "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
                "format": "bestaudio/best",
                "noplaylist": True,
            }
        else:
            opts = {
                **_base_opts(),
                "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
                "format": "bestaudio/best",
                "noplaylist": True,
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }],
            }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(clean_url, download=True)
        files = sorted(workdir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            raise RuntimeError("Аудиофайл не был создан")
        filename = files[0]
        self.assert_sendable(filename)
        return DownloadResult(filename, info.get("title", "audio"), "audio")

    def _download_direct_audio_sync(self, file: DirectAudioFile) -> DownloadResult:
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / safe_name(file.filename, "audio.mp3")
        response = requests.get(
            file.url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": file.url},
            stream=True,
            timeout=60,
        )
        response.raise_for_status()
        with path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 128):
                if chunk:
                    handle.write(chunk)
        if path.stat().st_size < 10 * 1024:
            raise RuntimeError("Файл слишком маленький или пустой")
        self.assert_sendable(path)
        return DownloadResult(path, file.title, "audio")
