from dataclasses import dataclass
import os

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    support_chat_id: int | None = None
    telegram_api_base_url: str | None = None
    telegram_local_storage_root: str = "/var/lib/telegram-bot-api"
    download_dir: str = "downloads"
    max_file_mb: int = 1900
    document_max_file_mb: int = 100
    telegram_upload_limit_mb: int = 49
    max_playlist_audio_items: int = 50
    max_playlist_video_items: int = 20
    default_audio_quality: str = "192"
    ytdlp_no_plugins: bool = True
    ytdlp_use_aria2c: bool = False
    outbound_proxy_url: str | None = None
    youtube_cookies_file: str | None = None
    public_base_url: str | None = None
    file_share_host: str = "0.0.0.0"
    file_share_port: int = 8088
    file_share_ttl_hours: int = 24
    file_share_dir: str = "shared_downloads"
    gif_max_seconds: int = 20
    gif_width: int = 480
    gif_fps: int = 12
    download_cleanup_age_hours: int = 24
    download_cleanup_interval_seconds: int = 3600
    audit_log_path: str = "logs/audit.jsonl"
    failed_downloads_path: str = "logs/failed_downloads.json"
    telegram_request_timeout_seconds: int = 300
    ytdlp_concurrent_fragments: int = 4
    allow_private_urls: bool = False
    max_concurrent_jobs: int = 2


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _bool_env(name: str, default: bool) -> bool:
    raw_value = os.getenv(name, "").strip().lower()
    if not raw_value:
        return default
    return raw_value in {"1", "true", "yes", "y", "on"}


def _optional_chat_id_env(name: str) -> int | None:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return None
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value == 0:
        raise RuntimeError(f"{name} must not be zero")
    return value


def get_settings() -> Settings:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    telegram_api_base_url = os.getenv("TELEGRAM_API_BASE_URL", "").strip() or None
    telegram_local_storage_root = (
        os.getenv("TELEGRAM_LOCAL_STORAGE_ROOT", "").strip()
        or "/var/lib/telegram-bot-api"
    )
    no_plugins = _bool_env("YTDLP_NO_PLUGINS", True)
    if no_plugins:
        os.environ["YTDLP_NO_PLUGINS"] = "1"

    return Settings(
        telegram_bot_token=token,
        support_chat_id=_optional_chat_id_env("SUPPORT_CHAT_ID"),
        telegram_api_base_url=telegram_api_base_url,
        telegram_local_storage_root=telegram_local_storage_root,
        download_dir=os.getenv("DOWNLOAD_DIR", "downloads"),
        max_file_mb=_int_env("MAX_FILE_MB", 1900),
        document_max_file_mb=_int_env("DOCUMENT_MAX_FILE_MB", 100),
        telegram_upload_limit_mb=_int_env("TELEGRAM_UPLOAD_LIMIT_MB", 1900 if telegram_api_base_url else 49),
        max_playlist_audio_items=_int_env("MAX_PLAYLIST_AUDIO_ITEMS", 50),
        max_playlist_video_items=_int_env("MAX_PLAYLIST_VIDEO_ITEMS", 20),
        default_audio_quality=os.getenv("DEFAULT_AUDIO_QUALITY", "192"),
        ytdlp_no_plugins=no_plugins,
        ytdlp_use_aria2c=_bool_env("YTDLP_USE_ARIA2C", False),
        outbound_proxy_url=os.getenv("OUTBOUND_PROXY_URL", "").strip() or None,
        youtube_cookies_file=os.getenv("YOUTUBE_COOKIES_FILE", "").strip() or None,
        public_base_url=os.getenv("PUBLIC_BASE_URL", "").strip() or None,
        file_share_host=os.getenv("FILE_SHARE_HOST", "0.0.0.0"),
        file_share_port=_int_env("FILE_SHARE_PORT", 8088),
        file_share_ttl_hours=_int_env("FILE_SHARE_TTL_HOURS", 24),
        file_share_dir=os.getenv("FILE_SHARE_DIR", "shared_downloads"),
        gif_max_seconds=_int_env("GIF_MAX_SECONDS", 20),
        gif_width=_int_env("GIF_WIDTH", 480),
        gif_fps=_int_env("GIF_FPS", 12),
        download_cleanup_age_hours=_int_env("DOWNLOAD_CLEANUP_AGE_HOURS", 24),
        download_cleanup_interval_seconds=_int_env("DOWNLOAD_CLEANUP_INTERVAL_SECONDS", 3600),
        audit_log_path=os.getenv("AUDIT_LOG_PATH", "logs/audit.jsonl"),
        failed_downloads_path=os.getenv("FAILED_DOWNLOADS_PATH", "logs/failed_downloads.json"),
        telegram_request_timeout_seconds=_int_env("TELEGRAM_REQUEST_TIMEOUT_SECONDS", 300),
        ytdlp_concurrent_fragments=_int_env("YTDLP_CONCURRENT_FRAGMENTS", 4),
        allow_private_urls=_bool_env("ALLOW_PRIVATE_URLS", False),
        max_concurrent_jobs=_int_env("MAX_CONCURRENT_JOBS", 2),
    )
