import json
import os
import socket
from pathlib import Path
import time

import pytest
import yt_dlp

from app.audio_parser import find_direct_audio_links, make_requests_proxies
from app.downloader import (
    DownloadCancelled,
    Downloader,
    UnsupportedVkAudioTrack,
    _base_opts,
    clean_single_video_url,
    extract_first_url,
    format_bytes_per_second,
    format_time,
    is_explicit_playlist_url,
    is_known_media_platform_url,
    is_vk_audio_track_url,
    make_progress_hook,
    parse_time_input,
    safe_name,
    single_item_url,
    TrimRequest,
    uploaded_media_kind,
    YouTubeCollectionKind,
    youtube_collection_context,
    youtube_collection_url,
)


def test_youtube_dl_vk_extractor_accepts_subtitle_without_title() -> None:
    player_json = json.dumps({
        "params": [{
            "subs": [{
                "lang": "ru",
                "title": None,
                "url": "https://example.com/subtitle.srt",
            }],
        }],
    })

    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        extractor = ydl.get_info_extractor("VK")
        parsed = extractor._parse_json(player_json, "video-id")

    assert parsed["params"][0]["subs"][0]["title"] == ".srt"


def test_youtube_dl_vk_extractor_accepts_nested_payload_subtitle_without_title() -> None:
    payload = {
        "payload": [
            "0",
            [
                "html",
                {
                    "player": {
                        "params": [{
                            "subs": [{
                                "lang": "ru",
                                "title": None,
                                "url": "https://example.com/subtitle.srt",
                            }],
                        }],
                    },
                },
            ],
        ],
    }

    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        extractor = ydl.get_info_extractor("VK")
        extractor._download_json_handle = lambda *args, **kwargs: (payload, None)
        parsed = extractor._download_json("https://vk.com/al_video.php", "video-id")

    subtitle = parsed["payload"][1][1]["player"]["params"][0]["subs"][0]
    assert subtitle["title"] == ".srt"


def test_vk_subtitle_workaround_does_not_change_other_extractors() -> None:
    player_json = json.dumps({
        "params": [{
            "subs": [{"title": None}],
        }],
    })

    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        extractor = ydl.get_info_extractor("Youtube")
        parsed = extractor._parse_json(player_json, "video-id")

    assert parsed["params"][0]["subs"][0]["title"] is None


def test_extract_first_url() -> None:
    assert extract_first_url("go https://youtu.be/abc now") == "https://youtu.be/abc"
    assert extract_first_url("go https://youtu.be/abc, now") == "https://youtu.be/abc"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://vk.ru/audio-2001802533_147802533", True),
        ("https://m.vk.com/audio12_34/?from=share", True),
        ("https://vk.ru/video-2001802533_147802533", False),
        ("https://vk.ru/audio-2001802533_147802533.mp3", False),
        ("https://vk.ru.example/audio-2001802533_147802533", False),
    ],
)
def test_vk_audio_track_url_matches_track_pages_only(url: str, expected: bool) -> None:
    assert is_vk_audio_track_url(url) is expected


def test_vk_audio_track_is_rejected_before_extraction(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("app.downloader.validate_public_url", lambda *args, **kwargs: None)

    def unexpected_extractor(*args, **kwargs):
        pytest.fail("A VK Music track page should not reach yt-dlp")

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", unexpected_extractor)
    downloader = Downloader(str(tmp_path), max_file_mb=2)
    with pytest.raises(UnsupportedVkAudioTrack, match="VK Музыке"):
        downloader._download_audio_sync("https://vk.ru/audio-2001802533_147802533", "original")

    assert list(tmp_path.iterdir()) == []


def test_clean_single_video_url_removes_playlist_parameters() -> None:
    assert clean_single_video_url("https://youtube.com/watch?v=abc&list=xyz&index=2") == "https://youtube.com/watch?v=abc"
    assert clean_single_video_url("https://youtube.com/watch?list=xyz&v=abc") == "https://youtube.com/watch?v=abc"
    assert clean_single_video_url(
        "https://m.youtube.com/watch?v=abc&list=RDabc&start_radio=1&ra=m"
    ) == "https://m.youtube.com/watch?v=abc"


def test_explicit_youtube_playlist_url() -> None:
    assert is_explicit_playlist_url("https://www.youtube.com/playlist?list=PL123")
    assert is_explicit_playlist_url("https://www.youtube.com/watch?list=PL123")
    assert not is_explicit_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123")
    assert not is_explicit_playlist_url("https://youtube.com.evil.example/playlist?list=PL123")
    assert not is_explicit_playlist_url("https://example.com/playlist?list=PL123")


def test_youtube_video_inside_playlist_has_collection_context() -> None:
    url = "https://www.youtube.com/watch?v=7pxEO13Kprw&list=PLch_mi4xrD3w"

    context = youtube_collection_context(url)

    assert context is not None
    assert context.kind == YouTubeCollectionKind.PLAYLIST
    assert context.list_id == "PLch_mi4xrD3w"
    assert context.has_current_item is True
    assert youtube_collection_url(url) == "https://www.youtube.com/playlist?list=PLch_mi4xrD3w"


def test_youtube_mix_is_distinguished_from_regular_playlist() -> None:
    url = "https://m.youtube.com/watch?v=Rzt4aj2ydSg&list=RDRzt4aj2ydSg&start_radio=1&ra=m"

    context = youtube_collection_context(url)

    assert context is not None
    assert context.kind == YouTubeCollectionKind.MIX
    assert context.has_current_item is True
    assert youtube_collection_url(url) == url


def test_collection_context_rejects_spoofed_youtube_host() -> None:
    assert youtube_collection_context("https://youtube.com.evil.example/watch?v=x&list=PL123") is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/@creator",
        "https://m.youtube.com/@creator?ra=m",
        "https://www.youtube.com/channel/UC123/videos",
        "https://www.youtube.com/c/creator/videos",
        "https://www.youtube.com/user/creator",
    ],
)
def test_youtube_channel_is_treated_as_playlist(url: str) -> None:
    assert is_explicit_playlist_url(url)


