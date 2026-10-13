import asyncio
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from pypdf import PdfReader, PdfWriter

from .audio_parser import make_requests_proxies
from .downloader import DownloadResult, safe_name
from .images import SUPPORTED_IMAGE_EXTENSIONS, inspect_image
from .security import validate_public_url


SUPPORTED_DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".txt"} | SUPPORTED_IMAGE_EXTENSIONS


@dataclass(frozen=True)
class DocumentInfo:
    path: Path
    title: str
    extension: str
    kind: str
    size_bytes: int
    page_count: int | None = None
    image_width: int | None = None
    image_height: int | None = None
    image_format: str | None = None


class DocumentService:
    def __init__(
        self,
        work_dir: str | Path,
        max_file_mb: int,
        proxy_url: str | None = None,
        allow_private_urls: bool = False,
    ) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.max_file_mb = max_file_mb
        self.proxy_url = proxy_url
        self.allow_private_urls = allow_private_urls
        self.work_dir.mkdir(parents=True, exist_ok=True)

    async def import_local_file(self, source: Path, filename: str | None = None) -> DocumentInfo:
        return await asyncio.to_thread(self._import_local_file_sync, source, filename)

    async def download_url(self, url: str) -> DocumentInfo:
        return await asyncio.to_thread(self._download_url_sync, url)

    async def extract_pdf_pages(self, source: Path, pages: str) -> DownloadResult:
        return await asyncio.to_thread(self._extract_pdf_pages_sync, source, pages)

    def analyze(self, path: Path, title: str | None = None) -> DocumentInfo:
        extension = path.suffix.lower()
        if extension not in SUPPORTED_DOCUMENT_EXTENSIONS:
            raise ValueError("Этот тип документа пока не поддерживается.")
        if self._file_size_mb(path) > self.max_file_mb:
            raise RuntimeError(f"Файл слишком большой. Лимит: {self.max_file_mb} MB.")
        kind = self.document_kind(extension)
        page_count = self.pdf_page_count(path) if kind == "pdf" else None
        image_metadata = inspect_image(path) if kind == "image" else None
        return DocumentInfo(
            path=path,
            title=title or path.name,
            extension=extension,
            kind=kind,
            size_bytes=path.stat().st_size,
            page_count=page_count,
            image_width=image_metadata.width if image_metadata else None,
            image_height=image_metadata.height if image_metadata else None,
            image_format=image_metadata.format if image_metadata else None,
        )

    def cleanup(self, path: Path) -> None:
        resolved = path.resolve()
        if not resolved.is_relative_to(self.work_dir):
            return
        child = resolved
        while child.parent != self.work_dir and child.parent != child:
            child = child.parent
        if child != self.work_dir:
            shutil.rmtree(child, ignore_errors=True)

    def _import_local_file_sync(self, source: Path, filename: str | None = None) -> DocumentInfo:
        extension = Path(filename or source.name).suffix.lower()
        if extension not in SUPPORTED_DOCUMENT_EXTENSIONS:
            raise ValueError("Этот тип документа пока не поддерживается.")
        job_dir = self._new_job_dir()
        destination = job_dir / safe_name(filename or source.name, f"document{extension}")
        if destination.suffix.lower() != extension:
            destination = destination.with_suffix(extension)
        shutil.copy2(source, destination)
        return self.analyze(destination, destination.name)

    def _download_url_sync(self, url: str) -> DocumentInfo:
        validate_public_url(url, allow_private=self.allow_private_urls)
        response = requests.get(
            url,
            stream=True,
            timeout=30,
            proxies=make_requests_proxies(self.proxy_url),
            headers={"User-Agent": "Mozilla/5.0"},
        )
        response.raise_for_status()
        extension = self._extension_from_response(url, response.headers.get("content-type", ""))
        if extension not in SUPPORTED_DOCUMENT_EXTENSIONS:
            raise ValueError("По этой ссылке не вижу поддерживаемый документ.")
        content_length = response.headers.get("content-length")
        if content_length and int(content_length) > self.max_file_mb * 1024 * 1024:
            raise RuntimeError(f"Файл слишком большой. Лимит: {self.max_file_mb} MB.")

        job_dir = self._new_job_dir()
        filename = self._filename_from_url(url, extension)
        destination = job_dir / filename
        total = 0
        try:
            with destination.open("wb") as file:
                for chunk in response.iter_content(1024 * 256):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self.max_file_mb * 1024 * 1024:
                        raise RuntimeError(f"Файл слишком большой. Лимит: {self.max_file_mb} MB.")
                    file.write(chunk)
            return self.analyze(destination, destination.name)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

    def _extract_pdf_pages_sync(self, source: Path, pages: str) -> DownloadResult:
        reader = PdfReader(str(source))
        selected_pages = parse_page_ranges(pages, len(reader.pages))
        writer = PdfWriter()
        for page_number in selected_pages:
            writer.add_page(reader.pages[page_number - 1])
        output = source.parent / f"{source.stem}-pages-{page_range_slug(selected_pages)}.pdf"
        with output.open("wb") as file:
            writer.write(file)
        return DownloadResult(output, output.name, "document")

    def _extension_from_response(self, url: str, content_type: str) -> str:
        extension = Path(urlsplit(url).path).suffix.lower()
        if extension in SUPPORTED_DOCUMENT_EXTENSIONS:
            return extension
        mime_type = content_type.split(";", 1)[0].strip().lower()
        return {
            "application/pdf": ".pdf",
            "application/x-pdf": ".pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
            "text/plain": ".txt",
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/bmp": ".bmp",
            "image/gif": ".gif",
            "image/tiff": ".tiff",
        }.get(mime_type, "")

    def _filename_from_url(self, url: str, extension: str) -> str:
        name = unquote(Path(urlsplit(url).path).name)
        if not name or Path(name).suffix.lower() != extension:
            name = f"document{extension}"
        return safe_name(name, f"document{extension}")

    def _new_job_dir(self) -> Path:
        path = self.work_dir / f"document-{uuid.uuid4().hex}"
        path.mkdir(parents=True, exist_ok=False)
        return path

    def _file_size_mb(self, path: Path) -> float:
        return path.stat().st_size / 1024 / 1024

    @staticmethod
    def document_kind(extension: str) -> str:
        if extension == ".pdf":
            return "pdf"
        if extension == ".docx":
            return "docx"
        if extension == ".txt":
            return "text"
        if extension in SUPPORTED_IMAGE_EXTENSIONS:
            return "image"
        return "document"

    @staticmethod
    def pdf_page_count(path: Path) -> int:
        return len(PdfReader(str(path)).pages)


