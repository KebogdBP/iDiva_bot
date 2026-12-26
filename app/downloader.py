import asyncio
import html
import json
import logging
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yt_dlp
import requests
from yt_dlp.extractor.common import InfoExtractor

from .audio_parser import DirectAudioFile, find_direct_audio_links, make_requests_proxies
from .jobs import ProgressSnapshot
from .security import validate_public_url


URL_RE = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)
TRAILING_URL_PUNCTUATION = ".,!?;:"
VALID_VIDEO_QUALITIES = {"best", "1080", "720", "480"}
VALID_AUDIO_QUALITIES = {"original", "320", "192", "128", "96", "64"}
DEFAULT_CONCURRENT_FRAGMENTS = 4
YOUTUBE_ANTIBOT_RETRY_DELAY_SECONDS = 5
MAX_SUBTITLE_TRACKS = 20
YOUTUBE_HOSTS = {"youtu.be", "youtube.com"}
VK_TRACK_HOSTS = {"vk.com", "vk.ru", "m.vk.com", "m.vk.ru", "www.vk.com", "www.vk.ru"}
VK_AUDIO_TRACK_HELP = (
    "Это ссылка на трек в VK Музыке. DIVA пока не может скачать аудио с такой страницы. "
    "Пришли аудиофайл или прямую ссылку на аудиофайл."
)
YOUTUBE_ANTIBOT_MARKERS = (
    "sign in to confirm",
    "confirm you're not a bot",
)
YOUTUBE_REGION_MARKERS = (
    "not available in your country",
    "geo-restricted",
)
AUDIO_UPLOAD_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".wma"}
VIDEO_UPLOAD_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}
VIDEO_COMPRESSION_PROFILES = {
    "720": {"height": 720, "crf": 26, "audio_bitrate": "128k"},
    "480": {"height": 480, "crf": 28, "audio_bitrate": "96k"},
    "360": {"height": 360, "crf": 30, "audio_bitrate": "64k"},
}
AUDIO_CONVERSION_PROFILES = {
    "mp3": {"extension": ".mp3", "args": ["-c:a", "libmp3lame", "-b:a", "192k"]},
    "wav": {"extension": ".wav", "args": ["-c:a", "pcm_s16le"]},
    "m4a": {"extension": ".m4a", "args": ["-c:a", "aac", "-b:a", "192k"]},
    "flac": {"extension": ".flac", "args": ["-c:a", "flac"]},
    "ogg": {"extension": ".ogg", "args": ["-c:a", "libvorbis", "-q:a", "5"]},
    "opus": {"extension": ".opus", "args": ["-c:a", "libopus", "-b:a", "128k"]},
}
VIDEO_CONVERSION_PROFILES = {
    "mp4": {
        "extension": ".mp4",
        "args": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"],
    },
    "webm": {
        "extension": ".webm",
        "args": ["-c:v", "libvpx", "-crf", "12", "-b:v", "2M", "-deadline", "realtime", "-cpu-used", "12", "-c:a", "libopus", "-b:a", "96k"],
    },
    "mov": {
        "extension": ".mov",
        "args": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"],
    },
    "mkv": {
        "extension": ".mkv",
        "args": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "160k"],
    },
}
KNOWN_MEDIA_HOSTS = {
    "facebook.com",
    "fb.watch",
    "instagram.com",
    "ok.ru",
    "rutube.ru",
    "soundcloud.com",
    "tiktok.com",
    "twitch.tv",
    "twitter.com",
    "vimeo.com",
    "vk.com",
    "vkvideo.ru",
    "x.com",
    "youtu.be",
    "youtube.com",
}


def _normalize_vk_player_metadata(value: object) -> object:
    """Make malformed optional VK subtitle metadata safe for yt-dlp.

    Some VK videos expose subtitle entries with ``"title": null``.  The VK
    extractor in yt-dlp assumes that the title is always a string and calls
    ``split`` on it before it returns the video formats.  Consequently, an
    unused broken subtitle entry can prevent the video itself from being
    downloaded.  A neutral filename is sufficient because yt-dlp only uses
    this field to infer the optional subtitle extension.
    """
    if isinstance(value, list):
        for item in value:
            _normalize_vk_player_metadata(item)
        return value
    if not isinstance(value, dict):
        return value

    params = value.get("params")
    if isinstance(params, list) and params and isinstance(params[0], dict):
        subtitles = params[0].get("subs")
        if isinstance(subtitles, list):
            for subtitle in subtitles:
                if isinstance(subtitle, dict) and not subtitle.get("title"):
                    subtitle["title"] = ".srt"

    # VK can return the player object either as parsed inline JavaScript or
    # nested inside the JSON payload of al_video.php.  Walk the JSON-shaped
    # response so both representations receive the same narrow repair.
    for item in value.values():
        _normalize_vk_player_metadata(item)
    return value


def _install_vk_subtitle_metadata_workaround() -> None:
    """Apply the VK-only workaround to regular and lazy yt-dlp extractors."""
    if getattr(InfoExtractor, "_diva_handles_unnamed_vk_subtitles", False):
        return
    original_parse_json = InfoExtractor._parse_json
    original_download_json = InfoExtractor._download_json

    def parse_json_with_safe_subtitles(self, *args, **kwargs):
        value = original_parse_json(self, *args, **kwargs)
        if self.ie_key() == "VK":
            return _normalize_vk_player_metadata(value)
        return value

    def download_json_with_safe_subtitles(self, *args, **kwargs):
        value = original_download_json(self, *args, **kwargs)
        if self.ie_key() == "VK":
            return _normalize_vk_player_metadata(value)
        return value

    InfoExtractor._parse_json = parse_json_with_safe_subtitles
    InfoExtractor._download_json = download_json_with_safe_subtitles
    InfoExtractor._diva_handles_unnamed_vk_subtitles = True


_install_vk_subtitle_metadata_workaround()


def _is_zero_rotation(value: object) -> bool:
    if value is None:
        return True
    try:
        return float(value) % 360 == 0
    except (TypeError, ValueError):
        return False


class DownloadCancelled(RuntimeError):
    pass


class UnsupportedVkAudioTrack(RuntimeError):
    pass


class YouTubeCollectionKind(StrEnum):
    PLAYLIST = "playlist"
    MIX = "mix"


@dataclass(frozen=True)
class YouTubeCollectionContext:
    kind: YouTubeCollectionKind
    list_id: str | None
    has_current_item: bool


@dataclass(frozen=True)
class MediaInfo:
    url: str
    title: str
    duration: int | None
    is_playlist: bool
    entry_count: int | None = None


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    title: str
    kind: str
    thumbnail: Path | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class UploadedMediaInfo:
    path: Path
    title: str
    kind: str