def test_single_item_url_preserves_collection_and_cleans_video_url() -> None:
    collection = "https://m.youtube.com/@creator?ra=m"
    video = "https://youtube.com/watch?v=abc&list=PL123&index=4"

    assert single_item_url(collection) == collection
    assert single_item_url(video) == "https://youtube.com/watch?v=abc"


@pytest.mark.parametrize(
    ("filename", "mime_type", "expected"),
    [
        ("voice.mp3", "application/octet-stream", "audio"),
        ("movie.MP4", "application/octet-stream", "video"),
        ("clip.bin", "video/mp4", "video"),
        ("sound.bin", "audio/mpeg", "audio"),
        ("document.pdf", "application/pdf", None),
    ],
)
def test_uploaded_media_kind_uses_mime_and_extension(
    filename: str,
    mime_type: str,
    expected: str | None,
) -> None:
    assert uploaded_media_kind(filename, mime_type) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc",
        "https://youtu.be/abc",
        "https://www.instagram.com/reel/abc/",
        "https://m.vk.com/video1_2",
        "https://rutube.ru/video/abc/",
    ],
)
def test_known_media_platform_url(url: str) -> None:
    assert is_known_media_platform_url(url)


def test_known_media_platform_url_rejects_spoofed_and_generic_hosts() -> None:
    assert not is_known_media_platform_url("https://youtube.com.evil.example/watch?v=abc")
    assert not is_known_media_platform_url("https://example.com/music")


def test_format_time() -> None:
    assert format_time(65) == "01:05"
    assert format_time(3661) == "01:01:01"


def test_parse_time_input() -> None:
    assert parse_time_input("125") == 125
    assert parse_time_input("2:05") == 125
    assert parse_time_input("1:02:03") == 3723

    with pytest.raises(ValueError):
        parse_time_input("")
    with pytest.raises(ValueError):
        parse_time_input("1:70")


def test_trim_request_duration() -> None:
    assert TrimRequest(start=10, end=15).duration() == 5
    assert TrimRequest(start=None, end=15).duration() == 15
    assert TrimRequest(start=10, end=None).duration() is None


def test_format_bytes_per_second() -> None:
    assert format_bytes_per_second(None) is None
    assert format_bytes_per_second(500) == "500 B/s"
    assert format_bytes_per_second(2048) == "2.0 KB/s"
    assert format_bytes_per_second(2 * 1024 * 1024) == "2.0 MB/s"


def test_make_requests_proxies() -> None:
    assert make_requests_proxies(None) is None
    assert make_requests_proxies("http://127.0.0.1:10810") == {
        "http": "http://127.0.0.1:10810",
        "https": "http://127.0.0.1:10810",
    }


def test_progress_hook_reports_download_and_finished() -> None:
    snapshots = []
    hook = make_progress_hook(snapshots.append)

    hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "speed": 1024, "eta": 5})
    hook({"status": "finished"})

    assert snapshots[0].stage == "Скачивание"
    assert snapshots[0].percent == 50
    assert snapshots[0].speed == "1.0 KB/s"
    assert snapshots[0].eta == "00:05"
    assert snapshots[1].stage == "Обработка"


def test_progress_hook_cancels_before_update() -> None:
    hook = make_progress_hook(on_progress=lambda progress: None, should_cancel=lambda: True)

    with pytest.raises(DownloadCancelled):
        hook({"status": "downloading"})


def test_safe_name() -> None:
    assert safe_name('bad/name:"x"') == "bad_name__x_"


def test_cleanup_removes_job_directory(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=1)
    job_dir = downloader.download_dir / "job"
    job_dir.mkdir()
    file_path = job_dir / "file.mp3"
    file_path.write_bytes(b"ok")

    downloader.cleanup(file_path)

    assert not job_dir.exists()


def test_cleanup_keeps_download_root(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=1)
    file_path = downloader.download_dir / "file.mp3"
    file_path.write_bytes(b"ok")

    downloader.cleanup(file_path)

    assert downloader.download_dir.exists()


def test_cleanup_stale_downloads_removes_only_old_children(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=1)
    old_dir = downloader.download_dir / "old"
    fresh_dir = downloader.download_dir / "fresh"
    old_dir.mkdir()
    fresh_dir.mkdir()
    (old_dir / "file.mp4").write_bytes(b"old")
    (fresh_dir / "file.mp4").write_bytes(b"fresh")
    old_time = time.time() - 48 * 3600
    fresh_time = time.time()
    for path in (old_dir / "file.mp4", old_dir):
        path.touch()
        os.utime(path, (old_time, old_time))
    for path in (fresh_dir / "file.mp4", fresh_dir):
        path.touch()
        os.utime(path, (fresh_time, fresh_time))

    removed = downloader.cleanup_stale_downloads(max_age_seconds=24 * 3600)

    assert removed == 1
    assert not old_dir.exists()
    assert fresh_dir.exists()