def is_document_url(url: str) -> bool:
    return Path(urlsplit(url).path).suffix.lower() in SUPPORTED_DOCUMENT_EXTENSIONS


def parse_page_ranges(value: str, page_count: int) -> list[int]:
    if page_count < 1:
        raise ValueError("В PDF нет страниц.")
    result: list[int] = []
    seen: set[int] = set()
    for raw_part in value.replace(" ", "").split(","):
        if not raw_part:
            continue
        if "-" in raw_part:
            start_raw, end_raw = raw_part.split("-", 1)
            if not start_raw.isdigit() or not end_raw.isdigit():
                raise ValueError("Используй формат страниц: 1-3,5,8")
            start, end = int(start_raw), int(end_raw)
            if start > end:
                raise ValueError("Начало диапазона страниц должно быть меньше конца.")
            numbers = range(start, end + 1)
        else:
            if not raw_part.isdigit():
                raise ValueError("Используй формат страниц: 1-3,5,8")
            numbers = [int(raw_part)]
        for number in numbers:
            if number < 1 or number > page_count:
                raise ValueError(f"Страница {number} вне диапазона 1-{page_count}.")
            if number not in seen:
                result.append(number)
                seen.add(number)
    if not result:
        raise ValueError("Укажи хотя бы одну страницу.")
    return result


def page_range_slug(pages: list[int]) -> str:
    return "-".join(str(page) for page in pages[:8]) + ("-more" if len(pages) > 8 else "")
