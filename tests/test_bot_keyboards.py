import os


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app.bot import (  # noqa: E402
    audio_delivery_keyboard,
    document_keyboard,
    document_summary,
    image_action_keyboard,
    image_compression_keyboard,
    image_conversion_keyboard,
    playlist_limit_keyboard,
    video_delivery_keyboard,
)
from app.documents import DocumentInfo  # noqa: E402


def callback_values(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_video_playlist_choice_appears_only_for_collection() -> None:
    single = callback_values(video_delivery_keyboard("720"))
    playlist = callback_values(video_delivery_keyboard("720", is_playlist=True))

    assert "playlist_options:video:720" not in single
    assert "playlist_options:video:720" in playlist
    assert "video_full:720" in playlist


def test_audio_playlist_choice_keeps_selected_quality() -> None:
    callbacks = callback_values(audio_delivery_keyboard("192", "mode:audio", is_playlist=True))

    assert "playlist_options:audio:192" in callbacks
    assert "audio_full:192" in callbacks


def test_playlist_limit_keyboard_preserves_kind_and_quality() -> None:
    callbacks = callback_values(playlist_limit_keyboard("video", "1080"))

    assert "playlist_video:3:1080" in callbacks
    assert "playlist_video:5:1080" in callbacks
    assert "playlist_video:10:1080" in callbacks
    assert "video_quality:1080" in callbacks


def test_image_action_keyboard_offers_compression_and_conversion() -> None:
    callbacks = callback_values(image_action_keyboard())

    assert "image:compress_menu" in callbacks
    assert "image:convert_menu" in callbacks
    assert "doc:save" in callbacks


def test_image_conversion_keyboard_offers_common_formats() -> None:
    callbacks = callback_values(image_conversion_keyboard())

    assert "image:convert:png" in callbacks
    assert "image:convert:jpeg" in callbacks
    assert "image:convert:webp" in callbacks


def test_image_compression_keyboard_offers_three_profiles() -> None:
    callbacks = callback_values(image_compression_keyboard())

    assert "image:compress:light" in callbacks
    assert "image:compress:balanced" in callbacks
    assert "image:compress:strong" in callbacks


def test_image_document_uses_image_actions_and_summary(tmp_path) -> None:
    path = tmp_path / "photo.png"
    path.write_bytes(b"image")
    info = DocumentInfo(
        path=path,
        title="photo.png",
        extension=".png",
        kind="image",
        size_bytes=5,
        image_width=1200,
        image_height=800,
        image_format="PNG",
    )

    assert "image:convert_menu" in callback_values(document_keyboard(info))
    assert "PNG · 1200×800" in document_summary(info)