def test_invalid_quality_is_rejected_before_ytdlp(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=1)

    with pytest.raises(ValueError, match="Unsupported video quality"):
        downloader._download_video_sync("https://example.com/video", "144")

    with pytest.raises(ValueError, match="Unsupported audio quality"):
        downloader._download_audio_sync("https://example.com/video", "999")


def test_direct_audio_parser_finds_and_deduplicates_links(monkeypatch: pytest.MonkeyPatch) -> None:
    html = """
    <html>
      <head><title>Album - Site</title></head>
      <body>
        <audio src="/media/song.mp3?token=1"></audio>
        <a data-src="/media/song.mp3?token=2">Original Song</a>
        <script>source: "https://cdn.example.com/track.m4a"</script>
      </body>
    </html>
    """

    class FakeResponse:
        text = html

        def raise_for_status(self) -> None:
            return None

    captured_kwargs = {}

    def fake_get(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr("app.audio_parser.requests.get", fake_get)
    monkeypatch.setattr(
        "app.security.socket.getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("93.184.216.34", 443))],
    )

    files, title = find_direct_audio_links("https://example.com/page", proxy_url="http://127.0.0.1:10810")

    assert title == "Album"
    assert [file.url for file in files] == [
        "https://example.com/media/song.mp3?token=1",
        "https://cdn.example.com/track.m4a",
    ]
    assert [file.title for file in files] == ["Original Song", "track"]
    assert captured_kwargs["proxies"] == {
        "http": "http://127.0.0.1:10810",
        "https": "http://127.0.0.1:10810",
    }


def test_direct_audio_parser_uses_original_track_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    html = """
    <html>
      <head><title>Как жизнь прожил ты - fonki.pro</title></head>
      <body>
        <span
          data-audio-file="/storage/music/Q04heRZSTiiTRI54YkFHFgWq6m8MueMD6hpCMU5B.mp3"
          data-artist-name="Авана"
          data-audio-name="Как жизнь прожил ты"
        ></span>
        <div
          data-sp-src="/uploads/2016050613365024.mp3"
          data-sp-name="Авана - Как жизнь прожил ты (минус) 0 - fonki.pro.mp3"
        >
          <div data-source="/uploads/2016050613365024.mp3"></div>
        </div>
        <div
          data-sp-src="/uploads/2017042117492156.mp3"
          data-sp-name="Авана - Как жизнь прожил ты (минус) 1 - fonki.pro.mp3"
        ></div>
      </body>
    </html>
    """

    class FakeResponse:
        text = html

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr("app.audio_parser.requests.get", lambda *args, **kwargs: FakeResponse())
    monkeypatch.setattr(
        "app.security.socket.getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("93.184.216.34", 443))],
    )

    files, _ = find_direct_audio_links("https://example.com/song")

    assert [file.title for file in files] == [
        "Авана — Как жизнь прожил ты",
        "Авана - Как жизнь прожил ты (минус) 0",
        "Авана - Как жизнь прожил ты (минус) 1",
    ]
    assert [file.filename for file in files] == [
        "Авана — Как жизнь прожил ты.mp3",
        "Авана - Как жизнь прожил ты (минус) 0.mp3",
        "Авана - Как жизнь прожил ты (минус) 1.mp3",
    ]


def test_direct_audio_download_rejects_large_content_length(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=1, proxy_url="http://127.0.0.1:10810")

    class FakeResponse:
        headers = {"content-length": str(2 * 1024 * 1024)}

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, chunk_size: int):
            yield b"x"

    captured_kwargs = {}

    def fake_get(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr("app.downloader.requests.get", fake_get)

    from app.audio_parser import DirectAudioFile

    with pytest.raises(RuntimeError, match="слишком большой"):
        downloader._download_direct_audio_sync(DirectAudioFile("https://example.com/a.mp3", "a", "a.mp3"))

    assert list(downloader.download_dir.iterdir()) == []
    assert captured_kwargs["proxies"] == {
        "http": "http://127.0.0.1:10810",
        "https": "http://127.0.0.1:10810",
    }


def test_video_download_uses_quality_limited_format(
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
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Video").replace("%(ext)s", "mp4"))
            output.write_bytes(b"x" * 1024 * 1024)
            return {"title": "Video", "ext": "mp4"}

        def prepare_filename(self, info):
            return str(Path(captured_opts["outtmpl"].replace("%(title).120s", info["title"]).replace("%(ext)s", "mp4")))

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    monkeypatch.setattr(
        Downloader,
        "_ensure_telegram_video_compatible",
        lambda self, path, *args, **kwargs: path,
    )
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, proxy_url="http://127.0.0.1:10810")

    result = downloader._download_video_sync("https://youtube.com/watch?v=abc&list=playlist", "720")

    assert "[height<=720]" in captured_opts["format"]
    assert "best[ext=mp4]/best" in captured_opts["format"]
    assert captured_opts["noplaylist"] is True
    assert captured_opts["playlist_items"] == "1"
    assert captured_opts["playlistend"] == 1
    assert captured_opts["proxy"] == "http://127.0.0.1:10810"
    assert result.path.exists()


def test_youtube_download_retries_direct_when_proxy_reports_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    attempts: list[str | None] = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            attempts.append(self.opts.get("proxy"))
            if self.opts.get("proxy"):
                raise yt_dlp.utils.DownloadError("ERROR: [youtube] abc: Video unavailable")
            output = Path(
                self.opts["outtmpl"]
                .replace("%(title).120s", "Audio")
                .replace("%(ext)s", "mp3")
            )
            output.write_bytes(b"audio")
            return {"title": "Audio", "ext": "mp3"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(
        str(tmp_path / "downloads"),
        max_file_mb=2,
        proxy_url="http://127.0.0.1:10810",
    )

    result = downloader._download_audio_sync(
        "https://www.youtube.com/watch?v=abc",
        "128",
    )

    assert attempts == ["http://127.0.0.1:10810", None]
    assert result.path.read_bytes() == b"audio"


def test_youtube_antibot_waits_and_retries_through_same_proxy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    attempts: list[str | None] = []
    delays: list[float] = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            attempts.append(self.opts.get("proxy"))
            if len(attempts) == 1:
                raise yt_dlp.utils.DownloadError("Sign in to confirm you're not a bot")
            output = Path(
                self.opts["outtmpl"]
                .replace("%(title).120s", "Audio")
                .replace("%(ext)s", "mp3")
            )
            output.write_bytes(b"audio")
            return {"title": "Audio", "ext": "mp3"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    monkeypatch.setattr("app.downloader.time.sleep", delays.append)
    downloader = Downloader(
        str(tmp_path / "downloads"),
        max_file_mb=2,
        proxy_url="http://127.0.0.1:10810",
    )

    result = downloader._download_audio_sync(
        "https://www.youtube.com/watch?v=abc",
        "128",
    )

    assert attempts == ["http://127.0.0.1:10810", "http://127.0.0.1:10810"]
    assert delays == [5]
    assert result.path.read_bytes() == b"audio"


def test_proxy_failure_does_not_bypass_proxy_for_other_sites(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    attempts: list[str | None] = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            attempts.append(self.opts.get("proxy"))
            raise yt_dlp.utils.DownloadError("Video unavailable")

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(
        str(tmp_path / "downloads"),
        max_file_mb=2,
        proxy_url="http://127.0.0.1:10810",
    )

    with pytest.raises(yt_dlp.utils.DownloadError):
        downloader._download_audio_sync("https://example.com/audio", "128")

    assert attempts == ["http://127.0.0.1:10810"]


def test_rutube_vpn_rejection_retries_direct(monkeypatch, tmp_path: Path) -> None:
    attempts = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url, download):
            attempts.append(self.opts.get("proxy"))
            if self.opts.get("proxy"):
                raise yt_dlp.utils.DownloadError("Видео недоступно по решению правообладателя или у вас включён VPN")
            return {"title": "Video", "formats": []}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path), max_file_mb=2, proxy_url="http://proxy")
    downloader._extract_info_with_network_fallback("https://rutube.ru/video/abc/", {"proxy": "http://proxy"}, download=False)

    # A proxy is only retried directly when the source explicitly names VPN.
    assert attempts == ["http://proxy", None]


def test_tiktok_region_rejection_retries_direct(monkeypatch, tmp_path: Path) -> None:
    attempts = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url, download):
            attempts.append((self.opts.get("proxy"), download))
            if self.opts.get("proxy"):
                raise yt_dlp.utils.DownloadError("[TikTok] Video not available, status code 10231")
            return {"title": "Video", "formats": [{"format_id": "play"}]}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path), max_file_mb=2, proxy_url="http://proxy")
    info, _ = downloader._extract_info_with_network_fallback(
        "https://vt.tiktok.com/ZSt8rqemc/", {"proxy": "http://proxy"}, download=False
    )

    assert info["title"] == "Video"
    assert attempts == [("http://proxy", False), (None, False)]


