import os
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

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
    seen: set[str] = set()

    def add_link(raw_url: str) -> None:
        full_url = raw_url if raw_url.startswith("http") else urljoin(url, raw_url)
        try:
            validate_public_url(full_url, allow_private=allow_private_urls)
        except UnsafeUrlError:
            return
        key = full_url.split("?", 1)[0]
        if key not in seen:
            seen.add(key)
            links.append(full_url)

    for tag in soup.find_all(["audio", "source"]):
        src = tag.get("src") or tag.get("data-src")
        if src:
            add_link(src)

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
    for index, link in enumerate(links, 1):
        filename = os.path.basename(urlparse(link).path)
        stem, ext = os.path.splitext(filename)
        if not ext:
            ext = ".mp3"
        title = stem if stem and not stem.isdigit() and len(stem) <= 25 else f"{page_title} - track {index}"
        result.append(DirectAudioFile(url=link, title=title, filename=f"{_safe_filename(title)}{ext}"))
    return result, page_title
