from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app.documents import DocumentService, is_document_url, parse_page_ranges


def make_pdf(path: Path, pages: int = 3) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as file:
        writer.write(file)


def test_parse_page_ranges_supports_ranges_and_deduplicates() -> None:
    assert parse_page_ranges("1-3, 3, 5", 5) == [1, 2, 3, 5]


def test_parse_page_ranges_rejects_invalid_page() -> None:
    with pytest.raises(ValueError, match="вне диапазона"):
        parse_page_ranges("1,9", 3)


def test_document_service_analyzes_pdf_and_extracts_pages(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    make_pdf(source, pages=4)
    service = DocumentService(tmp_path / "documents", max_file_mb=10)

    info = service._import_local_file_sync(source, "source.pdf")
    result = service._extract_pdf_pages_sync(info.path, "2-3")

    assert info.kind == "pdf"
    assert info.page_count == 4
    assert result.path.exists()
    assert PdfReader(str(result.path)).pages
    assert len(PdfReader(str(result.path)).pages) == 2


def test_document_service_rejects_unsupported_file(tmp_path: Path) -> None:
    source = tmp_path / "script.exe"
    source.write_bytes(b"no")
    service = DocumentService(tmp_path / "documents", max_file_mb=10)

    with pytest.raises(ValueError, match="не поддерживается"):
        service._import_local_file_sync(source, "script.exe")


def test_is_document_url() -> None:
    assert is_document_url("https://example.com/file.pdf")
    assert is_document_url("https://example.com/image.png?token=1")
    assert not is_document_url("https://youtube.com/watch?v=1")


def test_document_service_analyzes_image_dimensions(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    Image.new("RGBA", (320, 180), (20, 40, 60, 128)).save(source)
    service = DocumentService(tmp_path / "documents", max_file_mb=10)

    info = service._import_local_file_sync(source, "source.png")

    assert info.kind == "image"
    assert info.image_width == 320
    assert info.image_height == 180
    assert info.image_format == "PNG"


def test_document_service_rejects_fake_image(tmp_path: Path) -> None:
    source = tmp_path / "fake.png"
    source.write_bytes(b"not an image")
    service = DocumentService(tmp_path / "documents", max_file_mb=10)

    with pytest.raises(ValueError, match="исправное изображение"):
        service._import_local_file_sync(source, "fake.png")