def test_tiktok_other_failure_does_not_retry_direct(monkeypatch, tmp_path: Path) -> None:
    attempts = []

    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url, download):
            attempts.append(self.opts.get("proxy"))
            raise yt_dlp.utils.DownloadError("[TikTok] Video is private")

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path), max_file_mb=2, proxy_url="http://proxy")
    with pytest.raises(yt_dlp.utils.DownloadError):
        downloader._extract_info_with_network_fallback(
            "https://vt.tiktok.com/ZSt8rqemc/", {"proxy": "http://proxy"}, download=False
        )
    assert attempts == ["http://proxy"]


def test_youtube_cookie_file_is_used_when_present(monkeypatch, tmp_path: Path) -> None:
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n")
    seen = []

    class FakeYdl:
        def __init__(self, opts):
            seen.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url, download):
            return {"title": "Video"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path), max_file_mb=2, youtube_cookies_file=str(cookie_file))
    downloader._extract_info_with_network_fallback("https://youtube.com/watch?v=abc", {}, download=False)
    assert seen[0]["cookiefile"] == str(cookie_file)


def test_480p_prefers_single_telegram_compatible_stream(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    video_format = downloader._video_format("480")

    progressive = "best[ext=mp4][vcodec^=avc1][acodec!=none][height<=480]"
    split_stream = "bestvideo[ext=mp4][vcodec^=avc1][height<=480]+bestaudio[ext=m4a]"
    assert video_format.index(progressive) < video_format.index(split_stream)


def test_720p_keeps_high_quality_split_stream_first(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    video_format = downloader._video_format("720")

    assert video_format.startswith(
        "bestvideo[ext=mp4][vcodec^=avc1][height<=720]+bestaudio[ext=m4a]"
    )


def test_video_download_cleans_workdir_on_ytdlp_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class FakeYdl:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            Path(self.opts["outtmpl"]).parent.mkdir(parents=True, exist_ok=True)
            (Path(self.opts["outtmpl"]).parent / "partial.part").write_bytes(b"partial")
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            raise RuntimeError("yt-dlp failed")

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    with pytest.raises(RuntimeError, match="yt-dlp failed"):
        downloader._download_video_sync("https://example.com/video", "best")

    assert list(downloader.download_dir.iterdir()) == []


def test_telegram_video_compatibility_accepts_h264_aac_mp4(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "video.mp4"
    source.write_bytes(b"video")

    class FakeCompleted:
        returncode = 0
        stderr = ""
        stdout = """
        {
          "streams": [
            {
              "codec_type": "video",
              "codec_name": "h264",
              "pix_fmt": "yuv420p",
              "sample_aspect_ratio": "1:1"
            },
            {"codec_type": "audio", "codec_name": "aac"}
          ]
        }
        """

    monkeypatch.setattr("app.downloader.subprocess.run", lambda *args, **kwargs: FakeCompleted())

    assert downloader._is_telegram_video_compatible(source) is True


def test_telegram_video_compatibility_rejects_square_file_for_widescreen_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "video.mp4"
    source.write_bytes(b"video")

    class FakeCompleted:
        returncode = 0
        stderr = ""
        stdout = json.dumps({
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "pix_fmt": "yuv420p",
                    "sample_aspect_ratio": "1:1",
                    "width": 640,
                    "height": 640,
                },
                {"codec_type": "audio", "codec_name": "aac"},
            ]
        })

    monkeypatch.setattr("app.downloader.subprocess.run", lambda *args, **kwargs: FakeCompleted())

    assert downloader._is_telegram_video_compatible(source, 16 / 9) is False


def test_telegram_video_filter_uses_source_aspect_ratio(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    video_filter = downloader._telegram_video_filter(16 / 9)

    assert "ih*1.77777778" in video_filter
    assert "setsar=1" in video_filter


def test_telegram_video_dimensions_ignore_attached_cover(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "video.mp4"
    source.write_bytes(b"video")
    monkeypatch.setattr(
        downloader,
        "_video_streams",
        lambda path: [
            {
                "codec_type": "video",
                "width": 1920,
                "height": 1080,
                "disposition": {"attached_pic": 0},
            },
            {
                "codec_type": "video",
                "width": 320,
                "height": 320,
                "disposition": {"attached_pic": 1},
            },
        ],
    )

    assert downloader._telegram_video_dimensions(source) == (1920, 1080)


@pytest.mark.parametrize(
    ("video_metadata", "reason"),
    [
        ({"sample_aspect_ratio": "16:9"}, "anamorphic pixels"),
        ({"sample_aspect_ratio": "1:1", "tags": {"rotate": "90"}}, "rotation tag"),
        (
            {"sample_aspect_ratio": "1:1", "side_data_list": [{"rotation": -90}]},
            "display matrix rotation",
        ),
        ({"sample_aspect_ratio": "1:1", "tags": {"rotate": "N/A"}}, "invalid rotation"),
    ],
)
def test_telegram_video_compatibility_rejects_geometry_telegram_may_ignore(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    video_metadata: dict,
    reason: str,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "video.mp4"
    source.write_bytes(b"video")
    video = {
        "codec_type": "video",
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        **video_metadata,
    }

    class FakeCompleted:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"streams": [video, {"codec_type": "audio", "codec_name": "aac"}]})

    monkeypatch.setattr("app.downloader.subprocess.run", lambda *args, **kwargs: FakeCompleted())

    assert downloader._is_telegram_video_compatible(source) is False, reason


def test_ensure_telegram_video_compatible_reencodes_unsupported_video(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "video.mp4"
    source.write_bytes(b"video")
    captured_cmds = []

    class ProbeCompleted:
        returncode = 0
        stderr = ""
        stdout = """
        {
          "streams": [
            {"codec_type": "video", "codec_name": "vp9", "pix_fmt": "yuv420p"},
            {"codec_type": "audio", "codec_name": "opus"}
          ]
        }
        """

    class FfmpegCompleted:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        if cmd[0] == "ffprobe":
            return ProbeCompleted()
        Path(cmd[-1]).write_bytes(b"converted")
        return FfmpegCompleted()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    output = downloader._ensure_telegram_video_compatible(source)

    assert output.name == "video_telegram.mp4"
    assert output.read_bytes() == b"converted"
    assert not source.exists()
    ffmpeg_cmd = captured_cmds[-1]
    assert "-c:v" in ffmpeg_cmd
    assert ffmpeg_cmd[ffmpeg_cmd.index("-c:v") + 1] == "libx264"
    assert "-vf" in ffmpeg_cmd
    video_filter = ffmpeg_cmd[ffmpeg_cmd.index("-vf") + 1]
    assert "setsar=1" in video_filter
    assert "format=yuv420p" in video_filter
    assert "-movflags" in ffmpeg_cmd
    assert ffmpeg_cmd[ffmpeg_cmd.index("-movflags") + 1] == "+faststart"


def test_video_download_checks_telegram_compatibility_regardless_of_file_size(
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
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Large").replace("%(ext)s", "mp4"))
            output.write_bytes(b"x" * 2 * 1024 * 1024)
            return {"title": "Large", "ext": "mp4"}

        def prepare_filename(self, info):
            return str(Path(captured_opts["outtmpl"].replace("%(title).120s", info["title"]).replace("%(ext)s", "mp4")))

    prepared_paths = []

    def prepare(self, path, *args, **kwargs):
        prepared_paths.append(path)
        return path

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    monkeypatch.setattr(Downloader, "_ensure_telegram_video_compatible", prepare)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    result = downloader._download_video_sync("https://example.com/video", "best")

    assert result.path.exists()
    assert result.path.stat().st_size == 2 * 1024 * 1024
    assert prepared_paths == [result.path]


def test_audio_download_supports_compressed_mp3_quality(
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
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Audio").replace("%(ext)s", "mp3"))
            output.write_bytes(b"x" * 1024 * 1024)
            return {"title": "Audio", "ext": "mp3"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    result = downloader._download_audio_sync("https://example.com/audio", "96")

    assert captured_opts["postprocessors"][0]["preferredcodec"] == "mp3"
    assert captured_opts["postprocessors"][0]["preferredquality"] == "96"
    assert captured_opts["format"] == "bestaudio[abr<=96]/bestaudio/best"
    assert captured_opts["concurrent_fragment_downloads"] == 4
    assert captured_opts["playlist_items"] == "1"
    assert captured_opts["playlistend"] == 1
    assert result.kind == "audio"
    assert result.path.exists()


def test_audio_download_keeps_original_best_audio_format(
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
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Audio").replace("%(ext)s", "m4a"))
            output.write_bytes(b"x" * 1024 * 1024)
            return {"title": "Audio", "ext": "m4a"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2, concurrent_fragments=7)

    result = downloader._download_audio_sync("https://example.com/audio", "original")

    assert captured_opts["format"] == "bestaudio/best"
    assert captured_opts["concurrent_fragment_downloads"] == 7
    assert "postprocessors" not in captured_opts
    assert result.path.exists()


def test_audio_download_trims_selected_quality(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_opts = {}
    captured_trim = {}

    class FakeYdl:
        def __init__(self, opts):
            captured_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Audio").replace("%(ext)s", "mp3"))
            output.write_bytes(b"full audio")
            return {"title": "Audio", "ext": "mp3"}

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    def fake_trim(input_path: Path, trim: TrimRequest, should_cancel=None, bitrate_kbps="192"):
        captured_trim["start"] = trim.start
        captured_trim["end"] = trim.end
        captured_trim["bitrate"] = bitrate_kbps
        output = input_path.with_name(f"{input_path.stem}_trimmed.mp3")
        output.write_bytes(b"trimmed audio")
        return type("Result", (), {"path": output})()

    monkeypatch.setattr(downloader, "_trim_audio_file_sync", fake_trim)

    result = downloader._download_audio_sync(
        "https://example.com/audio",
        "128",
        trim=TrimRequest(start=15, end=45),
    )

    assert captured_opts["postprocessors"][0]["preferredquality"] == "128"
    assert captured_trim == {"start": 15, "end": 45, "bitrate": "128"}
    assert result.path.name == "Audio_trimmed.mp3"
    assert result.path.read_bytes() == b"trimmed audio"
    assert not result.path.with_name("Audio.mp3").exists()


def test_base_opts_enables_aria2c_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.downloader.shutil.which", lambda name: "/usr/bin/aria2c" if name == "aria2c" else None)

    opts = _base_opts(use_aria2c=True)

    assert opts["external_downloader"] == "aria2c"


def test_base_opts_skips_aria2c_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.downloader.shutil.which", lambda name: "/usr/bin/aria2c")

    opts = _base_opts(use_aria2c=False)

    assert "external_downloader" not in opts


def test_import_media_file_copies_uploaded_audio(tmp_path: Path) -> None:
    source = tmp_path / "upload.mp3"
    source.write_bytes(b"x" * 20 * 1024)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    info = downloader._import_media_file_sync(source, "voice.mp3", "audio")

    assert info.kind == "audio"
    assert info.title == "voice.mp3"
    assert info.path.exists()
    assert info.path.parent.parent == downloader.download_dir


def test_compress_audio_file_builds_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.wav"
    source.write_bytes(b"audio")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"mp3")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._compress_audio_file_sync(source, "96")

    cmd = captured_cmds[0]
    assert result.kind == "audio"
    assert result.path.name == "source_mp3_96.mp3"
    assert cmd[cmd.index("-codec:a") + 1] == "libmp3lame"
    assert cmd[cmd.index("-b:a") + 1] == "96k"


@pytest.mark.parametrize(
    ("target", "extension", "codec"),
    [
        ("mp3", ".mp3", "libmp3lame"),
        ("wav", ".wav", "pcm_s16le"),
        ("m4a", ".m4a", "aac"),
        ("flac", ".flac", "flac"),
        ("ogg", ".ogg", "libvorbis"),
        ("opus", ".opus", "libopus"),
    ],
)
def test_convert_audio_file_builds_safe_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    target: str,
    extension: str,
    codec: str,
) -> None:
    source = tmp_path / "source.aac"
    source.write_bytes(b"audio")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmd = []

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"converted")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._convert_audio_file_sync(source, target)

    assert result.kind == "audio"
    assert result.path.name == f"source_converted_{target}{extension}"
    assert captured_cmd[captured_cmd.index("-c:a") + 1] == codec
    assert captured_cmd[captured_cmd.index("-map") + 1] == "0:a:0"
    assert "-vn" in captured_cmd


def test_convert_audio_file_rejects_unknown_format(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    with pytest.raises(ValueError, match="Unsupported audio conversion format"):
        downloader._convert_audio_file_sync(tmp_path / "source.mp3", "exe")


def test_compress_video_file_builds_compatible_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.mov"
    source.write_bytes(b"video")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"compressed")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._compress_video_file_sync(source, "480")

    cmd = captured_cmds[0]
    assert result.kind == "video"
    assert result.path.name == "source_compressed_480p.mp4"
    assert cmd[cmd.index("-vf") + 1] == "scale=-2:min(480\\,ih),setsar=1"
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == "28"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert cmd[cmd.index("-b:a") + 1] == "96k"
    assert cmd[cmd.index("-movflags") + 1] == "+faststart"


@pytest.mark.parametrize(
    ("target", "extension", "codec"),
    [
        ("mp4", ".mp4", "libx264"),
        ("webm", ".webm", "libvpx"),
        ("mov", ".mov", "libx264"),
        ("mkv", ".mkv", "libx264"),
    ],
)
def test_convert_video_file_builds_aspect_safe_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    target: str,
    extension: str,
    codec: str,
) -> None:
    source = tmp_path / "source.avi"
    source.write_bytes(b"video")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmd = []

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"converted")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._convert_video_file_sync(source, target)

    assert result.kind == "video"
    assert result.path.name == f"source_converted_{target}{extension}"
    assert captured_cmd[captured_cmd.index("-c:v") + 1] == codec
    assert captured_cmd[captured_cmd.index("-vf") + 1] == (
        "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1"
    )
    assert captured_cmd[captured_cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert "0:a:0?" in captured_cmd
    if target == "webm":
        assert captured_cmd[captured_cmd.index("-deadline") + 1] == "realtime"
        assert captured_cmd[captured_cmd.index("-cpu-used") + 1] == "12"
        assert captured_cmd[captured_cmd.index("-b:v") + 1] == "2M"


def test_convert_video_file_rejects_unknown_format(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    with pytest.raises(ValueError, match="Unsupported video conversion format"):
        downloader._convert_video_file_sync(tmp_path / "source.mp4", "exe")


def test_embed_audio_cover_builds_mp3_with_attached_picture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.wav"
    cover = tmp_path / "cover.jpg"
    source.write_bytes(b"audio")
    cover.write_bytes(b"image")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmd = []

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"mp3 with cover")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._embed_media_cover_sync(source, cover, "audio")

    assert result.kind == "audio"
    assert result.thumbnail == cover
    assert result.path.name == "source_with_cover.mp3"
    assert captured_cmd[captured_cmd.index("-c:a") + 1] == "libmp3lame"
    assert captured_cmd[captured_cmd.index("-c:v") + 1] == "mjpeg"
    assert captured_cmd[captured_cmd.index("-disposition:v") + 1] == "attached_pic"
    assert "-map_metadata" in captured_cmd


def test_embed_video_cover_remuxes_main_video_and_attaches_picture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.mp4"
    cover = tmp_path / "cover.jpg"
    source.write_bytes(b"video")
    cover.write_bytes(b"image")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"mp4 with cover")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._embed_media_cover_sync(source, cover, "video")

    assert result.kind == "video"
    assert result.thumbnail == cover
    assert result.path.name == "source_with_cover.mp4"
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[cmd.index("-c:v:0") + 1] == "copy"
    assert cmd[cmd.index("-c:v:1") + 1] == "mjpeg"
    assert cmd[cmd.index("-disposition:v:1") + 1] == "attached_pic"
    assert "0:a:0?" in cmd


def test_embed_video_cover_falls_back_to_compatible_transcode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.mkv"
    cover = tmp_path / "cover.jpg"
    source.write_bytes(b"video")
    cover.write_bytes(b"image")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)

        class Result:
            stderr = "incompatible codec"

        if len(captured_cmds) == 1:
            Result.returncode = 1
        else:
            Result.returncode = 0
            Path(cmd[-1]).write_bytes(b"transcoded mp4 with cover")
        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._embed_media_cover_sync(source, cover, "video")

    assert result.path.exists()
    assert len(captured_cmds) == 2
    fallback = captured_cmds[1]
    assert fallback[fallback.index("-c:v:0") + 1] == "libx264"
    assert fallback[fallback.index("-c:a") + 1] == "aac"


def test_compress_video_file_rejects_unknown_quality(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)

    with pytest.raises(ValueError, match="Unsupported video compression quality"):
        downloader._compress_video_file_sync(source, "1080")


def test_trim_audio_file_builds_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.m4a"
    source.write_bytes(b"audio")
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"trimmed")

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    result = downloader._trim_audio_file_sync(source, TrimRequest(start=10, end=15))

    cmd = captured_cmds[0]
    assert result.kind == "audio"
    assert result.path.name == "source_trimmed.mp3"
    assert cmd[cmd.index("-ss") + 1] == "10"
    assert cmd[cmd.index("-t") + 1] == "5"
    assert cmd[cmd.index("-b:a") + 1] == "192k"


def test_list_playlist_entries_uses_flat_metadata_and_safety_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured = {}

    class FakeYdl:
        def __init__(self, opts):
            captured["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            captured["url"] = url
            return {
                "title": "Playlist",
                "playlist_count": 48,
                "entries": [
                    {"id": "one", "title": "One", "playlist_index": 1},
                    {"id": "two", "title": "Two", "playlist_index": 2},
                    {"id": "three", "title": "Three", "playlist_index": 3},
                ],
            }

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    info = downloader._list_playlist_entries_sync(
        "https://youtube.com/watch?v=one&list=PL123",
        2,
    )

    assert captured["url"] == "https://www.youtube.com/playlist?list=PL123"
    assert captured["opts"]["extract_flat"] is True
    assert captured["opts"]["playlistend"] == 3
    assert info.total_count == 48
    assert info.truncated is True
    assert [entry.url for entry in info.entries] == [
        "https://www.youtube.com/watch?v=one",
        "https://www.youtube.com/watch?v=two",
    ]


def test_list_playlist_entries_uses_available_count_when_total_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class FakeYdl:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url: str, download: bool):
            return {
                "title": "Mix",
                "entries": [
                    {"url": "https://youtube.com/watch?v=one", "title": "One"},
                    {"url": "https://youtube.com/watch?v=two", "title": "Two"},
                ],
            }

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    info = downloader._list_playlist_entries_sync(
        "https://youtube.com/watch?v=one&list=RDone&start_radio=1",
        5,
    )

    assert info.total_count == 2
    assert info.truncated is False
    assert len(info.entries) == 2


def test_trim_video_file_builds_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "job" / "source.mp4"
    source.parent.mkdir()
    source.write_bytes(b"video")
    captured_cmd = []

    class FakeCompleted:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"trimmed")
        return FakeCompleted()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    output = downloader._trim_video_file(source, TrimRequest(start=10, end=15))

    assert output.name == "source_trimmed.mp4"
    assert "-ss" in captured_cmd
    assert "10" in captured_cmd
    assert "-t" in captured_cmd
    assert "5" in captured_cmd
    assert "-vf" in captured_cmd
    assert "setsar=1" in captured_cmd[captured_cmd.index("-vf") + 1]
    assert not source.exists()


