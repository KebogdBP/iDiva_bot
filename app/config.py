from dataclasses import dataclass
import os

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    download_dir: str = "downloads"
    max_file_mb: int = 1900
    max_playlist_items: int = 10
    default_audio_quality: str = "192"
    ytdlp_no_plugins: bool = True
    outbound_proxy_url: str | None = None


def get_settings() -> Settings:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    no_plugins = os.getenv("YTDLP_NO_PLUGINS", "1").strip().lower() in {"1", "true", "yes", "y"}
    if no_plugins:
        os.environ["YTDLP_NO_PLUGINS"] = "1"

    return Settings(
        telegram_bot_token=token,
        download_dir=os.getenv("DOWNLOAD_DIR", "downloads"),
        max_file_mb=int(os.getenv("MAX_FILE_MB", "1900")),
        max_playlist_items=int(os.getenv("MAX_PLAYLIST_ITEMS", "10")),
        default_audio_quality=os.getenv("DEFAULT_AUDIO_QUALITY", "192"),
        ytdlp_no_plugins=no_plugins,
        outbound_proxy_url=os.getenv("OUTBOUND_PROXY_URL", "").strip() or None,
    )
