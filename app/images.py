import asyncio
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .downloader import DownloadResult


SUPPORTED_IMAGE_EXTENSIONS = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
IMAGE_TARGETS = {
    "png": ("PNG", ".png"),
    "jpeg": ("JPEG", ".jpg"),
    "webp": ("WEBP", ".webp"),
}
IMAGE_COMPRESSION_PROFILES = {
    "light": {"quality": 85, "max_dimension": 2560},
    "balanced": {"quality": 70, "max_dimension": 1920},
    "strong": {"quality": 50, "max_dimension": 1280},
}


@dataclass(frozen=True)
class ImageMetadata:
    width: int
    height: int
    format: str


def inspect_image(path: Path, max_pixels: int = 40_000_000) -> ImageMetadata:
    try:
        with Image.open(path) as image:
            width, height = image.size
            if width < 1 or height < 1:
                raise ValueError("У изображения некорректный размер.")
            if width * height > max_pixels:
                raise ValueError("Изображение слишком большое по разрешению.")
            if getattr(image, "is_animated", False):
                raise ValueError("Анимированные изображения пока не поддерживаются.")
            image_format = (image.format or "").upper()
            image.verify()
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Файл не похож на исправное изображение.") from exc
    return ImageMetadata(width=width, height=height, format=image_format)


class ImageService:
    def __init__(self, max_file_mb: int, max_pixels: int = 40_000_000) -> None:
        self.max_file_mb = max_file_mb
        self.max_pixels = max_pixels

    async def convert(self, source: Path, target: str) -> DownloadResult:
        return await asyncio.to_thread(self._convert_sync, source, target)

    async def compress(self, source: Path, profile: str) -> DownloadResult:
        return await asyncio.to_thread(self._compress_sync, source, profile)

    async def prepare_media_cover(self, source: Path, output_dir: Path) -> Path:
        return await asyncio.to_thread(self._prepare_media_cover_sync, source, output_dir)

    def _prepare_media_cover_sync(self, source: Path, output_dir: Path) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / "media-cover.jpg"
        image = self._load(source)
        prepared = None
        try:
            prepared = ImageOps.pad(
                image.convert("RGB"),
                (320, 320),
                method=Image.Resampling.LANCZOS,
                color=(20, 20, 20),
                centering=(0.5, 0.5),
            )
            for quality in (88, 80, 70):
                prepared.save(output, format="JPEG", quality=quality, optimize=True)
                if output.stat().st_size <= 190 * 1024:
                    break
            if output.stat().st_size > 200 * 1024:
                raise ValueError("Не удалось подготовить обложку нужного размера.")
            return output
        except Exception:
            output.unlink(missing_ok=True)
            raise
        finally:
            if prepared is not None:
                prepared.close()
            image.close()

    def _convert_sync(self, source: Path, target: str) -> DownloadResult:
        if target not in IMAGE_TARGETS:
            raise ValueError("Неизвестный формат изображения.")
        image_format, extension = IMAGE_TARGETS[target]
        output = source.with_name(f"{source.stem}-converted{extension}")
        image = self._load(source)
        try:
            self._save(image, output, image_format, quality=92)
            self._assert_sendable(output)
            return DownloadResult(output, output.name, "document")
        finally:
            image.close()

    def _compress_sync(self, source: Path, profile: str) -> DownloadResult:
        settings = IMAGE_COMPRESSION_PROFILES.get(profile)
        if not settings:
            raise ValueError("Неизвестный уровень сжатия.")
        metadata = inspect_image(source, self.max_pixels)
        target = self._compression_target(metadata.format)
        image_format, extension = IMAGE_TARGETS[target]
        output = source.with_name(f"{source.stem}-compressed-{profile}{extension}")
        image = self._load(source)
        try:
            image.thumbnail(
                (settings["max_dimension"], settings["max_dimension"]),
                Image.Resampling.LANCZOS,
            )
            self._save(image, output, image_format, quality=settings["quality"])
            self._assert_sendable(output)
            return DownloadResult(output, output.name, "document")
        finally:
            image.close()

    def _load(self, source: Path) -> Image.Image:
        inspect_image(source, self.max_pixels)
        try:
            with Image.open(source) as opened:
                transposed = ImageOps.exif_transpose(opened)
                transposed.load()
                return transposed.copy()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError("Не удалось прочитать изображение.") from exc

    def _save(
        self,
        image: Image.Image,
        output: Path,
        image_format: str,
        *,
        quality: int,
    ) -> None:
        prepared = self._prepare_mode(image, image_format)
        try:
            if image_format == "PNG":
                prepared.save(output, format="PNG", optimize=True, compress_level=9)
            elif image_format == "JPEG":
                prepared.save(
                    output,
                    format="JPEG",
                    quality=quality,
                    optimize=True,
                    progressive=True,
                )
            else:
                prepared.save(output, format="WEBP", quality=quality, method=6)
        except Exception:
            output.unlink(missing_ok=True)
            raise
        finally:
            if prepared is not image:
                prepared.close()

    @staticmethod
    def _prepare_mode(image: Image.Image, image_format: str) -> Image.Image:
        has_alpha = image.mode in {"RGBA", "LA"} or (
            image.mode == "P" and "transparency" in image.info
        )
        if image_format == "JPEG":
            if has_alpha:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                rgba.close()
                return background
            return image if image.mode == "RGB" else image.convert("RGB")
        if has_alpha:
            return image if image.mode == "RGBA" else image.convert("RGBA")
        return image if image.mode == "RGB" else image.convert("RGB")

    @staticmethod
    def _compression_target(source_format: str) -> str:
        normalized = source_format.upper()
        if normalized in {"JPEG", "JPG"}:
            return "jpeg"
        if normalized == "PNG":
            return "png"
        return "webp"

    def _assert_sendable(self, path: Path) -> None:
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError("Не удалось создать изображение.")
        if path.stat().st_size > self.max_file_mb * 1024 * 1024:
            path.unlink(missing_ok=True)
            raise RuntimeError(f"Файл слишком большой. Лимит: {self.max_file_mb} MB.")
