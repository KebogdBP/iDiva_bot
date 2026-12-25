from app.config import get_settings
import pytest


def test_get_settings_reads_direct_download_options(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://127.0.0.1:8081")
    monkeypatch.setenv("TELEGRAM_LOCAL_STORAGE_ROOT", "/srv/telegram-data")
    monkeypatch.setenv("DOCUMENT_MAX_FILE_MB", "80")
    monkeypatch.setenv("TELEGRAM_UPLOAD_LIMIT_MB", "45")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://192.168.1.102:8088")
    monkeypatch.setenv("FILE_SHARE_HOST", "127.0.0.1")
    monkeypatch.setenv("FILE_SHARE_PORT", "9000")
    monkeypatch.setenv("FILE_SHARE_TTL_HOURS", "12")
    monkeypatch.setenv("FILE_SHARE_DIR", "/tmp/shared")
    monkeypatch.setenv("GIF_MAX_SECONDS", "15")
    monkeypatch.setenv("GIF_WIDTH", "360")
    monkeypatch.setenv("GIF_FPS", "10")
    monkeypatch.setenv("TELEGRAM_REQUEST_TIMEOUT_SECONDS", "240")
    monkeypatch.setenv("YTDLP_CONCURRENT_FRAGMENTS", "6")
    monkeypatch.setenv("YTDLP_USE_ARIA2C", "1")
    monkeypatch.setenv("ALLOW_PRIVATE_URLS", "1")
    monkeypatch.setenv("MAX_CONCURRENT_JOBS", "3")
    monkeypatch.setenv("MAX_PLAYLIST_AUDIO_ITEMS", "40")
    monkeypatch.setenv("MAX_PLAYLIST_VIDEO_ITEMS", "12")
    monkeypatch.setenv("SUPPORT_CHAT_ID", "5275945091")
    monkeypatch.setenv("YOUTUBE_COOKIES_FILE", "/tmp/youtube-cookies.txt")

    settings = get_settings()

    assert settings.telegram_api_base_url == "http://127.0.0.1:8081"
    assert settings.telegram_local_storage_root == "/srv/telegram-data"
    assert settings.document_max_file_mb == 80
    assert settings.telegram_upload_limit_mb == 45
    assert settings.public_base_url == "http://192.168.1.102:8088"
    assert settings.file_share_host == "127.0.0.1"
    assert settings.file_share_port == 9000
    assert settings.file_share_ttl_hours == 12
    assert settings.file_share_dir == "/tmp/shared"
    assert settings.gif_max_seconds == 15
    assert settings.gif_width == 360
    assert settings.gif_fps == 10
    assert settings.download_cleanup_age_hours == 24
    assert settings.download_cleanup_interval_seconds == 3600
    assert settings.telegram_request_timeout_seconds == 240
    assert settings.ytdlp_concurrent_fragments == 6
    assert settings.ytdlp_use_aria2c is True
    assert settings.allow_private_urls is True
    assert settings.max_concurrent_jobs == 3
    assert settings.max_playlist_audio_items == 40
    assert settings.max_playlist_video_items == 12
    assert settings.support_chat_id == 5275945091
    assert settings.youtube_cookies_file == "/tmp/youtube-cookies.txt"


def test_get_settings_rejects_invalid_support_chat_id(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("SUPPORT_CHAT_ID", "not-a-chat")

    with pytest.raises(RuntimeError, match="SUPPORT_CHAT_ID must be an integer"):
        get_settings()


def test_get_settings_reads_download_cleanup_options(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("DOWNLOAD_CLEANUP_AGE_HOURS", "48")
    monkeypatch.setenv("DOWNLOAD_CLEANUP_INTERVAL_SECONDS", "600")

    settings = get_settings()

    assert settings.download_cleanup_age_hours == 48
    assert settings.download_cleanup_interval_seconds == 600


def test_get_settings_raises_upload_limit_for_local_bot_api(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://127.0.0.1:8081")
    monkeypatch.delenv("TELEGRAM_UPLOAD_LIMIT_MB", raising=False)

    settings = get_settings()

    assert settings.telegram_upload_limit_mb == 1900


def test_get_settings_rejects_invalid_integer(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("MAX_FILE_MB", "big")

    with pytest.raises(RuntimeError, match="MAX_FILE_MB must be an integer"):
        get_settings()


def test_get_settings_rejects_non_positive_integer(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("GIF_FPS", "0")

    with pytest.raises(RuntimeError, match="GIF_FPS must be at least 1"):
        get_settings()


def test_get_settings_can_disable_aria2c(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("YTDLP_USE_ARIA2C", "0")

    settings = get_settings()

    assert settings.ytdlp_use_aria2c is False


def test_get_settings_disables_aria2c_by_default(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.delenv("YTDLP_USE_ARIA2C", raising=False)

    settings = get_settings()

    assert settings.ytdlp_use_aria2c is False