@dataclass(frozen=True)
class SubtitleTrack:
    language: str
    name: str
    automatic: bool


@dataclass(frozen=True)
class PlaylistEntry:
    index: int
    url: str
    title: str


@dataclass(frozen=True)
class PlaylistInfo:
    title: str
    entries: tuple[PlaylistEntry, ...]
    total_count: int | None
    truncated: bool


@dataclass(frozen=True)
class TrimRequest:
    start: int | None = None
    end: int | None = None

    def duration(self) -> int | None:
        if self.end is None:
            return None
        return self.end - (self.start or 0)


def extract_first_url(text: str) -> str | None:
    match = URL_RE.search(text)
    return match.group(0).rstrip(TRAILING_URL_PUNCTUATION) if match else None


def clean_single_video_url(url: str) -> str:
    parsed = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key not in {"list", "start_radio", "index", "ra"}
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def is_known_media_platform_url(url: str) -> bool:
    hostname = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(hostname == host or hostname.endswith(f".{host}") for host in KNOWN_MEDIA_HOSTS)


def is_vk_audio_track_url(url: str) -> bool:
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").rstrip(".")
    return hostname in VK_TRACK_HOSTS and re.fullmatch(r"/audio-?[0-9]+_[0-9]+/?", parsed.path) is not None


def is_youtube_url(url: str) -> bool:
    hostname = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(hostname == host or hostname.endswith(f".{host}") for host in YOUTUBE_HOSTS)


def is_youtube_antibot_error(error: BaseException) -> bool:
    message = str(error).casefold()
    return any(marker in message for marker in YOUTUBE_ANTIBOT_MARKERS)


def is_youtube_region_error(error: BaseException) -> bool:
    message = str(error).casefold()
    return any(marker in message for marker in YOUTUBE_REGION_MARKERS)


def _youtube_video_id(url: str) -> str:
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if hostname == "youtu.be" or hostname.endswith(".youtu.be"):
        return parsed.path.strip("/").split("/", 1)[0] or "unknown"
    return dict(parse_qsl(parsed.query, keep_blank_values=True)).get("v") or "unknown"


