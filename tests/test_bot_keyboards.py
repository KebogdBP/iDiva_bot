import asyncio
import os


os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:test-token"

from app import bot as bot_module  # noqa: E402
from app.bot import (  # noqa: E402
    audio_delivery_keyboard,
    comments_keyboard,
    direct_audio_keyboard,
    document_keyboard,
    document_summary,
    image_action_keyboard,
    image_compression_keyboard,
    image_conversion_keyboard,
    is_valid_media_choice,
    media_scope_keyboard,
    playlist_confirmation_keyboard,
    uploaded_audio_conversion_keyboard,
    uploaded_cover_wait_keyboard,
    uploaded_audio_keyboard,
    uploaded_video_conversion_keyboard,
    uploaded_video_keyboard,
    video_delivery_keyboard,
)
from app.audio_parser import DirectAudioFile  # noqa: E402
from app.documents import DocumentInfo  # noqa: E402
from app.downloader import YouTubeCollectionKind  # noqa: E402


def callback_values(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_all_comments_choice_starts_export_without_confirmation(monkeypatch) -> None:
    calls = []

    async def fake_export(callback, sort: str, limit: int | None) -> None:
        calls.append((callback, sort, limit))

    callback = object()
    monkeypatch.setattr(bot_module, "run_comments_export", fake_export)

    asyncio.run(bot_module.download_all_comments(callback))

    assert calls == [(callback, "top", None)]
    callbacks = callback_values(comments_keyboard())
    assert "comments:all" in callbacks
    assert "comments:all:confirm" not in callbacks


def test_video_delivery_menu_contains_single_file_actions() -> None:
    callbacks = callback_values(video_delivery_keyboard("720", "video_quality:720"))

    assert "video_full:720" in callbacks
    assert "video_trim:720" in callbacks
    assert "video_gif:720" in callbacks
    assert "video_quality:720" in callbacks


def test_audio_delivery_menu_keeps_selected_quality_and_mode() -> None:
    callbacks = callback_values(audio_delivery_keyboard("192", "audio_quality:192", "a"))

    assert "audio_full:192" in callbacks
    assert "audio_trim:192:a" in callbacks
    assert "audio_quality:192" in callbacks


def test_direct_audio_keyboard_preserves_distinguishing_track_suffix() -> None:
    title = "Очень длинное имя исполнителя — Очень длинное название песни (минус) 2"
    markup = direct_audio_keyboard(
        [DirectAudioFile("https://example.com/2.mp3", title, "track.mp3")]
    )

    button_text = markup.inline_keyboard[0][0].text
    assert "Очень длинное имя" in button_text
    assert "(минус) 2" in button_text
    assert len(button_text) <= 60


def test_regular_playlist_scope_offers_current_item_or_whole_playlist() -> None:
    callbacks = callback_values(media_scope_keyboard("v", "1080", YouTubeCollectionKind.PLAYLIST))

    assert "media_scope:single:v:1080" in callbacks
    assert "media_scope:playlist:v:1080" in callbacks
    assert "playlist_mix:v:10:1080" not in callbacks
    assert "mode:video" in callbacks


def test_youtube_mix_scope_offers_bounded_batches() -> None:
    callbacks = callback_values(media_scope_keyboard("a", "128", YouTubeCollectionKind.MIX))

    assert "media_scope:single:a:128" in callbacks
    assert "playlist_mix:a:10:128" in callbacks
    assert "playlist_mix:a:20:128" in callbacks
    assert "media_scope:playlist:a:128" not in callbacks


def test_playlist_confirmation_preserves_mode_and_quality() -> None:
    callbacks = callback_values(playlist_confirmation_keyboard("c", "96"))

    assert "playlist_start:c:96" in callbacks
    assert "audio_compress_quality:96" in callbacks


def test_playlist_choice_accepts_only_menu_modes_and_qualities() -> None:
    assert is_valid_media_choice("v", "1080")
    assert is_valid_media_choice("a", "original")
    assert is_valid_media_choice("c", "64")
    assert not is_valid_media_choice("v", "original")
    assert not is_valid_media_choice("a", "96")
    assert not is_valid_media_choice("unknown", "128")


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


def test_uploaded_audio_menu_offers_conversion() -> None:
    callbacks = callback_values(uploaded_audio_keyboard())

    assert "media_audio_convert_menu" in callbacks
    assert "media_cover:audio" in callbacks


def test_uploaded_audio_conversion_menu_offers_popular_formats() -> None:
    callbacks = callback_values(uploaded_audio_conversion_keyboard())

    assert {
        "media_audio_convert:mp3",
        "media_audio_convert:wav",
        "media_audio_convert:m4a",
        "media_audio_convert:flac",
        "media_audio_convert:ogg",
        "media_audio_convert:opus",
    }.issubset(callbacks)
    assert "media_audio_convert_back" in callbacks


def test_uploaded_video_menu_offers_conversion() -> None:
    callbacks = callback_values(uploaded_video_keyboard())

    assert "media_video_convert_menu" in callbacks
    assert "media_cover:video" in callbacks


def test_uploaded_cover_wait_menu_can_return_to_media() -> None:
    assert "media_cover_back:audio" in callback_values(uploaded_cover_wait_keyboard("audio"))
    assert "media_cover_back:video" in callback_values(uploaded_cover_wait_keyboard("video"))


def test_uploaded_video_conversion_menu_offers_popular_formats() -> None:
    callbacks = callback_values(uploaded_video_conversion_keyboard())

    assert {
        "media_video_convert:mp4",
        "media_video_convert:webm",
        "media_video_convert:mov",
        "media_video_convert:mkv",
        "media_video_extract_audio:mp3",
        "media_video_extract_audio:m4a",
        "media_video_extract_audio:wav",
    }.issubset(callbacks)
    assert "media_video_convert_back" in callbacks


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