def test_trim_video_file_rejects_invalid_range(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10)
    source = downloader.download_dir / "job" / "source.mp4"
    source.parent.mkdir()
    source.write_bytes(b"video")

    with pytest.raises(ValueError, match="Конечное время"):
        downloader._trim_video_file(source, TrimRequest(start=20, end=10))


def test_convert_video_to_gif_builds_ffmpeg_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10, gif_width=360, gif_fps=10)
    source = downloader.download_dir / "job" / "source.mp4"
    source.parent.mkdir()
    source.write_bytes(b"video")
    captured_cmd = []

    class FakeCompleted:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"gif")
        return FakeCompleted()

    monkeypatch.setattr("app.downloader.subprocess.run", fake_run)

    output = downloader._convert_video_to_gif(source, TrimRequest(start=10, end=15))

    assert output.name == "source.gif"
    assert "-ss" in captured_cmd
    assert "10" in captured_cmd
    assert "-t" in captured_cmd
    assert "5" in captured_cmd
    assert "-vf" in captured_cmd
    filter_arg = captured_cmd[captured_cmd.index("-vf") + 1]
    assert "fps=10,scale=360:-1:flags=lanczos" in filter_arg
    assert "palettegen" in filter_arg
    assert "paletteuse" in filter_arg
    assert not source.exists()


