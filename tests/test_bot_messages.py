import os


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app.bot import media_download_error_text  # noqa: E402


def test_youtube_antibot_error_explains_temporary_verification() -> None:
    text = media_download_error_text(
        "скачать аудио",
        RuntimeError("Sign in to confirm you're not a bot"),
    )

    assert "временно проверяет запросы" in text
    assert "повторила загрузку через VPN" in text
    assert "VPN-регион" not in text
    assert "Sign in" not in text


def test_youtube_region_error_explains_that_another_region_is_needed() -> None:
    text = media_download_error_text(
        "скачать видео",
        RuntimeError("This video is not available in your country"),
    )

    assert "недоступен в текущем VPN-регионе" in text
    assert "другой регион" in text


def test_youtube_unavailable_error_does_not_blame_region() -> None:
    text = media_download_error_text(
        "скачать видео",
        RuntimeError("Video unavailable"),
    )

    assert "ролик недоступен" in text
    assert "VPN-регион" not in text


def test_regular_download_error_keeps_original_details() -> None:
    text = media_download_error_text("скачать видео", RuntimeError("disk is full"))

    assert text == "Не получилось скачать видео: disk is full"


def test_download_error_confirms_support_notification_only_after_delivery() -> None:
    error = RuntimeError("disk is full")

    without_support = media_download_error_text("скачать видео", error)
    with_support = media_download_error_text(
        "скачать видео",
        error,
        support_notified=True,
    )

    assert "техподдержке" not in without_support
    assert "передала ссылку техподдержке" in with_support