def youtube_collection_context(url: str) -> YouTubeCollectionContext | None:
    if not is_youtube_url(url):
        return None
    parsed = urlsplit(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    list_id = query.get("list") or None
    if list_id:
        kind = (
            YouTubeCollectionKind.MIX
            if list_id.upper().startswith("RD")
            else YouTubeCollectionKind.PLAYLIST
        )
        return YouTubeCollectionContext(
            kind=kind,
            list_id=list_id,
            has_current_item=bool(query.get("v")) or parsed.netloc.lower().endswith("youtu.be"),
        )

    path_parts = [part for part in parsed.path.split("/") if part]
    if path_parts and (
        path_parts[0].startswith("@")
        or path_parts[0].lower() in {"channel", "c", "user", "feed", "hashtag"}
    ):
        return YouTubeCollectionContext(
            kind=YouTubeCollectionKind.PLAYLIST,
            list_id=None,
            has_current_item=False,
        )
    return None


def is_explicit_playlist_url(url: str) -> bool:
    context = youtube_collection_context(url)
    return bool(context and not context.has_current_item)


def youtube_collection_url(url: str) -> str:
    context = youtube_collection_context(url)
    if not context:
        raise ValueError("YouTube collection was not found in URL")
    if context.kind == YouTubeCollectionKind.MIX or not context.list_id:
        return url
    return f"https://www.youtube.com/playlist?list={context.list_id}"


def single_item_url(url: str) -> str:
    return url if is_explicit_playlist_url(url) else clean_single_video_url(url)


def uploaded_media_kind(filename: str | None, mime_type: str | None) -> str | None:
    normalized_mime = (mime_type or "").lower().strip()
    if normalized_mime.startswith("audio/"):
        return "audio"
    if normalized_mime.startswith("video/"):
        return "video"
    extension = Path(filename or "").suffix.lower()
    if extension in AUDIO_UPLOAD_EXTENSIONS:
        return "audio"
    if extension in VIDEO_UPLOAD_EXTENSIONS:
        return "video"
    return None


def _subtitle_name(language: str, formats: list[dict]) -> str:
    for item in formats:
        name = str(item.get("name") or "").strip()
        if name:
            return name[:48]
    return language


def _subtitle_priority(track: SubtitleTrack) -> tuple[int, int, str]:
    base_language = track.language.lower().split("-", 1)[0]
    preferred = {"ru": 0, "en": 1, "uk": 2, "de": 3, "es": 4, "fr": 5}
    return (1 if track.automatic else 0, preferred.get(base_language, 20), track.language)


def select_subtitle_tracks(info: dict, limit: int = MAX_SUBTITLE_TRACKS) -> list[SubtitleTrack]:
    tracks: list[SubtitleTrack] = []
    manual_languages: set[str] = set()
    for language, formats in (info.get("subtitles") or {}).items():
        if language == "live_chat" or not formats:
            continue
        manual_languages.add(language)
        tracks.append(SubtitleTrack(language, _subtitle_name(language, formats), False))
    for language, formats in (info.get("automatic_captions") or {}).items():
        if language == "live_chat" or language in manual_languages or not formats:
            continue
        tracks.append(SubtitleTrack(language, _subtitle_name(language, formats), True))
    return sorted(tracks, key=_subtitle_priority)[:limit]


def format_comments_text(title: str, url: str, comments: list[dict], sort: str) -> str:
    sort_label = "популярные" if sort == "top" else "новые"
    lines = [
        f"Комментарии к видео: {title}",
        f"Ссылка: {url}",
        f"Сортировка: {sort_label}",
        f"Количество: {len(comments)}",
        "",
    ]
    for index, comment in enumerate(comments, 1):
        author = str(comment.get("author") or "Без имени").replace("\x00", "")
        text = str(comment.get("text") or "").replace("\x00", "").strip()
        likes = int(comment.get("like_count") or 0)
        timestamp = comment.get("timestamp")
        published = ""
        if isinstance(timestamp, (int, float)):
            published = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M UTC")
        parent = comment.get("parent")
        kind = f"ответ на {parent}" if parent and parent != "root" else "комментарий"
        lines.append(f"{index}. {author} | {kind} | лайков: {likes}")
        if published:
            lines.append(f"дата: {published}")
        lines.extend([text or "(без текста)", "", "---", ""])
    return "\n".join(lines).rstrip() + "\n"


def format_subtitles_text(title: str, track: SubtitleTrack, payload: dict) -> str:
    transcript: list[str] = []
    for event in payload.get("events") or []:
        segments = event.get("segs") or []
        raw_text = "".join(str(segment.get("utf8") or "") for segment in segments)
        for raw_line in raw_text.splitlines():
            line = re.sub(r"\s+", " ", html.unescape(raw_line)).strip()
            if line and (not transcript or line != transcript[-1]):
                transcript.append(line)
    if not transcript:
        raise RuntimeError("Субтитры не содержат текста")
    source = "автоматические" if track.automatic else "авторские"
    return "\n".join([
        f"Субтитры к видео: {title}",
        f"Язык: {track.language}",
        f"Источник: {source}",
        "",
        *transcript,
        "",
    ])


def safe_name(value: str, fallback: str = "media") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip()
    return cleaned[:120] or fallback


def format_time(seconds: int | None) -> str:
    if seconds is None:
        return "неизвестно"
    h, m, s = int(seconds) // 3600, int(seconds) % 3600 // 60, int(seconds) % 60
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_time_input(value: str) -> int:
    value = value.strip()
    if not value:
        raise ValueError("Время не может быть пустым")
    if value.isdigit():
        return int(value)
    parts = value.split(":")
    if len(parts) not in {2, 3} or not all(part.isdigit() for part in parts):
        raise ValueError("Используй формат 125, 2:05 или 1:30:45")
    numbers = [int(part) for part in parts]
    if any(number < 0 for number in numbers):
        raise ValueError("Время не может быть отрицательным")
    if len(numbers) == 2:
        minutes, seconds = numbers
        if seconds >= 60:
            raise ValueError("Секунды должны быть меньше 60")
        return minutes * 60 + seconds
    hours, minutes, seconds = numbers
    if minutes >= 60 or seconds >= 60:
        raise ValueError("Минуты и секунды должны быть меньше 60")
    return hours * 3600 + minutes * 60 + seconds


def format_bytes_per_second(speed: float | None) -> str | None:
    if not speed:
        return None
    if speed >= 1024 * 1024:
        return f"{speed / 1024 / 1024:.1f} MB/s"
    if speed >= 1024:
        return f"{speed / 1024:.1f} KB/s"
    return f"{speed:.0f} B/s"


def make_progress_hook(
    on_progress=None,
    should_cancel=None,
):
    def hook(data: dict) -> None:
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        if not on_progress:
            return
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            downloaded = data.get("downloaded_bytes") or 0
            percent = (downloaded / total * 100) if total else None
            eta = data.get("eta")
            on_progress(ProgressSnapshot(
                stage="Скачивание",
                percent=percent,
                speed=format_bytes_per_second(data.get("speed")),
                eta=format_time(eta) if eta is not None else None,
            ))
        elif status == "finished":
            on_progress(ProgressSnapshot(stage="Обработка"))

    return hook


def _base_opts(
    proxy_url: str | None = None,
    concurrent_fragments: int = DEFAULT_CONCURRENT_FRAGMENTS,
    use_aria2c: bool = False,
) -> dict:
    opts: dict = {
        "retries": 5,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": concurrent_fragments,
        "quiet": True,
        "no_warnings": True,
    }
    if proxy_url:
        opts["proxy"] = proxy_url
    if use_aria2c and shutil.which("aria2c"):
        opts["external_downloader"] = "aria2c"
    for runtime in ("deno", "node", "bun", "qjs"):
        runtime_path = shutil.which(runtime)
        if runtime_path:
            opts["js_runtimes"] = {runtime: {"path": runtime_path}}
            opts["remote_components"] = ["ejs:github"]
            break
    return opts


class Downloader:
    def __init__(
        self,
        download_dir: str,
        max_file_mb: int,
        proxy_url: str | None = None,
        gif_max_seconds: int = 20,
        gif_width: int = 480,
        gif_fps: int = 12,
        concurrent_fragments: int = DEFAULT_CONCURRENT_FRAGMENTS,
        use_aria2c: bool = False,
        allow_private_urls: bool = False,
        youtube_cookies_file: str | None = None,
    ) -> None:
        self.download_dir = Path(download_dir).resolve()
        self.max_file_mb = max_file_mb
        self.proxy_url = proxy_url
        self.gif_max_seconds = gif_max_seconds
        self.gif_width = gif_width
        self.gif_fps = gif_fps
        self.concurrent_fragments = concurrent_fragments
        self.use_aria2c = use_aria2c
        self.allow_private_urls = allow_private_urls
        self.youtube_cookies_file = youtube_cookies_file
        self.download_dir.mkdir(parents=True, exist_ok=True)

    def _extract_info_with_network_fallback(
        self,
        url: str,
        opts: dict,
        *,
        download: bool,
    ) -> tuple[dict, yt_dlp.YoutubeDL]:
        if is_vk_audio_track_url(url):
            raise UnsupportedVkAudioTrack(VK_AUDIO_TRACK_HELP)
        if is_youtube_url(url) and self.youtube_cookies_file:
            cookie_path = Path(self.youtube_cookies_file)
            if not cookie_path.is_file():
                logging.warning("Configured YouTube cookies file is missing")
            else:
                opts = {**opts, "cookiefile": str(cookie_path)}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=download), ydl
        except yt_dlp.utils.DownloadError as exc:
            proxy_error = exc

        if self._should_retry_youtube_same_proxy(url, opts, proxy_error):
            logging.warning(
                "YouTube requested anti-bot verification; retrying through the same proxy "
                "after %ss for video %s",
                YOUTUBE_ANTIBOT_RETRY_DELAY_SECONDS,
                _youtube_video_id(url),
            )
            time.sleep(YOUTUBE_ANTIBOT_RETRY_DELAY_SECONDS)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    return ydl.extract_info(url, download=download), ydl
            except yt_dlp.utils.DownloadError as exc:
                proxy_error = exc

        rutube_proxy_rejected = (
            "rutube.ru" in urlsplit(url).hostname.casefold()
            and bool(opts.get("proxy"))
            and "у вас включён vpn" in str(proxy_error).casefold()
        ) if urlsplit(url).hostname else False
        hostname = (urlsplit(url).hostname or "").casefold()
        tiktok_proxy_rejected = (
            (hostname == "tiktok.com" or hostname.endswith(".tiktok.com"))
            and bool(opts.get("proxy"))
            and "status code 10231" in str(proxy_error).casefold()
        )
        if not (
            self._should_retry_youtube_direct(url, opts, proxy_error)
            or rutube_proxy_rejected
            or tiktok_proxy_rejected
        ):
            raise proxy_error

        direct_opts = dict(opts)
        direct_opts.pop("proxy", None)
        logging.warning("Source rejected the configured proxy; retrying directly")
        with yt_dlp.YoutubeDL(direct_opts) as ydl:
            return ydl.extract_info(url, download=download), ydl

    def _should_retry_youtube_same_proxy(
        self,
        url: str,
        opts: dict,
        error: yt_dlp.utils.DownloadError,
    ) -> bool:
        return bool(
            is_youtube_url(url)
            and opts.get("proxy")
            and is_youtube_antibot_error(error)
        )

    def _should_retry_youtube_direct(
        self,
        url: str,
        opts: dict,
        error: yt_dlp.utils.DownloadError,
    ) -> bool:
        if not is_youtube_url(url) or not opts.get("proxy"):
            return False
        message = str(error).lower()
        retryable_markers = (
            "video unavailable",
            "unable to download webpage",
            "http error 403",
            *YOUTUBE_ANTIBOT_MARKERS,
            *YOUTUBE_REGION_MARKERS,
        )
        return any(marker in message for marker in retryable_markers)

    async def analyze(self, url: str) -> MediaInfo:
        return await asyncio.to_thread(self._analyze_sync, url)

    async def list_subtitle_tracks(self, url: str) -> list[SubtitleTrack]:
        return await asyncio.to_thread(self._list_subtitle_tracks_sync, url)

    async def list_playlist_entries(self, url: str, limit: int) -> PlaylistInfo:
        return await asyncio.to_thread(self._list_playlist_entries_sync, url, limit)

    async def download_subtitle(self, url: str, track: SubtitleTrack, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._download_subtitle_sync, url, track, should_cancel)

    async def download_comments(
        self,
        url: str,
        sort: str,
        limit: int | None,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(self._download_comments_sync, url, sort, limit, should_cancel)

    async def download_video(
        self,
        url: str,
        quality: str,
        trim: TrimRequest | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(self._download_video_sync, url, quality, trim, on_progress, should_cancel)

    async def download_gif(
        self,
        url: str,
        quality: str,
        trim: TrimRequest,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(self._download_gif_sync, url, quality, trim, on_progress, should_cancel)

    async def download_audio(
        self,
        url: str,
        quality: str,
        trim: TrimRequest | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(
            self._download_audio_sync,
            url,
            quality,
            trim,
            on_progress,
            should_cancel,
        )

    async def import_media_file(self, source: Path, filename: str, kind: str) -> UploadedMediaInfo:
        return await asyncio.to_thread(self._import_media_file_sync, source, filename, kind)

    async def compress_audio_file(self, input_path: Path, quality: str, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._compress_audio_file_sync, input_path, quality, should_cancel)

    async def convert_audio_file(self, input_path: Path, target: str, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._convert_audio_file_sync, input_path, target, should_cancel)

    async def trim_audio_file(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._trim_audio_file_sync, input_path, trim, should_cancel)

    async def trim_video_file(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._trim_uploaded_video_file_sync, input_path, trim, should_cancel)

    async def compress_video_file(
        self,
        input_path: Path,
        quality: str,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(
            self._compress_video_file_sync,
            input_path,
            quality,
            should_cancel,
        )

    async def convert_video_file(self, input_path: Path, target: str, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._convert_video_file_sync, input_path, target, should_cancel)

    async def embed_media_cover(
        self,
        input_path: Path,
        cover_path: Path,
        kind: str,
        should_cancel=None,
    ) -> DownloadResult:
        return await asyncio.to_thread(
            self._embed_media_cover_sync,
            input_path,
            cover_path,
            kind,
            should_cancel,
        )

    async def convert_video_file_to_gif(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._convert_uploaded_video_to_gif_sync, input_path, trim, should_cancel)

    async def find_direct_audio(self, url: str) -> tuple[list[DirectAudioFile], str]:
        return await asyncio.to_thread(find_direct_audio_links, url, self.proxy_url, self.allow_private_urls)

    async def download_direct_audio(self, file: DirectAudioFile, on_progress=None, should_cancel=None) -> DownloadResult:
        return await asyncio.to_thread(self._download_direct_audio_sync, file, on_progress, should_cancel)

    def assert_sendable(self, path: Path) -> None:
        size_mb = path.stat().st_size / 1024 / 1024
        if size_mb > self.max_file_mb:
            raise RuntimeError(f"Файл получился слишком большим: {size_mb:.1f} MB")

    def cleanup(self, path: Path) -> None:
        try:
            workdir = path.resolve().parent
            if workdir != self.download_dir and workdir.is_relative_to(self.download_dir):
                shutil.rmtree(workdir, ignore_errors=True)
        except Exception:
            pass

    def cleanup_workdir(self, workdir: Path) -> None:
        try:
            resolved = workdir.resolve()
            if resolved != self.download_dir and resolved.is_relative_to(self.download_dir):
                shutil.rmtree(resolved, ignore_errors=True)
        except Exception:
            pass

    def cleanup_stale_downloads(self, max_age_seconds: int) -> int:
        cutoff = time.time() - max_age_seconds
        removed = 0
        for path in self.download_dir.iterdir():
            try:
                resolved = path.resolve()
                if resolved == self.download_dir or not resolved.is_relative_to(self.download_dir):
                    continue
                if path.stat().st_mtime > cutoff:
                    continue
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
                removed += 1
            except FileNotFoundError:
                continue
        return removed

    def _video_format(self, quality: str) -> str:
        if quality not in VALID_VIDEO_QUALITIES:
            raise ValueError(f"Unsupported video quality: {quality}")
        height = quality if quality != "best" else None
        if height:
            progressive = ""
            if quality == "480":
                progressive = (
                    f"best[ext=mp4][vcodec^=avc1][acodec!=none][height<={height}]/"
                    f"best[ext=mp4][acodec!=none][height<={height}]/"
                    f"best[acodec!=none][height<={height}]/"
                )
            return (
                progressive
                + f"bestvideo[ext=mp4][vcodec^=avc1][height<={height}]+bestaudio[ext=m4a]/"
                f"bestvideo[ext=mp4][height<={height}]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={height}]+bestaudio/"
                f"best[ext=mp4][height<={height}]/best[height<={height}]/"
                "best[ext=mp4]/best"
            )
        return (
            "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo+bestaudio/best[ext=mp4]/best"
        )

    def _video_download_opts(self, workdir: Path, quality: str, on_progress=None, should_cancel=None) -> dict:
        return {
            **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
            "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
            "format": self._video_format(quality),
            "merge_output_format": "mp4",
            "noplaylist": True,
            "playlist_items": "1",
            "playlistend": 1,
            "progress_hooks": [make_progress_hook(on_progress, should_cancel)],
        }

    def _prepared_video_path(self, workdir: Path, ydl, info: dict) -> Path:
        filename = Path(ydl.prepare_filename(info)).with_suffix(".mp4")
        if filename.exists():
            return filename
        files = sorted(workdir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            raise RuntimeError("Файл не был создан")
        return files[0]

    def _telegram_video_filter(self, expected_aspect_ratio: float | None = None) -> str:
        ratio = expected_aspect_ratio if expected_aspect_ratio and expected_aspect_ratio > 0 else None
        width = f"trunc(ih*{ratio:.8f}/2)*2" if ratio else "trunc(iw*sar/2)*2"
        return f"scale={width}:trunc(ih/2)*2,setsar=1,format=yuv420p"

    @staticmethod
    def _media_aspect_ratio(info: dict) -> float | None:
        try:
            ratio = float(info.get("aspect_ratio") or 0)
            if ratio > 0:
                return ratio
            width = float(info.get("width") or 0)
            height = float(info.get("height") or 0)
            return width / height if width > 0 and height > 0 else None
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    def _audio_download_opts(self, workdir: Path, quality: str, on_progress=None, should_cancel=None) -> dict:
        if quality not in VALID_AUDIO_QUALITIES:
            raise ValueError(f"Unsupported audio quality: {quality}")
        audio_format = "bestaudio/best" if quality == "original" else f"bestaudio[abr<={quality}]/bestaudio/best"
        opts = {
            **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
            "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
            "format": audio_format,
            "noplaylist": True,
            "playlist_items": "1",
            "playlistend": 1,
            "progress_hooks": [make_progress_hook(on_progress, should_cancel)],
        }
        if quality != "original":
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": quality,
            }]
        return opts

    def _analyze_sync(self, url: str) -> MediaInfo:
        validate_public_url(url, allow_private=self.allow_private_urls)
        opts = {
            **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
            "extract_flat": "in_playlist",
            "noplaylist": False,
        }
        info, _ = self._extract_info_with_network_fallback(url, opts, download=False)
        entries = info.get("entries") if isinstance(info, dict) else None
        is_playlist = bool(entries)
        title = info.get("title") or info.get("playlist_title") or "Медиа"
        duration = info.get("duration")
        entry_count = len(entries) if entries else None
        return MediaInfo(url=url, title=title, duration=duration, is_playlist=is_playlist, entry_count=entry_count)

    def _list_playlist_entries_sync(self, url: str, limit: int) -> PlaylistInfo:
        if limit < 1 or limit > 100:
            raise ValueError("Playlist inspection limit must be between 1 and 100")
        collection_url = youtube_collection_url(url)
        validate_public_url(collection_url, allow_private=self.allow_private_urls)
        opts = {
            **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
            "extract_flat": True,
            "noplaylist": False,
            "playlistend": limit + 1,
            "ignoreerrors": True,
        }
        info, _ = self._extract_info_with_network_fallback(
            collection_url,
            opts,
            download=False,
        )
        if not isinstance(info, dict):
            raise RuntimeError("Не удалось получить данные плейлиста")

        raw_entries = [entry for entry in (info.get("entries") or []) if isinstance(entry, dict)]
        entries: list[PlaylistEntry] = []
        for fallback_index, entry in enumerate(raw_entries[:limit], start=1):
            entry_url = entry.get("webpage_url") or entry.get("url")
            entry_id = entry.get("id")
            if not isinstance(entry_url, str) or not entry_url.startswith(("http://", "https://")):
                if not entry_id:
                    continue
                entry_url = f"https://www.youtube.com/watch?v={entry_id}"
            entries.append(PlaylistEntry(
                index=int(entry.get("playlist_index") or fallback_index),
                url=clean_single_video_url(entry_url),
                title=str(entry.get("title") or f"Файл {fallback_index}"),
            ))
        if not entries:
            raise RuntimeError("В плейлисте не нашлось доступных файлов")

        raw_total = info.get("playlist_count") or info.get("n_entries")
        try:
            total_count = int(raw_total) if raw_total is not None else None
        except (TypeError, ValueError):
            total_count = None
        truncated = len(raw_entries) > limit or bool(total_count and total_count > len(entries))
        if total_count is None and not truncated:
            total_count = len(entries)
        return PlaylistInfo(
            title=str(info.get("title") or info.get("playlist_title") or "Плейлист"),
            entries=tuple(entries),
            total_count=total_count,
            truncated=truncated,
        )

    def _list_subtitle_tracks_sync(self, url: str) -> list[SubtitleTrack]:
        clean_url = clean_single_video_url(url)
        validate_public_url(clean_url, allow_private=self.allow_private_urls)
        opts = {
            **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
            "noplaylist": True,
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
        }
        info, _ = self._extract_info_with_network_fallback(
            clean_url,
            opts,
            download=False,
        )
        return select_subtitle_tracks(info)

    def _download_subtitle_sync(
        self,
        url: str,
        track: SubtitleTrack,
        should_cancel=None,
    ) -> DownloadResult:
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        clean_url = clean_single_video_url(url)
        validate_public_url(clean_url, allow_private=self.allow_private_urls)
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            opts = {
                **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
                "outtmpl": str(workdir / "%(title).120s.%(ext)s"),
                "noplaylist": True,
                "skip_download": True,
                "writesubtitles": not track.automatic,
                "writeautomaticsub": track.automatic,
                "subtitleslangs": [track.language],
                "subtitlesformat": "json3",
            }
            info, _ = self._extract_info_with_network_fallback(
                clean_url,
                opts,
                download=True,
            )
            if should_cancel and should_cancel():
                raise DownloadCancelled("Загрузка отменена")
            files = sorted(
                (path for path in workdir.iterdir() if path.is_file()),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            if not files:
                raise RuntimeError("Файл субтитров не был создан")
            subtitle_path = files[0]
            title = str(info.get("title") or "Субтитры")
            try:
                payload = json.loads(subtitle_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("Не смогла преобразовать субтитры в TXT") from exc
            output_path = workdir / (
                f"{safe_name(title, 'youtube')}-subtitles-{safe_name(track.language, 'unknown')}.txt"
            )
            output_path.write_text(format_subtitles_text(title, track, payload), encoding="utf-8")
            subtitle_path.unlink()
            self.assert_sendable(output_path)
            return DownloadResult(output_path, f"{title} [{track.language}]", "document")
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _download_comments_sync(
        self,
        url: str,
        sort: str,
        limit: int | None,
        should_cancel=None,
    ) -> DownloadResult:
        if sort not in {"top", "new"}:
            raise ValueError("Unsupported comment sort")
        if limit is not None and limit < 1:
            raise ValueError("Comment limit must be positive")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        clean_url = clean_single_video_url(url)
        validate_public_url(clean_url, allow_private=self.allow_private_urls)
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            youtube_args = {
                "comment_sort": [sort],
                "player_client": ["web_embedded"],
            }
            if limit is not None:
                youtube_args["max_comments"] = [str(limit)]
            opts = {
                **_base_opts(self.proxy_url, self.concurrent_fragments, self.use_aria2c),
                "noplaylist": True,
                "skip_download": True,
                "getcomments": True,
                "extractor_args": {"youtube": youtube_args},
            }
            info, _ = self._extract_info_with_network_fallback(
                clean_url,
                opts,
                download=False,
            )
            if should_cancel and should_cancel():
                raise DownloadCancelled("Загрузка отменена")
            comments = list(info.get("comments") or [])
            if limit is not None:
                comments = comments[:limit]
            if not comments:
                raise RuntimeError("Комментарии не найдены или отключены")
            title = str(info.get("title") or "YouTube")
            suffix = str(limit) if limit is not None else "all"
            output_path = workdir / f"{safe_name(title, 'youtube')}-comments-{sort}-{suffix}.txt"
            output_path.write_text(format_comments_text(title, clean_url, comments, sort), encoding="utf-8")
            self.assert_sendable(output_path)
            return DownloadResult(output_path, f"Комментарии — {title}", "document")
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _download_video_sync(
        self,
        url: str,
        quality: str,
        trim: TrimRequest | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            clean_url = single_item_url(url)
            validate_public_url(clean_url, allow_private=self.allow_private_urls)
            opts = self._video_download_opts(workdir, quality, on_progress, should_cancel)
            info, ydl = self._extract_info_with_network_fallback(
                clean_url,
                opts,
                download=True,
            )
            filename = self._prepared_video_path(workdir, ydl, info)
            expected_aspect_ratio = self._media_aspect_ratio(info)
            if trim and (trim.start is not None or trim.end is not None):
                if on_progress:
                    on_progress(ProgressSnapshot(stage="Обрезка"))
                filename = self._trim_video_file(
                    filename,
                    trim,
                    should_cancel,
                    expected_aspect_ratio=expected_aspect_ratio,
                )
            else:
                filename = self._ensure_telegram_video_compatible(
                    filename,
                    should_cancel,
                    on_progress,
                    expected_aspect_ratio=expected_aspect_ratio,
                )
            self.assert_sendable(filename)
            width, height = self._telegram_video_dimensions(filename)
            return DownloadResult(
                filename,
                info.get("title", "video"),
                "video",
                width=width,
                height=height,
            )
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _download_gif_sync(
        self,
        url: str,
        quality: str,
        trim: TrimRequest,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        if trim.start is None or trim.end is None:
            raise ValueError("Для GIF нужно указать начальное и конечное время")
        duration = trim.duration()
        if duration is None or duration <= 0:
            raise ValueError("Конечное время должно быть больше начального")
        if duration > self.gif_max_seconds:
            raise ValueError(f"GIF-фрагмент не должен быть длиннее {self.gif_max_seconds} секунд")

        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            clean_url = single_item_url(url)
            validate_public_url(clean_url, allow_private=self.allow_private_urls)
            opts = self._video_download_opts(workdir, quality, on_progress, should_cancel)
            info, ydl = self._extract_info_with_network_fallback(
                clean_url,
                opts,
                download=True,
            )
            filename = self._prepared_video_path(workdir, ydl, info)
            if on_progress:
                on_progress(ProgressSnapshot(stage="Конвертация в GIF"))
            gif_path = self._convert_video_to_gif(filename, trim, should_cancel)
            self.assert_sendable(gif_path)
            return DownloadResult(gif_path, info.get("title", "gif"), "gif")
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _trim_video_file(
        self,
        input_path: Path,
        trim: TrimRequest,
        should_cancel=None,
        *,
        expected_aspect_ratio: float | None = None,
    ) -> Path:
        if trim.start is not None and trim.end is not None and trim.end <= trim.start:
            raise ValueError("Конечное время должно быть больше начального")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")

        output_path = input_path.with_name(f"{input_path.stem}_trimmed.mp4")
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
        if trim.start is not None:
            cmd.extend(["-ss", str(trim.start)])
        cmd.extend(["-i", str(input_path)])
        if trim.end is not None:
            duration = trim.end - (trim.start or 0)
            cmd.extend(["-t", str(duration)])
        cmd.extend([
            "-map", "0:v:0",
            "-map", "0:a:0?",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-vf", self._telegram_video_filter(expected_aspect_ratio),
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            "-y",
            str(output_path),
        ])
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось обрезать видео: {details}")
        input_path.unlink(missing_ok=True)
        return output_path

    def _video_streams(self, input_path: Path) -> list[dict]:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(input_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            details = (result.stderr or "unknown ffprobe error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось проверить видео: {details}")
        return json.loads(result.stdout or "{}").get("streams", [])

    @staticmethod
    def _stream_display_dimensions(video: dict) -> tuple[int | None, int | None]:
        try:
            width = int(video.get("width") or 0)
            height = int(video.get("height") or 0)
        except (TypeError, ValueError):
            return None, None
        if width <= 0 or height <= 0:
            return None, None
        rotation = video.get("tags", {}).get("rotate")
        side_data = video.get("side_data_list") or []
        rotations = [rotation, *(item.get("rotation") for item in side_data)]
        effective_rotation = next((value for value in rotations if value is not None), 0)
        try:
            if float(effective_rotation) % 180 != 0:
                width, height = height, width
        except (TypeError, ValueError):
            return None, None
        return width, height

    def _telegram_video_dimensions(self, input_path: Path) -> tuple[int | None, int | None]:
        try:
            streams = self._video_streams(input_path)
        except (RuntimeError, ValueError, json.JSONDecodeError):
            return None, None
        video = next(
            (
                stream
                for stream in streams
                if stream.get("codec_type") == "video"
                and not (stream.get("disposition") or {}).get("attached_pic")
            ),
            None,
        )
        return self._stream_display_dimensions(video or {})

    def _is_telegram_video_compatible(
        self,
        input_path: Path,
        expected_aspect_ratio: float | None = None,
    ) -> bool:
        if input_path.suffix.lower() != ".mp4":
            return False
        streams = self._video_streams(input_path)
        video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
        if not video:
            return False
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        video_ok = video.get("codec_name") == "h264" and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
        sample_aspect_ratio = video.get("sample_aspect_ratio")
        geometry_ok = sample_aspect_ratio in {None, "1:1"}
        rotation = video.get("tags", {}).get("rotate")
        side_data = video.get("side_data_list") or []
        rotations = [rotation, *(item.get("rotation") for item in side_data)]
        rotation_ok = all(_is_zero_rotation(value) for value in rotations)
        width, height = self._stream_display_dimensions(video)
        aspect_ok = True
        if expected_aspect_ratio and width and height:
            actual_aspect_ratio = width / height
            aspect_ok = abs(actual_aspect_ratio - expected_aspect_ratio) / expected_aspect_ratio <= 0.02
        audio_ok = audio is None or audio.get("codec_name") == "aac"
        return video_ok and audio_ok and geometry_ok and rotation_ok and aspect_ok

    def _ensure_telegram_video_compatible(
        self,
        input_path: Path,
        should_cancel=None,
        on_progress=None,
        *,
        expected_aspect_ratio: float | None = None,
    ) -> Path:
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        if self._is_telegram_video_compatible(input_path, expected_aspect_ratio):
            return input_path
        if on_progress:
            on_progress(ProgressSnapshot(stage="Подготовка видео для Telegram"))

        output_path = input_path.with_name(f"{input_path.stem}_telegram.mp4")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-vf",
            self._telegram_video_filter(expected_aspect_ratio),
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-y",
            str(output_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось подготовить видео для Telegram: {details}")
        input_path.unlink(missing_ok=True)
        return output_path

    def _convert_video_to_gif(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> Path:
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        duration = trim.duration()
        if duration is None or duration <= 0:
            raise ValueError("Конечное время должно быть больше начального")

        output_path = input_path.with_name(f"{input_path.stem}.gif")
        filter_graph = (
            f"fps={self.gif_fps},scale={self.gif_width}:-1:flags=lanczos,"
            "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
        )
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(trim.start or 0),
            "-t",
            str(duration),
            "-i",
            str(input_path),
            "-vf",
            filter_graph,
            "-loop",
            "0",
            "-y",
            str(output_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось создать GIF: {details}")
        input_path.unlink(missing_ok=True)
        return output_path

    def _download_audio_sync(
        self,
        url: str,
        quality: str,
        trim: TrimRequest | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> DownloadResult:
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            clean_url = single_item_url(url)
            validate_public_url(clean_url, allow_private=self.allow_private_urls)
            opts = self._audio_download_opts(workdir, quality, on_progress, should_cancel)
            info, _ = self._extract_info_with_network_fallback(
                clean_url,
                opts,
                download=True,
            )
            files = sorted(workdir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not files:
                raise RuntimeError("Аудиофайл не был создан")
            filename = files[0]
            self.assert_sendable(filename)
            if trim is not None:
                trim_bitrate = quality if quality != "original" else "192"
                trimmed = self._trim_audio_file_sync(
                    filename,
                    trim,
                    should_cancel,
                    bitrate_kbps=trim_bitrate,
                )
                filename.unlink(missing_ok=True)
                filename = trimmed.path
            return DownloadResult(filename, info.get("title", "audio"), "audio")
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _import_media_file_sync(self, source: Path, filename: str, kind: str) -> UploadedMediaInfo:
        if kind not in {"audio", "video"}:
            raise ValueError("Unsupported uploaded media kind")
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            destination = workdir / safe_name(filename, f"{kind}{source.suffix}")
            if not destination.suffix and source.suffix:
                destination = destination.with_suffix(source.suffix)
            shutil.copy2(source, destination)
            self.assert_sendable(destination)
            return UploadedMediaInfo(destination, destination.name, kind)
        except Exception:
            self.cleanup_workdir(workdir)
            raise

    def _compress_audio_file_sync(self, input_path: Path, quality: str, should_cancel=None) -> DownloadResult:
        if quality not in {"320", "192", "128", "96", "64"}:
            raise ValueError(f"Unsupported audio quality: {quality}")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        output_path = input_path.with_name(f"{input_path.stem}_mp3_{quality}.mp3")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-vn",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            f"{quality}k",
            "-y",
            str(output_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось сжать аудио: {details}")
        self.assert_sendable(output_path)
        return DownloadResult(output_path, output_path.name, "audio")

    def _compress_video_file_sync(
        self,
        input_path: Path,
        quality: str,
        should_cancel=None,
    ) -> DownloadResult:
        profile = VIDEO_COMPRESSION_PROFILES.get(quality)
        if profile is None:
            raise ValueError(f"Unsupported video compression quality: {quality}")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        output_path = input_path.with_name(f"{input_path.stem}_compressed_{quality}p.mp4")
        video_filter = f"scale=-2:min({profile['height']}\\,ih),setsar=1"
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            video_filter,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(profile["crf"]),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            str(profile["audio_bitrate"]),
            "-movflags",
            "+faststart",
            "-y",
            str(output_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось сжать видео: {details}")
        if should_cancel and should_cancel():
            output_path.unlink(missing_ok=True)
            raise DownloadCancelled("Загрузка отменена")
        self.assert_sendable(output_path)
        return DownloadResult(output_path, output_path.name, "video")

    def _convert_audio_file_sync(
        self,
        input_path: Path,
        target: str,
        should_cancel=None,
    ) -> DownloadResult:
        profile = AUDIO_CONVERSION_PROFILES.get(target)
        if profile is None:
            raise ValueError(f"Unsupported audio conversion format: {target}")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")

        output_path = input_path.with_name(
            f"{input_path.stem}_converted_{target}{profile['extension']}"
        )
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-map",
            "0:a:0",
            "-vn",
            *profile["args"],
            "-y",
            str(output_path),
        ]
        self._run_uploaded_media_conversion(
            cmd,
            output_path,
            "аудио",
            should_cancel,
        )
        return DownloadResult(output_path, output_path.name, "audio")

    def _convert_video_file_sync(
        self,
        input_path: Path,
        target: str,
        should_cancel=None,
    ) -> DownloadResult:
        profile = VIDEO_CONVERSION_PROFILES.get(target)
        if profile is None:
            raise ValueError(f"Unsupported video conversion format: {target}")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")

        output_path = input_path.with_name(
            f"{input_path.stem}_converted_{target}{profile['extension']}"
        )
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1",
            "-pix_fmt",
            "yuv420p",
            *profile["args"],
            "-y",
            str(output_path),
        ]
        self._run_uploaded_media_conversion(
            cmd,
            output_path,
            "видео",
            should_cancel,
        )
        return DownloadResult(output_path, output_path.name, "video")

    def _embed_media_cover_sync(
        self,
        input_path: Path,
        cover_path: Path,
        kind: str,
        should_cancel=None,
    ) -> DownloadResult:
        if kind not in {"audio", "video"}:
            raise ValueError(f"Unsupported media kind for cover: {kind}")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Обработка отменена")

        if kind == "audio":
            output_path = input_path.with_name(f"{input_path.stem}_with_cover.mp3")
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(input_path),
                "-i",
                str(cover_path),
                "-map",
                "0:a:0",
                "-map",
                "1:v:0",
                "-map_metadata",
                "0",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                "-c:v",
                "mjpeg",
                "-disposition:v",
                "attached_pic",
                "-metadata:s:v",
                "title=Album cover",
                "-metadata:s:v",
                "comment=Cover (front)",
                "-id3v2_version",
                "3",
                "-y",
                str(output_path),
            ]
            self._run_uploaded_media_conversion(cmd, output_path, "обложку аудио", should_cancel)
            return DownloadResult(output_path, output_path.name, "audio", cover_path)

        output_path = input_path.with_name(f"{input_path.stem}_with_cover.mp4")
        common = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-i",
            str(cover_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-map",
            "1:v:0",
            "-map_metadata",
            "0",
        ]
        metadata = [
            "-c:v:1",
            "mjpeg",
            "-disposition:v:1",
            "attached_pic",
            "-metadata:s:v:1",
            "title=Video cover",
            "-metadata:s:v:1",
            "comment=Cover (front)",
            "-movflags",
            "+faststart",
            "-y",
            str(output_path),
        ]
        remux_cmd = [*common, "-c:v:0", "copy", "-c:a", "copy", *metadata]
        result = subprocess.run(
            remux_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
            transcode_cmd = [
                *common,
                "-c:v:0",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-pix_fmt:v:0",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                *metadata,
            ]
            self._run_uploaded_media_conversion(
                transcode_cmd,
                output_path,
                "обложку видео",
                should_cancel,
            )
        else:
            if should_cancel and should_cancel():
                output_path.unlink(missing_ok=True)
                raise DownloadCancelled("Обработка отменена")
            try:
                self.assert_sendable(output_path)
            except Exception:
                output_path.unlink(missing_ok=True)
                raise
        return DownloadResult(output_path, output_path.name, "video", cover_path)

    def _run_uploaded_media_conversion(
        self,
        cmd: list[str],
        output_path: Path,
        media_label: str,
        should_cancel=None,
    ) -> None:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось конвертировать {media_label}: {details}")
        if should_cancel and should_cancel():
            output_path.unlink(missing_ok=True)
            raise DownloadCancelled("Загрузка отменена")
        try:
            self.assert_sendable(output_path)
        except Exception:
            output_path.unlink(missing_ok=True)
            raise

    def _trim_audio_file_sync(
        self,
        input_path: Path,
        trim: TrimRequest,
        should_cancel=None,
        bitrate_kbps: str = "192",
    ) -> DownloadResult:
        if trim.start is None or trim.end is None:
            raise ValueError("Для обрезки аудио нужно указать начальное и конечное время")
        if trim.end <= trim.start:
            raise ValueError("Конечное время должно быть больше начального")
        if bitrate_kbps not in {"64", "96", "128", "192", "320"}:
            raise ValueError("Unsupported audio trim bitrate")
        if should_cancel and should_cancel():
            raise DownloadCancelled("Загрузка отменена")
        output_path = input_path.with_name(f"{input_path.stem}_trimmed.mp3")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(trim.start),
            "-t",
            str(trim.end - trim.start),
            "-i",
            str(input_path),
            "-vn",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            f"{bitrate_kbps}k",
            "-y",
            str(output_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            details = (result.stderr or "unknown ffmpeg error").strip().splitlines()[-1]
            raise RuntimeError(f"Не удалось обрезать аудио: {details}")
        self.assert_sendable(output_path)
        return DownloadResult(output_path, output_path.name, "audio")

    def _trim_uploaded_video_file_sync(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> DownloadResult:
        working_copy = input_path.with_name(f"{input_path.stem}_trim_source_{uuid.uuid4().hex}{input_path.suffix}")
        shutil.copy2(input_path, working_copy)
        output_path = self._trim_video_file(working_copy, trim, should_cancel)
        self.assert_sendable(output_path)
        return DownloadResult(output_path, output_path.name, "video")

    def _convert_uploaded_video_to_gif_sync(self, input_path: Path, trim: TrimRequest, should_cancel=None) -> DownloadResult:
        if trim.start is None or trim.end is None:
            raise ValueError("Для GIF нужно указать начальное и конечное время")
        duration = trim.duration()
        if duration is None or duration <= 0:
            raise ValueError("Конечное время должно быть больше начального")
        if duration > self.gif_max_seconds:
            raise ValueError(f"GIF-фрагмент не должен быть длиннее {self.gif_max_seconds} секунд")
        working_copy = input_path.with_name(f"{input_path.stem}_gif_source_{uuid.uuid4().hex}{input_path.suffix}")
        shutil.copy2(input_path, working_copy)
        gif_path = self._convert_video_to_gif(working_copy, trim, should_cancel)
        self.assert_sendable(gif_path)
        return DownloadResult(gif_path, gif_path.name, "gif")

    def _download_direct_audio_sync(self, file: DirectAudioFile, on_progress=None, should_cancel=None) -> DownloadResult:
        validate_public_url(file.url, allow_private=self.allow_private_urls)
        workdir = self.download_dir / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            path = workdir / safe_name(file.filename, "audio.mp3")
            response = requests.get(
                file.url,
                headers={"User-Agent": "Mozilla/5.0", "Referer": file.url},
                stream=True,
                timeout=60,
                proxies=make_requests_proxies(self.proxy_url),
            )
            response.raise_for_status()
            content_length = int(response.headers.get("content-length") or 0)
            if content_length and content_length > self.max_file_mb * 1024 * 1024:
                raise RuntimeError(f"Файл слишком большой: {content_length / 1024 / 1024:.1f} MB")
            downloaded = 0
            if on_progress:
                on_progress(ProgressSnapshot(stage="Скачивание", percent=0))
            with path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 128):
                    if should_cancel and should_cancel():
                        raise DownloadCancelled("Загрузка отменена")
                    if chunk:
                        downloaded += len(chunk)
                        if downloaded > self.max_file_mb * 1024 * 1024:
                            raise RuntimeError("Файл превысил допустимый размер во время скачивания")
                        handle.write(chunk)
                        if on_progress and content_length:
                            on_progress(ProgressSnapshot(
                                stage="Скачивание",
                                percent=downloaded / content_length * 100,
                            ))
            if path.stat().st_size < 10 * 1024:
                raise RuntimeError("Файл слишком маленький или пустой")
            self.assert_sendable(path)
            return DownloadResult(path, file.title, "audio")
        except Exception:
            self.cleanup_workdir(workdir)
            raise

async def cleanup_stale_downloads_loop(
    downloader: Downloader,
    max_age_seconds: int,
    interval_seconds: int,
) -> None:
    while True:
        downloader.cleanup_stale_downloads(max_age_seconds)
        await asyncio.sleep(interval_seconds)