def test_download_gif_rejects_long_fragment(tmp_path: Path) -> None:
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=10, gif_max_seconds=5)

    with pytest.raises(ValueError, match="GIF-фрагмент"):
        downloader._download_gif_sync("https://example.com/video", "480", TrimRequest(start=0, end=6))


def test_download_gif_uses_video_download_and_returns_gif(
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
            output = Path(captured_opts["outtmpl"].replace("%(title).120s", "Video").replace("%(ext)s", "mp4"))
            output.write_bytes(b"x" * 1024 * 1024)
            return {"title": "Video", "ext": "mp4"}

        def prepare_filename(self, info):
            return str(Path(captured_opts["outtmpl"].replace("%(title).120s", info["title"]).replace("%(ext)s", "mp4")))

    def fake_convert(self, input_path: Path, trim: TrimRequest, should_cancel=None):
        output = input_path.with_suffix(".gif")
        output.write_bytes(b"x" * 1024 * 1024)
        return output

    monkeypatch.setattr("app.downloader.yt_dlp.YoutubeDL", FakeYdl)
    monkeypatch.setattr(Downloader, "_convert_video_to_gif", fake_convert)
    downloader = Downloader(str(tmp_path / "downloads"), max_file_mb=2)

    result = downloader._download_gif_sync("https://example.com/video", "480", TrimRequest(start=1, end=3))

    assert "[height<=480]" in captured_opts["format"]
    assert captured_opts["noplaylist"] is True
    assert result.kind == "gif"
    assert result.path.suffix == ".gif"
