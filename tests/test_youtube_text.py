from pathlib import Path

import pytest

from app.downloader import (
    Downloader,
    SubtitleTrack,
    format_comments_text,
    format_subtitles_text,
    is_youtube_url,
    select_subtitle_tracks,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com/watch?v=abc",
        "https://www.youtube.com/watch?v=abc",
        "https://m.youtube.com/watch?v=abc",
        "https://youtu.be/abc",
    ],
)
def test_is_youtube_url(url: str) -> None:
    assert is_youtube_url(url)


def test_is_youtube_url_rejects_spoofed_and_unrelated_hosts() -> None:
    assert not is_youtube_url("https://youtube.com.evil.example/watch?v=abc")
    assert not is_youtube_url("https://example.com/watch?v=abc")


def test_select_subtitle_tracks_prioritizes_manual_and_deduplicates_languages() -> None:
    tracks = select_subtitle_tracks({
        "subtitles": {
            "fr": [{"name": "Francais"}],
            "ru": [{"name": "Russian"}],
            "live_chat": [{"name": "Chat"}],
        },
        "automatic_captions": {
            "ru": [{"name": "Russian auto"}],
            "en": [{"name": "English"}],
        },
    })

    assert tracks == [
        SubtitleTrack(language="ru", name="Russian", automatic=False),
        SubtitleTrack(language="fr", name="Francais", automatic=False),
        SubtitleTrack(language="en", name="English", automatic=True),
    ]


def test_list_subtitle_tracks_requests_manual_and_automatic_tracks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_opts = {}

    class FakeYdl:
        def __init__(self, opts):
            captured_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            assert download is False
            return {
                "subtitles": {"ru": [{"name": "Russian"}]},
                "automatic_captions": {"en": [{"name": "English"}]},
            }

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, allow_private_urls=True)

    tracks = downloader._list_subtitle_tracks_sync("https://youtube.com/watch?v=abc")

    assert captured_opts["writesubtitles"] is True
    assert captured_opts["writeautomaticsub"] is True
    assert "listsubtitles" not in captured_opts
    assert captured_opts["skip_download"] is True
    assert [track.language for track in tracks] == ["ru", "en"]


@pytest.mark.parametrize(
    ("track", "manual_enabled", "automatic_enabled"),
    [
        (SubtitleTrack("ru", "Russian", False), True, False),
        (SubtitleTrack("en", "English", True), False, True),
    ],
)
def test_download_subtitle_uses_selected_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    track: SubtitleTrack,
    manual_enabled: bool,
    automatic_enabled: bool,
) -> None:
    captured_opts = {}

    class FakeYdl:
        def __init__(self, opts):
            captured_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            assert download is True
            output = Path(captured_opts["outtmpl"]).parent / f"Video.{track.language}.json3"
            output.write_text(
                '{"events":[{"segs":[{"utf8":"First line\\nSecond &amp; line"}]}]}',
                encoding="utf-8",
            )
            return {"title": "Video"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, allow_private_urls=True)

    result = downloader._download_subtitle_sync("https://youtube.com/watch?v=abc", track)

    assert captured_opts["writesubtitles"] is manual_enabled
    assert captured_opts["writeautomaticsub"] is automatic_enabled
    assert captured_opts["subtitleslangs"] == [track.language]
    assert captured_opts["subtitlesformat"] == "json3"
    assert result.kind == "document"
    assert result.path.suffix == ".txt"
    content = result.path.read_text(encoding="utf-8")
    assert "First line" in content
    assert "Second & line" in content


def test_format_subtitles_text_adds_metadata_and_removes_duplicate_lines() -> None:
    text = format_subtitles_text(
        "Video",
        SubtitleTrack("ru", "Russian", True),
        {
            "events": [
                {"segs": [{"utf8": "  Первая   строка  \n"}]},
                {"segs": [{"utf8": "Первая строка"}]},
                {"segs": [{"utf8": "Вторая &amp; строка"}]},
            ],
        },
    )

    assert "Язык: ru" in text
    assert "Источник: автоматические" in text
    assert text.count("Первая строка") == 1
    assert "Вторая & строка" in text


def test_format_subtitles_text_rejects_empty_transcript() -> None:
    with pytest.raises(RuntimeError, match="не содержат текста"):
        format_subtitles_text("Video", SubtitleTrack("en", "English", False), {"events": []})


def test_download_comments_applies_limit_and_exports_utf8_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_opts = {}

    class FakeYdl:
        def __init__(self, opts):
            captured_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            assert download is False
            return {
                "title": "Test video",
                "comments": [
                    {"author": "Alice", "text": "First", "like_count": 7},
                    {"author": "Bob", "text": "Second", "like_count": 3},
                    {"author": "Eve", "text": "Third", "like_count": 1},
                ],
            }

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, allow_private_urls=True)

    result = downloader._download_comments_sync("https://youtube.com/watch?v=abc", "new", 2)
    content = result.path.read_text(encoding="utf-8")

    youtube_args = captured_opts["extractor_args"]["youtube"]
    assert captured_opts["getcomments"] is True
    assert youtube_args == {
        "comment_sort": ["new"],
        "player_client": ["web_embedded"],
        "max_comments": ["2"],
    }
    assert "Сортировка: новые" in content
    assert "Количество: 2" in content
    assert "Alice" in content
    assert "Bob" in content
    assert "Eve" not in content
    assert result.path.suffix == ".txt"
    assert result.kind == "document"


def test_download_all_comments_does_not_set_ytdlp_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_opts = {}

    class FakeYdl:
        def __init__(self, opts):
            captured_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            return {"title": "Test", "comments": [{"author": "A", "text": "One"}]}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, allow_private_urls=True)

    result = downloader._download_comments_sync("https://youtube.com/watch?v=abc", "top", None)

    youtube_args = captured_opts["extractor_args"]["youtube"]
    assert youtube_args == {
        "comment_sort": ["top"],
        "player_client": ["web_embedded"],
    }
    assert result.path.name.endswith("-comments-top-all.txt")


def test_format_comments_text_marks_replies_and_removes_null_bytes() -> None:
    text = format_comments_text(
        "Video",
        "https://youtube.com/watch?v=abc",
        [{"author": "A\x00", "text": "Reply\x00", "parent": "UC123", "like_count": 2}],
        "top",
    )

    assert "\x00" not in text
    assert "ответ на UC123" in text
    assert "лайков: 2" in text
