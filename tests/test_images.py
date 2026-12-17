from pathlib import Path

import pytest
from PIL import Image

from app.images import ImageService, inspect_image


def make_image(path: Path, size: tuple[int, int] = (800, 600), mode: str = "RGB") -> None:
    color = (20, 80, 160, 100) if mode == "RGBA" else (20, 80, 160)
    Image.new(mode, size, color).save(path)


@pytest.mark.parametrize(
    ("target", "suffix", "expected_format"),
    [
        ("png", ".png", "PNG"),
        ("jpeg", ".jpg", "JPEG"),
        ("webp", ".webp", "WEBP"),
    ],
)
def test_convert_image_to_supported_formats(
    tmp_path: Path,
    target: str,
    suffix: str,
    expected_format: str,
) -> None:
    source = tmp_path / "source.png"
    make_image(source, mode="RGBA")
    service = ImageService(max_file_mb=10)

    result = service._convert_sync(source, target)

    assert result.kind == "document"
    assert result.path.suffix == suffix
    with Image.open(result.path) as converted:
        assert converted.format == expected_format
        assert converted.size == (800, 600)


def test_jpeg_conversion_flattens_transparency_onto_white(tmp_path: Path) -> None:
    source = tmp_path / "transparent.png"
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(source)
    service = ImageService(max_file_mb=10)

    result = service._convert_sync(source, "jpeg")

    with Image.open(result.path) as converted:
        red, green, blue = converted.getpixel((0, 0))
        assert red > 245 and green > 245 and blue > 245


def test_strong_compression_limits_longest_side(tmp_path: Path) -> None:
    source = tmp_path / "large.jpg"
    make_image(source, size=(2400, 1600))
    service = ImageService(max_file_mb=10)

    result = service._compress_sync(source, "strong")

    with Image.open(result.path) as compressed:
        assert compressed.size == (1280, 853)
        assert compressed.format == "JPEG"


def test_png_compression_preserves_transparency(tmp_path: Path) -> None:
    source = tmp_path / "transparent.png"
    make_image(source, mode="RGBA")
    service = ImageService(max_file_mb=10)

    result = service._compress_sync(source, "balanced")

    with Image.open(result.path) as compressed:
        assert compressed.mode == "RGBA"


def test_image_service_rejects_unknown_options(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    make_image(source)
    service = ImageService(max_file_mb=10)

    with pytest.raises(ValueError, match="формат"):
        service._convert_sync(source, "avif")
    with pytest.raises(ValueError, match="сжатия"):
        service._compress_sync(source, "tiny")


def test_inspect_image_rejects_excessive_resolution(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    make_image(source, size=(200, 200))

    with pytest.raises(ValueError, match="разрешению"):
        inspect_image(source, max_pixels=10_000)


def test_image_service_removes_output_that_exceeds_limit(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    make_image(source)
    service = ImageService(max_file_mb=0)

    with pytest.raises(RuntimeError, match="слишком большой"):
        service._convert_sync(source, "jpeg")

    assert not (tmp_path / "source-converted.jpg").exists()


def test_prepare_media_cover_creates_telegram_safe_square_jpeg(tmp_path: Path) -> None:
    source = tmp_path / "wide.png"
    make_image(source, size=(1200, 600), mode="RGBA")
    output_dir = tmp_path / "media"
    service = ImageService(max_file_mb=10)

    cover = service._prepare_media_cover_sync(source, output_dir)

    assert cover.parent == output_dir
    assert cover.stat().st_size <= 200 * 1024
    with Image.open(cover) as prepared:
        assert prepared.format == "JPEG"
        assert prepared.mode == "RGB"
        assert prepared.size == (320, 320)
