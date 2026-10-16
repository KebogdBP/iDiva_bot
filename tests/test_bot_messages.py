import os


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app.bot import media_download_error_text  # noqa: E402


def test_youtube_access_error_explains_that_another_vpn_region_is_needed() -> None:
    text = media_download_error_text(
        "скачать аудио",
        RuntimeError("Sign in to confirm you're not a bot"),
    )

    assert "YouTube ограничил доступ" in text
    assert "другой VPN-регион" in text
    assert "Sign in" not in text


def test_regular_download_error_keeps_original_details() -> None:
    text = media_download_error_text("скачать видео", RuntimeError("disk is full"))

    assert text == "Не получилось скачать видео: disk is full"
