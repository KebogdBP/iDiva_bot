from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import Settings
from .file_share import FileShareStore, build_download_url, file_size_mb, format_file_size


NEXT_ACTION_CALLBACK = "next:send_link"
RETURN_TO_SOURCE_CALLBACK = "source:return"
TELEGRAM_AUDIO_EXTENSIONS = {".m4a", ".mp3"}
TELEGRAM_VIDEO_EXTENSIONS = {".mp4"}


def direct_download_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬇️ Скачать файл", url=url)],
    ])


def source_done_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ Вернуться к этой ссылке", callback_data=RETURN_TO_SOURCE_CALLBACK)],
    ])


class DeliveryService:
    def __init__(self, settings: Settings, shared_files: FileShareStore) -> None:
        self.settings = settings
        self.shared_files = shared_files

    async def share_direct_download(self, message: Message, result, reason: str) -> bool:
        if not self.settings.public_base_url:
            await message.answer(
                f"{reason}\n\nПрямая ссылка не настроена на сервере. Нужно задать PUBLIC_BASE_URL."
            )
            return False

        token = await self.shared_files.register(result.path, result.title)
        url = build_download_url(self.settings.public_base_url, token, result.path.name)
        await message.answer(
            f"{reason}\n\nФайл: {result.title}\nРазмер: {format_file_size(result.path)}\n"
            f"Ссылка будет доступна {self.settings.file_share_ttl_hours} ч.",
            reply_markup=direct_download_keyboard(url),
        )
        return True

    async def send_or_share_result(self, message: Message, result) -> bool:
        size_mb = file_size_mb(result.path)
        if size_mb > self.settings.telegram_upload_limit_mb:
            return await self.share_direct_download(
                message,
                result,
                f"Файл больше лимита отправки в Telegram ({self.settings.telegram_upload_limit_mb} MB), "
                "поэтому даю прямую ссылку.",
            )

        try:
            suffix = result.path.suffix.lower()
            thumbnail = FSInputFile(result.thumbnail) if getattr(result, "thumbnail", None) else None
            if result.kind == "video" and suffix in TELEGRAM_VIDEO_EXTENSIONS:
                try:
                    video_options = {"supports_streaming": True}
                    width = getattr(result, "width", None)
                    height = getattr(result, "height", None)
                    if width and height:
                        video_options.update({"width": width, "height": height})
                    if thumbnail is not None:
                        video_options["thumbnail"] = thumbnail
                    await message.answer_video(
                        FSInputFile(result.path),
                        caption=result.title,
                        **video_options,
                    )
                except TelegramBadRequest:
                    await message.answer_document(FSInputFile(result.path), caption=result.title)
            elif result.kind == "gif":
                await message.answer_animation(FSInputFile(result.path), caption=result.title)
            elif result.kind == "audio" and suffix in TELEGRAM_AUDIO_EXTENSIONS:
                audio_options = {"thumbnail": thumbnail} if thumbnail is not None else {}
                await message.answer_audio(
                    FSInputFile(result.path),
                    caption=result.title,
                    **audio_options,
                )
            else:
                await message.answer_document(FSInputFile(result.path), caption=result.title)
            return True
        except (TelegramBadRequest, TelegramNetworkError) as exc:
            text = str(exc)
            if "Request Entity Too Large" not in text and "too large" not in text.lower():
                raise
            return await self.share_direct_download(
                message,
                result,
                "Telegram отказался принять файл из-за размера, поэтому даю прямую ссылку.",
            )


async def answer_done_if_delivered(
    message: Message,
    delivered: bool,
    *,
    reuse_source: bool = False,
) -> None:
    if delivered:
        await message.answer(
            "✨ Бросай новую ссылку",
            reply_markup=source_done_keyboard() if reuse_source else None,
        )
