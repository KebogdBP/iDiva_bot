import os
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .security import UnsafeUrlError, validate_public_url


@dataclass(frozen=True)
class DirectAudioFile:
    url: str
    title: str
    filename: str


def _safe_filename(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip()[:80] or "audio"


_AUDIO_EXTENSIONS = (".mp3", ".m4a", ".ogg", ".wav")
_AUDIO_URL_ATTRIBUTES = (
    "href",
    "src",
    "data-src",
    "data-url",
    "data-audio",
    "data-file",
    "data-mp3",
    "data-audio-file",
    "data-sp-src",
    "data-source",
)
_GENERIC_TITLES = {
    "audio",
    "download",
    "listen",
    "mp3",
    "play",
    "скачать",
    "слушать",
}


def _is_audio_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    path = urlparse(value.strip()).path.lower()
    return path.endswith(_AUDIO_EXTENSIONS)


def _clean_title(value: object) -> str:
    if not isinstance(value, str):
        return ""
    title = " ".join(unescape(unquote(value)).split()).strip(" -–—_|•")
    title = re.sub(r"\.(?:mp3|m4a|ogg|wav)$", "", title, flags=re.IGNORECASE).strip()
    title = re.sub(
        r"\s+[-–—]\s+(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    if title.casefold() in _GENERIC_TITLES:
        return ""
    return title[:160]


def _title_from_tag(tag) -> str:
    track = _clean_title(tag.get("data-audio-name"))
    artist = _clean_title(tag.get("data-artist-name"))
    if track and artist and artist.casefold() not in track.casefold():
        return f"{artist} — {track}"
    if track:
        return track

    for attribute in (
        "data-sp-name",
        "data-track-title",
        "data-title",
        "data-name",
        "aria-label",
        "title",
        "download",
    ):
        title = _clean_title(tag.get(attribute))
        if title:
            return title

    if tag.name == "a":
        title = _clean_title(tag.get_text(" ", strip=True))
        if title:
            return title
    return ""


def _title_from_url(url: str) -> str:
    stem = os.path.splitext(os.path.basename(urlparse(url).path))[0]
    title = _clean_title(stem.replace("_", " "))
    if not title or title.isdigit():
        return ""
    if len(title) >= 20 and re.fullmatch(r"[A-Za-z0-9-]+", title):
        return ""
    return title


def make_requests_proxies(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def find_direct_audio_links(
    url: str,
    proxy_url: str | None = None,
    allow_private_urls: bool = False,
) -> tuple[list[DirectAudioFile], str]:
    validate_public_url(url, allow_private=allow_private_urls)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": url,
    }
    response = requests.get(url, headers=headers, timeout=15, proxies=make_requests_proxies(proxy_url))
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    page_title = None
    h1 = soup.find("h1")
    if h1:
        page_title = h1.get_text(strip=True)
    if not page_title and soup.find("title"):
        page_title = soup.find("title").get_text(strip=True)
        for sep in [" - ", " | ", " :: ", " — "]:
            if sep in page_title:
                page_title = page_title.split(sep, 1)[0].strip()
                break
    if not page_title:
        meta_title = soup.find("meta", property="og:title")
        page_title = meta_title.get("content", "").strip() if meta_title else "audio"

    page_title = _safe_filename(page_title)
    links: list[str] = []
    titles: list[str] = []
    seen: dict[str, int] = {}

    def add_link(raw_url: str, title: str = "") -> None:
        full_url = raw_url if raw_url.startswith("http") else urljoin(url, raw_url)
        try:
            validate_public_url(full_url, allow_private=allow_private_urls)
        except UnsafeUrlError:
            return
        key = full_url.split("?", 1)[0]
        cleaned_title = _clean_title(title)
        existing_index = seen.get(key)
        if existing_index is not None:
            if cleaned_title and not titles[existing_index]:
                titles[existing_index] = cleaned_title
            return
        seen[key] = len(links)
        links.append(full_url)
        titles.append(cleaned_title)

    for tag in soup.find_all(True):
        title = _title_from_tag(tag)
        for attribute in _AUDIO_URL_ATTRIBUTES:
            raw_url = tag.get(attribute)
            if _is_audio_url(raw_url):
                add_link(raw_url, title)

    patterns = [
        r"(https?://[^\s\"'<>]+\.(?:mp3|m4a|ogg|wav)(?:\?[^\s\"'<>]*)?)",
        r"data-(?:src|url|audio|file|mp3)=[\"']([^\"']+\.(?:mp3|m4a|ogg|wav)(?:\?[^\"']*)?)[\"']",
        r"(?:file|source):\s*[\"']([^\"']+\.(?:mp3|m4a|ogg|wav)(?:\?[^\"']*)?)[\"']",
        r"[\"'](/[^\"']+\.(?:mp3|m4a|ogg|wav)(?:\?[^\"']*)?)[\"']",
    ]
    for pattern in patterns:
        for match in re.findall(pattern, response.text, re.IGNORECASE):
            add_link(match)

    result: list[DirectAudioFile] = []
    for index, (link, title_hint) in enumerate(zip(links, titles), 1):
        filename = os.path.basename(urlparse(link).path)
        _, ext = os.path.splitext(filename)
        if not ext:
            ext = ".mp3"
        title = title_hint or _title_from_url(link) or f"{page_title} — Дорожка {index}"
        result.append(DirectAudioFile(url=link, title=title, filename=f"{_safe_filename(title)}{ext}"))
    return result, page_title
