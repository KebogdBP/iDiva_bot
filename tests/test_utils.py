from app.downloader import clean_single_video_url, extract_first_url, format_time, safe_name


def test_extract_first_url() -> None:
    assert extract_first_url("go https://youtu.be/abc now") == "https://youtu.be/abc"


def test_clean_single_video_url_removes_playlist_parameters() -> None:
    assert clean_single_video_url("https://youtube.com/watch?v=abc&list=xyz&index=2") == "https://youtube.com/watch?v=abc"


def test_format_time() -> None:
    assert format_time(65) == "01:05"
    assert format_time(3661) == "01:01:01"


def test_safe_name() -> None:
    assert safe_name('bad/name:"x"') == "bad_name__x_"
