import os


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app.bot import (  # noqa: E402
    audio_delivery_keyboard,
    playlist_limit_keyboard,
    video_delivery_keyboard,
)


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
