import asyncio
import logging
import re
import time
import uuid
from contextlib import suppress
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import get_settings
from .audit import AuditLogger
from .delivery import (
    NEXT_ACTION_CALLBACK,
    RETURN_TO_SOURCE_CALLBACK,
    DeliveryService,
    answer_done_if_delivered,
)
from .documents import DocumentInfo, DocumentService, is_document_url
from .downloader import (
    AUDIO_CONVERSION_PROFILES,
    DownloadCancelled,
    DownloadResult,
    Downloader,
    PlaylistInfo,
    SubtitleTrack,
    TrimRequest,
    UploadedMediaInfo,
    UnsupportedVkAudioTrack,
    VK_AUDIO_TRACK_HELP,
    cleanup_stale_downloads_loop,
    extract_first_url,
    is_explicit_playlist_url,
    is_vk_audio_track_url,
    is_youtube_antibot_error,
    is_youtube_region_error,
    is_youtube_url,
    parse_time_input,
    uploaded_media_kind,
    YouTubeCollectionKind,
    VIDEO_CONVERSION_PROFILES,
    youtube_collection_context,
)
from .file_share import (
    FileShareStore,
    cleanup_expired_loop,
    format_file_size,
    start_file_share_server,
)
from .failed_downloads import FailedDownloadStore
from .jobs import JobKind, JobStatus, JobStore, ProgressSnapshot, download_started_text
from .images import ImageService, SUPPORTED_IMAGE_EXTENSIONS
from .telegram_files import copy_local_bot_api_path
from .telegram_session import IPv4AiohttpSession
from .security import UnsafeUrlError, validate_public_url


logging.basicConfig(level=logging.INFO)
settings = get_settings()
telegram_proxy_url = None if settings.telegram_api_base_url else settings.outbound_proxy_url
bot = Bot(
    settings.telegram_bot_token,
    session=IPv4AiohttpSession(
        proxy=telegram_proxy_url,
        api_base_url=settings.telegram_api_base_url,
        timeout=settings.telegram_request_timeout_seconds,
    ),
)
dp = Dispatcher()
downloader = Downloader(
    settings.download_dir,
    settings.max_file_mb,
    proxy_url=settings.outbound_proxy_url,
    gif_max_seconds=settings.gif_max_seconds,
    gif_width=settings.gif_width,
    gif_fps=settings.gif_fps,
    concurrent_fragments=settings.ytdlp_concurrent_fragments,
    use_aria2c=settings.ytdlp_use_aria2c,
    allow_private_urls=settings.allow_private_urls,
    youtube_cookies_file=settings.youtube_cookies_file,
)
documents = DocumentService(
    settings.download_dir,
    settings.document_max_file_mb,
    proxy_url=settings.outbound_proxy_url,
    allow_private_urls=settings.allow_private_urls,
)
images = ImageService(settings.document_max_file_mb)
jobs = JobStore(max_concurrent_jobs=settings.max_concurrent_jobs)
shared_files = FileShareStore(ttl_seconds=settings.file_share_ttl_hours * 3600, storage_dir=settings.file_share_dir)
delivery = DeliveryService(settings, shared_files)
audit = AuditLogger(settings.audit_log_path)
failed_downloads = FailedDownloadStore(settings.failed_downloads_path)
pending_urls: dict[int, str] = {}
pending_direct_audio: dict[int, list] = {}
pending_trim: dict[int, dict] = {}
pending_documents: dict[int, DocumentInfo] = {}
pending_document_steps: dict[int, dict] = {}
pending_uploaded_media: dict[int, UploadedMediaInfo] = {}
pending_uploaded_media_steps: dict[int, dict] = {}
pending_subtitle_tracks: dict[int, list[SubtitleTrack]] = {}
pending_playlists: dict[int, PlaylistInfo] = {}
VIDEO_AUDIO_EXTRACTION_FORMATS = frozenset({"mp3", "m4a", "wav"})


def forget_user_state(user_id: int) -> None:
    pending_urls.pop(user_id, None)
    pending_direct_audio.pop(user_id, None)
    pending_trim.pop(user_id, None)
    pending_document_steps.pop(user_id, None)
    pending_uploaded_media_steps.pop(user_id, None)
    pending_subtitle_tracks.pop(user_id, None)
    pending_playlists.pop(user_id, None)
    old_document = pending_documents.pop(user_id, None)
    if old_document:
        documents.cleanup(old_document.path)
    old_media = pending_uploaded_media.pop(user_id, None)
    if old_media:
        downloader.cleanup(old_media.path)


def is_temporary_file_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        isinstance(exc, (TelegramNetworkError, FileNotFoundError))
        or "temporarily unavailable" in text
        or "wrong file_id" in text
        or "serverdisconnectederror" in text
    )


async def download_telegram_file_with_retry(telegram_file, destination) -> None:
    async def copy_from_local_storage() -> bool:
        if not settings.telegram_api_base_url:
            return False
        telegram_file_info = await bot.get_file(telegram_file.file_id)
        file_path = telegram_file_info.file_path or ""
        return copy_local_bot_api_path(
            file_path,
            destination,
            root=Path(settings.telegram_local_storage_root),
        )

    delays = [1, 2, 4, 8]
    last_error: Exception | None = None
    for attempt, delay in enumerate([0, *delays], start=1):
        if delay:
            await asyncio.sleep(delay)
        try:
            if await copy_from_local_storage():
                logging.info("Telegram file copied from local Bot API storage")
                return
            await bot.download(telegram_file, destination=destination)
            return
        except (TelegramBadRequest, TelegramNetworkError, FileNotFoundError) as exc:
            last_error = exc
            if not is_temporary_file_error(exc):
                raise
            if attempt > len(delays):
                break
            logging.warning("Telegram file is not ready yet, retrying in %ss: %s", delay or delays[0], exc)
    if last_error:
        raise last_error


async def audit_message(message: Message, action: str, *, status: str = "ok", detail: dict | None = None) -> None:
    await audit.log(action, user=message.from_user, chat=message.chat, status=status, detail=detail)


async def audit_callback(callback: CallbackQuery, action: str, *, status: str = "ok", detail: dict | None = None) -> None:
    chat = callback.message.chat if callback.message else None
    await audit.log(action, user=callback.from_user, chat=chat, status=status, detail=detail)


def media_download_audit_detail(
    operation_id: str,
    *,
    url: str,
    kind: str,
    quality: str,
    trim: TrimRequest | None = None,
    result: DownloadResult | None = None,
    delivered: bool | None = None,
    error: Exception | None = None,
) -> dict:
    detail = {
        "operation_id": operation_id,
        "url": url,
        "kind": kind,
        "quality": quality,
        "trimmed": trim is not None,
    }
    if trim is not None:
        detail.update({"trim_start": trim.start, "trim_end": trim.end})
    if result is not None:
        detail["title"] = result.title
        width = getattr(result, "width", None)
        height = getattr(result, "height", None)
        if width and height:
            detail.update({"width": width, "height": height})
        with suppress(OSError):
            detail["file_size"] = result.path.stat().st_size
    if delivered is not None:
        detail["delivered"] = delivered
    if error is not None:
        detail.update({"error_type": type(error).__name__, "error": str(error)[:500]})
    return detail


async def audit_media_download(
    message: Message,
    user,
    action: str,
    *,
    status: str,
    detail: dict,
) -> None:
    try:
        await audit.log(action, user=user, chat=message.chat, status=status, detail=detail)
    except Exception:
        logging.exception(
            "Audit write failed: action=%s operation_id=%s",
            action,
            detail.get("operation_id"),
        )


class MediaDownloadAudit:
    def __init__(
        self,
        message: Message,
        user,
        *,
        url: str,
        kind: str,
        quality: str,
        trim: TrimRequest | None = None,
    ) -> None:
        self.message = message
        self.user = user
        self.operation_id = uuid.uuid4().hex
        self.url = url
        self.kind = kind
        self.quality = quality
        self.trim = trim

    def detail(
        self,
        *,
        result: DownloadResult | None = None,
        delivered: bool | None = None,
        error: Exception | None = None,
    ) -> dict:
        return media_download_audit_detail(
            self.operation_id,
            url=self.url,
            kind=self.kind,
            quality=self.quality,
            trim=self.trim,
            result=result,
            delivered=delivered,
            error=error,
        )

    async def started(self) -> None:
        await audit_media_download(
            self.message,
            self.user,
            "media_download_started",
            status="started",
            detail=self.detail(),
        )

    async def finished(
        self,
        status: str,
        *,
        result: DownloadResult | None = None,
        delivered: bool | None = None,
        error: Exception | None = None,
    ) -> bool:
        await audit_media_download(
            self.message,
            self.user,
            "media_download_finished",
            status=status,
            detail=self.detail(result=result, delivered=delivered, error=error),
        )
        if status != "error" or isinstance(error, UnsupportedVkAudioTrack):
            return False
        return await notify_support_about_download_failure(
            self.message,
            self.user,
            url=self.url,
            kind=self.kind,
            quality=self.quality,
            operation_id=self.operation_id,
            error=error,
        )


async def update_status_message(message: Message, user_id: int) -> None:
    last_text = ""
    while jobs.get(user_id):
        text = jobs.describe(user_id)
        if text != last_text:
            with suppress(TelegramBadRequest):
                await message.edit_text(text)
            last_text = text
        await asyncio.sleep(5)


async def finish_download_message(message: Message, user_id: int, text: str) -> None:
    with suppress(TelegramBadRequest):
        await message.edit_text(text)


def media_download_error_text(
    action: str,
    error: Exception,
    *,
    support_notified: bool = False,
) -> str:
    if isinstance(error, UnsupportedVkAudioTrack):
        text = str(error)
    elif is_youtube_antibot_error(error):
        text = (
            f"Не смогла {action}: YouTube временно проверяет запросы от сервера. "
            "Я повторила загрузку через VPN, но пока не получилось. "
            "Попробуй ещё раз немного позже 💜"
        )
    elif is_youtube_region_error(error):
        text = (
            f"Не смогла {action}: этот ролик недоступен в текущем VPN-регионе. "
            "Для него нужен другой регион подключения."
        )
    elif any(
        marker in str(error).casefold()
        for marker in ("video unavailable", "claimed content")
    ):
        text = (
            f"Не смогла {action}: YouTube сообщает, что этот ролик недоступен "
            "или ограничен правообладателем."
        )
    else:
        text = f"Не получилось {action}: {error}"
    if support_notified:
        text += "\n\nЯ уже передала ссылку техподдержке — мы всё проверим 🌷"
    return text


def should_retry_failed_download(error: Exception) -> bool:
    text = str(error).casefold()
    return is_youtube_antibot_error(error) or (
        "rutube" in text and "у вас включён vpn" in text
    )


def remember_failed_download(message: Message, user_id: int, url: str, kind: str,
                             quality: str, trim: TrimRequest | None, error: Exception) -> bool:
    if not should_retry_failed_download(error):
        return False
    try:
        failed_downloads.add(
            chat_id=message.chat.id, user_id=user_id, url=url, kind=kind,
            quality=quality,
            trim={"start": trim.start, "end": trim.end} if trim else None,
        )
        return True
    except (OSError, ValueError, RuntimeError):
        logging.exception("Could not save failed download for retry")
        return False


class RetryChat:
    """The subset of Message used by DeliveryService for a saved chat."""

    def __init__(self, chat_id: int):
        self.chat_id = chat_id

    async def answer(self, text, **kwargs):
        return await bot.send_message(self.chat_id, text, **kwargs)

    async def answer_video(self, video, **kwargs):
        return await bot.send_video(self.chat_id, video, **kwargs)

    async def answer_audio(self, audio, **kwargs):
        return await bot.send_audio(self.chat_id, audio, **kwargs)

    async def answer_document(self, document, **kwargs):
        return await bot.send_document(self.chat_id, document, **kwargs)

    async def answer_animation(self, animation, **kwargs):
        return await bot.send_animation(self.chat_id, animation, **kwargs)


async def retry_failed_downloads_loop() -> None:
    while True:
        for item in failed_downloads.due():
            result = None
            try:
                if time.time() - item["created"] > 7 * 86400:
                    failed_downloads.complete(item["id"])
                    continue
                trim = TrimRequest(**item["trim"]) if item["trim"] else None
                if item["kind"] == "video":
                    result = await downloader.download_video(item["url"], item["quality"], trim=trim)
                else:
                    result = await downloader.download_audio(item["url"], item["quality"], trim=trim)
                chat = RetryChat(item["chat_id"])
                delivered = await delivery.send_or_share_result(chat, result)
                if delivered:
                    failed_downloads.complete(item["id"])
                    await chat.answer("Прости, что пришлось подождать 💜 Я снова здесь, и твой файл уже готов ✨")
                else:
                    failed_downloads.defer(item["id"])
            except Exception:
                logging.exception("Retry of saved download failed")
                failed_downloads.defer(item["id"])
            finally:
                if result is not None:
                    downloader.cleanup(result.path)
        await asyncio.sleep(3600)


def _support_failure_category(error: Exception | None) -> str:
    if error is None:
        return "результат не удалось доставить в Telegram"
    if is_youtube_antibot_error(error):
        return "YouTube запросил временную антибот-проверку"
    if is_youtube_region_error(error):
        return "материал недоступен в текущем VPN-регионе"
    message = str(error).casefold()
    if "video unavailable" in message or "claimed content" in message:
        return "материал недоступен или ограничен правообладателем"
    return f"ошибка загрузки ({type(error).__name__})"


async def notify_support_about_download_failure(
    message: Message,
    user,
    *,
    url: str,
    kind: str,
    quality: str,
    operation_id: str,
    error: Exception | None,
) -> bool:
    if settings.support_chat_id is None:
        return False
    username = f"@{user.username}" if getattr(user, "username", None) else "не указан"
    chat_id = getattr(getattr(message, "chat", None), "id", "неизвестно")
    text = (
        "🚨 DIVA не смогла скачать материал\n\n"
        f"Ссылка: {url}\n"
        f"Тип: {kind}\n"
        f"Качество: {quality}\n"
        f"Пользователь: {username} (ID {getattr(user, 'id', 'неизвестно')})\n"
        f"Чат ID: {chat_id}\n"
        f"Операция: {operation_id}\n"
        f"Причина: {_support_failure_category(error)}"
    )
    try:
        await bot.send_message(
            settings.support_chat_id,
            text,
            disable_web_page_preview=True,
        )
    except TelegramAPIError as exc:
        logging.warning("Could not notify DIVA support: %s", type(exc).__name__)
        return False
    return True


def support_reply_target(message: Message, support_chat_id: int | None, bot_id: int) -> int | None:
    if support_chat_id is None or message.chat.type != "private":
        return None
    if message.chat.id != support_chat_id or message.from_user.id != support_chat_id:
        return None
    alert = message.reply_to_message
    if alert is None or alert.from_user is None or alert.from_user.id != bot_id:
        return None
    alert_text = alert.text or ""
    if not alert_text.startswith("🚨 DIVA не смогла скачать материал\n"):
        return None
    match = re.search(r"(?m)^Чат ID: ([1-9]\d{0,18})$", alert_text)
    return int(match.group(1)) if match else None


def action_keyboard(
    is_playlist: bool = False,
    include_youtube_tools: bool = False,
) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(text="🎬 Видео", callback_data="mode:video"),
            InlineKeyboardButton(text="🎧 Аудио", callback_data="mode:audio"),
        ],
    ]
    if include_youtube_tools and not is_playlist:
        buttons.append([
            InlineKeyboardButton(text="📝 Субтитры TXT", callback_data="mode:subtitles"),
            InlineKeyboardButton(text="💬 Комментарии TXT", callback_data="mode:comments"),
        ])
    buttons.append([InlineKeyboardButton(text="🔎 Найти MP3 на странице", callback_data="mode:direct_audio")])
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def action_keyboard_for_url(url: str) -> InlineKeyboardMarkup:
    return action_keyboard(
        is_explicit_playlist_url(url),
        include_youtube_tools=is_youtube_url(url),
    )


def subtitle_tracks_keyboard(tracks: list[SubtitleTrack]) -> InlineKeyboardMarkup:
    buttons = []
    for index, track in enumerate(tracks):
        source = "авто" if track.automatic else "авторские"
        label = f"📝 {track.name} ({source})"[:64]
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"subtitle:{index}")])
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def comments_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔥 Популярные 100", callback_data="comments:top:100")],
        [InlineKeyboardButton(text="🕒 Новые 100", callback_data="comments:new:100")],
        [InlineKeyboardButton(text="📚 Все комментарии", callback_data="comments:all")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def video_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐ Лучшее", callback_data="video_quality:best"),
            InlineKeyboardButton(text="📺 1080p", callback_data="video_quality:1080"),
        ],
        [
            InlineKeyboardButton(text="📺 720p", callback_data="video_quality:720"),
            InlineKeyboardButton(text="📱 480p", callback_data="video_quality:480"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="mode:root")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def audio_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💿 Оригинал", callback_data="audio_quality:original"),
            InlineKeyboardButton(text="🎵 MP3 320", callback_data="audio_quality:320"),
        ],
        [
            InlineKeyboardButton(text="🎵 MP3 192", callback_data="audio_quality:192"),
            InlineKeyboardButton(text="🎵 MP3 128", callback_data="audio_quality:128"),
        ],
        [InlineKeyboardButton(text="🗜️ Сжать MP3", callback_data="mode:audio_compress")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="mode:root")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def audio_compress_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🗜️ 128 kbps", callback_data="audio_compress_quality:128"),
            InlineKeyboardButton(text="🗜️ 96 kbps", callback_data="audio_compress_quality:96"),
        ],
        [InlineKeyboardButton(text="🗜️ 64 kbps", callback_data="audio_compress_quality:64")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="mode:audio")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def video_delivery_keyboard(
    quality: str,
    back_callback: str = "mode:video",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬇️ Скачать полностью", callback_data=f"video_full:{quality}")],
        [InlineKeyboardButton(text="✂️ Обрезать фрагмент", callback_data=f"video_trim:{quality}")],
        [InlineKeyboardButton(text="🎞️ Обрезать в GIF", callback_data=f"video_gif:{quality}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_callback)],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def audio_delivery_keyboard(
    quality: str,
    back_callback: str = "mode:audio",
    quality_mode: str = "a",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬇️ Скачать полностью", callback_data=f"audio_full:{quality}")],
        [
            InlineKeyboardButton(
                text="✂️ Обрезать фрагмент",
                callback_data=f"audio_trim:{quality}:{quality_mode}",
            )
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_callback)],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def quality_callback(mode: str, quality: str) -> str:
    prefixes = {"v": "video_quality", "a": "audio_quality", "c": "audio_compress_quality"}
    return f"{prefixes[mode]}:{quality}"


def quality_menu_callback(mode: str) -> str:
    return {"v": "mode:video", "a": "mode:audio", "c": "mode:audio_compress"}[mode]


def is_valid_media_choice(mode: str, quality: str) -> bool:
    allowed_qualities = {
        "v": {"best", "1080", "720", "480"},
        "a": {"original", "320", "192", "128"},
        "c": {"128", "96", "64"},
    }
    return quality in allowed_qualities.get(mode, set())


def media_scope_keyboard(
    mode: str,
    quality: str,
    collection_kind: YouTubeCollectionKind,
) -> InlineKeyboardMarkup:
    kind = "video" if mode == "v" else "audio"
    item_label = "🎬 Только это видео" if kind == "video" else "🎵 Только этот файл"
    buttons = [[
        InlineKeyboardButton(
            text=item_label,
            callback_data=f"media_scope:single:{mode}:{quality}",
        )
    ]]
    if collection_kind == YouTubeCollectionKind.MIX:
        buttons.extend([
            [InlineKeyboardButton(
                text="📻 Первые 10 из Mix",
                callback_data=f"playlist_mix:{mode}:10:{quality}",
            )],
            [InlineKeyboardButton(
                text="📻 Первые 20 из Mix",
                callback_data=f"playlist_mix:{mode}:20:{quality}",
            )],
        ])
    else:
        buttons.append([
            InlineKeyboardButton(
                text="📚 Весь плейлист",
                callback_data=f"media_scope:playlist:{mode}:{quality}",
            )
        ])
    buttons.extend([
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=quality_menu_callback(mode))],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def playlist_confirmation_keyboard(mode: str, quality: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="✅ Начать загрузку",
            callback_data=f"playlist_start:{mode}:{quality}",
        )],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=quality_callback(mode, quality))],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def trim_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="trim:back")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def document_keyboard(info: DocumentInfo) -> InlineKeyboardMarkup:
    if info.kind == "image":
        return image_action_keyboard()
    buttons = [
        [InlineKeyboardButton(text="💾 Сохранить в чат", callback_data="doc:save")],
    ]
    if info.kind == "pdf":
        buttons.extend([
            [InlineKeyboardButton(text="ℹ️ Информация", callback_data="doc:info")],
            [InlineKeyboardButton(text="✂️ Извлечь страницы", callback_data="doc:extract")],
        ])
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def image_action_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🗜️ Сжать", callback_data="image:compress_menu"),
            InlineKeyboardButton(text="🔄 Конвертировать", callback_data="image:convert_menu"),
        ],
        [InlineKeyboardButton(text="💾 Сохранить в чат", callback_data="doc:save")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def image_conversion_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🟦 PNG", callback_data="image:convert:png"),
            InlineKeyboardButton(text="🖼️ JPEG", callback_data="image:convert:jpeg"),
            InlineKeyboardButton(text="🌐 WebP", callback_data="image:convert:webp"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="image:root")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def image_compression_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✨ Лёгкое · до 2560 px", callback_data="image:compress:light")],
        [InlineKeyboardButton(text="⚖️ Среднее · до 1920 px", callback_data="image:compress:balanced")],
        [InlineKeyboardButton(text="📦 Сильное · до 1280 px", callback_data="image:compress:strong")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="image:root")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def document_summary(info: DocumentInfo) -> str:
    if info.kind == "pdf":
        pages = info.page_count if info.page_count is not None else "неизвестно"
        return f"📄 PDF: {info.title}\nСтраниц: {pages}\n\nЧто сделать?"
    if info.kind == "image":
        dimensions = f"{info.image_width}×{info.image_height}" if info.image_width and info.image_height else ""
        details = " · ".join(part for part in (info.image_format, dimensions, format_file_size(info.path)) if part)
        return f"🖼️ Изображение: {info.title}\n{details}\n\nЧто сделать?"
    return f"📄 Документ: {info.title}\n\nЧто сделать?"


def is_image_filename(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS


def uploaded_audio_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💾 Сохранить в чат", callback_data="media:save")],
        [InlineKeyboardButton(text="🔄 Конвертировать", callback_data="media_audio_convert_menu")],
        [InlineKeyboardButton(text="🖼 Добавить обложку", callback_data="media_cover:audio")],
        [
            InlineKeyboardButton(text="🗜️ MP3 128", callback_data="media_audio_compress:128"),
            InlineKeyboardButton(text="🗜️ MP3 96", callback_data="media_audio_compress:96"),
        ],
        [InlineKeyboardButton(text="🗜️ MP3 64", callback_data="media_audio_compress:64")],
        [InlineKeyboardButton(text="✂️ Обрезать", callback_data="media_audio_trim")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def uploaded_video_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💾 Сохранить в чат", callback_data="media:save")],
        [InlineKeyboardButton(text="🔄 Конвертировать", callback_data="media_video_convert_menu")],
        [InlineKeyboardButton(text="🖼 Добавить обложку", callback_data="media_cover:video")],
        [
            InlineKeyboardButton(text="🗜️ Сжать 720p", callback_data="media_video_compress:720"),
            InlineKeyboardButton(text="🗜️ Сжать 480p", callback_data="media_video_compress:480"),
        ],
        [InlineKeyboardButton(text="🗜️ Сжать 360p", callback_data="media_video_compress:360")],
        [InlineKeyboardButton(text="✂️ Обрезать фрагмент", callback_data="media_video_trim")],
        [InlineKeyboardButton(text="🎞️ Сделать GIF", callback_data="media_video_gif")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def uploaded_audio_conversion_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎵 MP3", callback_data="media_audio_convert:mp3"),
            InlineKeyboardButton(text="〰️ WAV", callback_data="media_audio_convert:wav"),
        ],
        [
            InlineKeyboardButton(text="🍎 M4A", callback_data="media_audio_convert:m4a"),
            InlineKeyboardButton(text="💎 FLAC", callback_data="media_audio_convert:flac"),
        ],
        [
            InlineKeyboardButton(text="🟢 OGG", callback_data="media_audio_convert:ogg"),
            InlineKeyboardButton(text="🔊 OPUS", callback_data="media_audio_convert:opus"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="media_audio_convert_back")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def uploaded_video_conversion_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎬 MP4", callback_data="media_video_convert:mp4"),
            InlineKeyboardButton(text="🌐 WebM", callback_data="media_video_convert:webm"),
        ],
        [
            InlineKeyboardButton(text="🍎 MOV", callback_data="media_video_convert:mov"),
            InlineKeyboardButton(text="📦 MKV", callback_data="media_video_convert:mkv"),
        ],
        [InlineKeyboardButton(text="🎧 MP3 · только звук", callback_data="media_video_extract_audio:mp3")],
        [
            InlineKeyboardButton(text="🍎 M4A · звук", callback_data="media_video_extract_audio:m4a"),
            InlineKeyboardButton(text="〰️ WAV · звук", callback_data="media_video_extract_audio:wav"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="media_video_convert_back")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def uploaded_cover_wait_keyboard(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"media_cover_back:{kind}")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")],
    ])


def uploaded_media_summary(info: UploadedMediaInfo) -> str:
    if info.kind == "video":
        return f"🎬 Видео: {info.title}\n\nЧто сделать с файлом?"
    return f"🎧 Аудио: {info.title}\n\nЧто сделать с файлом?"


def direct_audio_keyboard(files: list) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text=f"🎵 {i + 1}. {_compact_track_title(item.title)}",
                callback_data=f"direct:{i}",
            )
        ]
        for i, item in enumerate(files[:10])
    ]
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _compact_track_title(title: str, limit: int = 52) -> str:
    normalized = " ".join(title.split())
    if len(normalized) <= limit:
        return normalized
    tail_length = 18
    return f"{normalized[: limit - tail_length - 1]}…{normalized[-tail_length:]}"


async def show_direct_audio_choices(message: Message, user_id: int, url: str, *, fallback: bool = False) -> bool:
    files, title = await downloader.find_direct_audio(url)
    if not files:
        return False
    pending_urls[user_id] = url
    pending_direct_audio[user_id] = files
    prefix = "Обычный разбор ссылки не подошел, но я нашла аудиофайлы на странице." if fallback else "Нашла аудиофайлы."
    await message.answer(
        f"{prefix}\nВсего: {len(files)}\nСтраница: {title}\nВыбери файл:",
        reply_markup=direct_audio_keyboard(files),
    )
    return True


@dp.message(Command("start", "help"))
async def start(message: Message) -> None:
    await audit_message(message, "command_start")
    await message.answer(
        "Пришли ссылку на YouTube, TikTok, Instagram, VK, OK, SoundCloud или другой сайт. "
        "Еще можно прислать PDF/DOCX/TXT/картинку или прямую ссылку на документ."
    )


@dp.message(Command("status"))
async def status(message: Message) -> None:
    await audit_message(message, "command_status")
    await message.answer(jobs.describe(message.from_user.id))


@dp.message(Command("cancel"))
async def cancel_command(message: Message) -> None:
    forget_user_state(message.from_user.id)
    cancelled = jobs.cancel(message.from_user.id)
    await audit_message(message, "command_cancel", detail={"cancelled": cancelled})
    await message.answer("Текущая задача будет остановлена." if cancelled else "Активных задач нет.")


@dp.message(Command("reply"))
async def reply_to_failed_download(message: Message) -> None:
    target_id = support_reply_target(message, settings.support_chat_id, bot.id)
    if target_id is None:
        await message.answer("Ответь командой /reply на моё уведомление о неудачной загрузке в личном чате техподдержки.")
        return
    reply_text = (message.text or "").partition(" ")[2].strip()
    if not reply_text or len(reply_text) > 4000:
        await message.answer("После /reply напиши сообщение длиной от 1 до 4000 символов.")
        return
    try:
        await bot.send_message(target_id, reply_text, parse_mode=None)
    except TelegramAPIError as exc:
        logging.warning("Could not send support reply: %s", type(exc).__name__)
        await audit_message(message, "support_reply", status="error", detail={"target_chat_id": target_id})
        await message.answer("Не смогла доставить ответ. Проверь, что пользователь не заблокировал бота.")
        return
    await audit_message(message, "support_reply", detail={"target_chat_id": target_id})
    await message.answer("Сообщение отправлено от имени DIVA 💜")


@dp.message(F.text)
async def handle_text(message: Message) -> None:
    media_step = pending_uploaded_media_steps.get(message.from_user.id)
    if media_step:
        await handle_uploaded_media_time(message, media_step)
        return

    document_step = pending_document_steps.get(message.from_user.id)
    if document_step:
        await handle_document_step(message, document_step)
        return

    trim_state = pending_trim.get(message.from_user.id)
    if trim_state:
        await handle_trim_time(message, trim_state)
        return

    url = extract_first_url(message.text or "")
    if not url:
        await message.answer("Пришли ссылку, и я попробую достать из нее видео или аудио.")
        return
    try:
        validate_public_url(url, allow_private=settings.allow_private_urls)
    except UnsafeUrlError as exc:
        await audit_message(message, "url_rejected", status="error", detail={"url": url, "error": str(exc)})
        await message.answer(f"Не могу открыть эту ссылку: {exc}")
        return

    await audit_message(message, "url_received", detail={"url": url})
    if is_vk_audio_track_url(url):
        user_id = message.from_user.id
        pending_urls.pop(user_id, None)
        pending_playlists.pop(user_id, None)
        pending_direct_audio.pop(user_id, None)
        await audit_message(message, "url_rejected", status="unsupported", detail={"url": url, "reason": "vk_audio_track"})
        await message.answer(VK_AUDIO_TRACK_HELP)
        return

    if is_document_url(url):
        status = await message.answer("📄 Проверяю документ...")
        await handle_document_url(message, status, url)
        return

    pending_urls[message.from_user.id] = url
    pending_playlists.pop(message.from_user.id, None)
    is_playlist = is_explicit_playlist_url(url)
    await audit_message(
        message,
        "url_menu_shown",
        detail={"url": url, "is_playlist": is_playlist},
    )
    await message.answer(
        "🔗 Что подготовить?",
        reply_markup=action_keyboard_for_url(url),
    )


@dp.message(F.audio)
async def handle_audio_upload(message: Message) -> None:
    await audit_message(message, "audio_upload_received", detail={"file_name": message.audio.file_name, "file_size": message.audio.file_size})
    await handle_uploaded_media(message, message.audio, message.audio.file_name or "audio.mp3", "audio")


@dp.message(F.video)
async def handle_video_upload(message: Message) -> None:
    await audit_message(message, "video_upload_received", detail={"file_name": message.video.file_name, "file_size": message.video.file_size})
    await handle_uploaded_media(message, message.video, message.video.file_name or "video.mp4", "video")


@dp.message(F.photo)
async def handle_photo_upload(message: Message) -> None:
    photo = message.photo[-1]
    filename = f"image-{photo.file_unique_id}.jpg"
    media_step = pending_uploaded_media_steps.get(message.from_user.id)
    if media_step and media_step.get("action") == "cover":
        await process_uploaded_media_cover(message, photo, filename, media_step)
        return
    await audit_message(
        message,
        "image_upload_received",
        detail={"file_name": filename, "file_size": photo.file_size, "source": "photo"},
    )
    await import_document_upload(message, photo, filename)


@dp.message(F.document)
async def handle_document_upload(message: Message) -> None:
    mime_type = (message.document.mime_type or "").lower()
    media_step = pending_uploaded_media_steps.get(message.from_user.id)
    if media_step and media_step.get("action") == "cover":
        filename = message.document.file_name or "cover"
        if mime_type.startswith("image/") or is_image_filename(filename):
            await process_uploaded_media_cover(message, message.document, filename, media_step)
        else:
            await message.answer("Пришли обложку картинкой в JPG или PNG 🖼")
        return
    media_kind = uploaded_media_kind(message.document.file_name, mime_type)
    await audit_message(
        message,
        "document_upload_received",
        detail={"file_name": message.document.file_name, "file_size": message.document.file_size, "mime_type": mime_type},
    )
    if media_kind:
        fallback_name = "video.mp4" if media_kind == "video" else "audio.mp3"
        await handle_uploaded_media(
            message,
            message.document,
            message.document.file_name or fallback_name,
            media_kind,
        )
        return
    await import_document_upload(message, message.document, message.document.file_name or "document")


async def import_document_upload(message: Message, telegram_file, filename: str) -> None:
    user_id = message.from_user.id
    forget_user_state(user_id)
    image_upload = is_image_filename(filename)
    status = await message.answer("Получаю изображение..." if image_upload else "Получаю документ...")
    temp_path = documents.work_dir / f"telegram-{telegram_file.file_unique_id}"
    try:
        started_at = time.monotonic()
        await download_telegram_file_with_retry(telegram_file, temp_path)
        downloaded_at = time.monotonic()
        info = await documents.import_local_file(temp_path, filename)
        imported_at = time.monotonic()
        pending_documents[user_id] = info
        await status.edit_text(document_summary(info), reply_markup=document_keyboard(info))
        finished_at = time.monotonic()
        timing = {
            "file_name": filename,
            "file_size": getattr(telegram_file, "file_size", None),
            "kind": info.kind,
            "pages": info.page_count,
            "download_ms": round((downloaded_at - started_at) * 1000),
            "import_ms": round((imported_at - downloaded_at) * 1000),
            "reply_ms": round((finished_at - imported_at) * 1000),
            "total_ms": round((finished_at - started_at) * 1000),
        }
        logging.info("Document upload timing: %s", timing)
        action = "image_upload_ready" if info.kind == "image" else "document_upload_ready"
        await audit_message(message, action, detail=timing)
    except Exception as exc:
        logging.exception("Document upload failed")
        action = "image_upload_ready" if image_upload else "document_upload_ready"
        await audit_message(message, action, status="error", detail={"file_name": filename, "error": str(exc)})
        await status.edit_text(f"Не получилось обработать файл: {exc}")
    finally:
        temp_path.unlink(missing_ok=True)


async def handle_uploaded_media(message: Message, telegram_file, filename: str, kind: str = "audio") -> None:
    user_id = message.from_user.id
    forget_user_state(user_id)
    status = await message.answer("Получаю файл...")
    suffix = "." + filename.rsplit(".", 1)[1] if "." in filename else (".mp4" if kind == "video" else ".mp3")
    temp_path = downloader.download_dir / f"telegram-media-{telegram_file.file_unique_id}{suffix}"
    try:
        started_at = time.monotonic()
        await download_telegram_file_with_retry(telegram_file, temp_path)
        info = await downloader.import_media_file(temp_path, filename, kind)
        pending_uploaded_media[user_id] = info
        keyboard = uploaded_video_keyboard() if kind == "video" else uploaded_audio_keyboard()
        await status.edit_text(uploaded_media_summary(info), reply_markup=keyboard)
        await audit_message(
            message,
            f"{kind}_upload_ready",
            detail={
                "file_name": filename,
                "file_size": getattr(telegram_file, "file_size", None),
                "total_ms": round((time.monotonic() - started_at) * 1000),
            },
        )
    except Exception as exc:
        logging.exception("Uploaded media failed")
        await audit_message(message, f"{kind}_upload_ready", status="error", detail={"file_name": filename, "error": str(exc)})
        await status.edit_text(f"Не получилось обработать файл: {exc}")
    finally:
        temp_path.unlink(missing_ok=True)


async def handle_document_url(message: Message, status: Message, url: str) -> None:
    user_id = message.from_user.id
    forget_user_state(user_id)
    try:
        info = await documents.download_url(url)
        pending_documents[user_id] = info
        await audit_message(message, "document_url_ready", detail={"url": url, "kind": info.kind, "file_size": info.size_bytes, "pages": info.page_count})
        await status.edit_text(document_summary(info), reply_markup=document_keyboard(info))
    except Exception as exc:
        logging.exception("Document URL failed")
        await audit_message(message, "document_url_ready", status="error", detail={"url": url, "error": str(exc)})
        await status.edit_text(f"Не получилось скачать документ: {exc}")


@dp.callback_query(F.data == "cancel")
async def cancel(callback: CallbackQuery) -> None:
    forget_user_state(callback.from_user.id)
    await audit_callback(callback, "cancel")
    await callback.message.edit_text("Отменено.")
    await callback.answer()


@dp.callback_query(F.data == "doc:save")
async def save_document(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info:
        await callback.message.edit_text("Документ потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    label = "Изображение" if info.kind == "image" else "Документ"
    await callback.message.edit_text(f"{label} готово. Загружаю в чат 📤")
    await callback.answer()
    result = DownloadResult(info.path, info.title, "document")
    delivered = await delivery.send_or_share_result(callback.message, result)
    await audit_callback(callback, "document_save", detail={"title": info.title, "file_size": info.size_bytes, "delivered": delivered})
    await answer_done_if_delivered(callback.message, delivered)


@dp.callback_query(F.data == "image:root")
async def return_to_image_actions(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info or info.kind != "image":
        await callback.message.edit_text("Изображение потерялось. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(document_summary(info), reply_markup=image_action_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "image:convert_menu")
async def show_image_conversion(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info or info.kind != "image":
        await callback.message.edit_text("Изображение потерялось. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text("В какой формат конвертировать?", reply_markup=image_conversion_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "image:compress_menu")
async def show_image_compression(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info or info.kind != "image":
        await callback.message.edit_text("Изображение потерялось. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text("Выбери уровень сжатия:", reply_markup=image_compression_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("image:convert:"))
async def convert_uploaded_image(callback: CallbackQuery) -> None:
    target = callback.data.rsplit(":", 1)[1]
    await process_uploaded_image(callback, "convert", target)


@dp.callback_query(F.data.startswith("image:compress:"))
async def compress_uploaded_image(callback: CallbackQuery) -> None:
    profile = callback.data.rsplit(":", 1)[1]
    await process_uploaded_image(callback, "compress", profile)


async def process_uploaded_image(callback: CallbackQuery, action: str, option: str) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info or info.kind != "image":
        await callback.message.edit_text("Изображение потерялось. Пришли его еще раз.")
        await callback.answer()
        return
    verb = "Конвертирую" if action == "convert" else "Сжимаю"
    await callback.message.edit_text(f"{verb} изображение... ⚙️")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    job_started = False
    try:
        jobs.start(user_id, JobKind.IMAGE, f"{verb.lower()} изображения")
        job_started = True
        if action == "convert":
            result = await images.convert(info.path, option)
        else:
            result = await images.compress(info.path, option)
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(
            callback,
            f"image_{action}",
            detail={
                "title": info.title,
                "option": option,
                "source_size": info.size_bytes,
                "result_size": result.path.stat().st_size,
                "delivered": delivered,
            },
        )
        await answer_done_if_delivered(callback.message, delivered)
    except Exception as exc:
        logging.exception("Image processing failed")
        await audit_callback(
            callback,
            f"image_{action}",
            status="error",
            detail={"title": info.title, "option": option, "error": str(exc)},
        )
        await callback.message.answer(f"Не получилось обработать изображение: {exc}")
    finally:
        if job_started:
            jobs.finish(user_id)


@dp.callback_query(F.data == "doc:info")
async def show_document_info(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info:
        await callback.message.edit_text("Документ потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    if info.kind != "pdf":
        await callback.message.edit_text("Информация пока доступна только для PDF.")
        await callback.answer()
        return
    await callback.message.edit_text(
        f"📄 {info.title}\n"
        f"Тип: PDF\n"
        f"Размер: {format_file_size(info.path)}\n"
        f"Страниц: {info.page_count}",
        reply_markup=document_keyboard(info),
    )
    await audit_callback(callback, "document_info", detail={"title": info.title, "file_size": info.size_bytes, "pages": info.page_count})
    await callback.answer()


@dp.callback_query(F.data == "doc:extract")
async def ask_document_pages(callback: CallbackQuery) -> None:
    info = pending_documents.get(callback.from_user.id)
    if not info:
        await callback.message.edit_text("Документ потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    if info.kind != "pdf":
        await callback.message.edit_text("Извлечение страниц пока доступно только для PDF.")
        await callback.answer()
        return
    pending_document_steps[callback.from_user.id] = {"action": "extract_pages"}
    await callback.message.edit_text(
        f"Введи страницы, которые нужно извлечь из PDF.\n"
        f"Например: 1-3,5,8\n"
        f"Всего страниц: {info.page_count}"
    )
    await audit_callback(callback, "document_extract_requested", detail={"title": info.title, "pages": info.page_count})
    await callback.answer()


async def handle_document_step(message: Message, document_step: dict) -> None:
    info = pending_documents.get(message.from_user.id)
    if not info:
        pending_document_steps.pop(message.from_user.id, None)
        await message.answer("Документ потерялся. Пришли его еще раз.")
        return
    if document_step.get("action") != "extract_pages":
        pending_document_steps.pop(message.from_user.id, None)
        await message.answer("Не понял действие с документом. Пришли документ еще раз.")
        return
    status = await message.answer("Извлекаю страницы...")
    result = None
    user_id = message.from_user.id
    try:
        jobs.start(user_id, JobKind.DOCUMENT, "PDF страницы")
        result = await documents.extract_pdf_pages(info.path, message.text or "")
        pending_document_steps.pop(user_id, None)
        await finish_download_message(status, user_id, "PDF готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_message(message, "document_extract_finished", detail={"title": info.title, "pages": message.text, "delivered": delivered})
        await answer_done_if_delivered(message, delivered)
    except Exception as exc:
        logging.exception("Document pages extraction failed")
        await audit_message(message, "document_extract_finished", status="error", detail={"title": info.title, "pages": message.text, "error": str(exc)})
        await status.edit_text(f"Не получилось извлечь страницы: {exc}")
    finally:
        jobs.finish(user_id)


@dp.callback_query(F.data == "media:save")
async def save_uploaded_media(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info:
        await callback.message.edit_text("Файл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text("Файл готов. Загружаю в чат 📤")
    await callback.answer()
    result = DownloadResult(info.path, info.title, info.kind)
    delivered = await delivery.send_or_share_result(callback.message, result)
    await audit_callback(callback, "uploaded_media_save", detail={"title": info.title, "kind": info.kind, "delivered": delivered})
    await answer_done_if_delivered(callback.message, delivered)


@dp.callback_query(F.data.startswith("media_cover:"))
async def ask_uploaded_media_cover(callback: CallbackQuery) -> None:
    kind = callback.data.rsplit(":", 1)[1]
    info = pending_uploaded_media.get(callback.from_user.id)
    if kind not in {"audio", "video"} or not info or info.kind != kind:
        await callback.message.edit_text("Файл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    pending_uploaded_media_steps[callback.from_user.id] = {
        "kind": kind,
        "action": "cover",
        "step": "image",
    }
    await audit_callback(callback, f"uploaded_{kind}_cover_requested", detail={"title": info.title})
    await callback.message.edit_text(
        "🖼 Пришли картинку для обложки в JPG или PNG.\n"
        "Я аккуратно подготовлю её и добавлю к файлу.",
        reply_markup=uploaded_cover_wait_keyboard(kind),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("media_cover_back:"))
async def return_from_uploaded_media_cover(callback: CallbackQuery) -> None:
    kind = callback.data.rsplit(":", 1)[1]
    info = pending_uploaded_media.get(callback.from_user.id)
    pending_uploaded_media_steps.pop(callback.from_user.id, None)
    if kind not in {"audio", "video"} or not info or info.kind != kind:
        await callback.message.edit_text("Файл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    keyboard = uploaded_video_keyboard() if kind == "video" else uploaded_audio_keyboard()
    await callback.message.edit_text(uploaded_media_summary(info), reply_markup=keyboard)
    await callback.answer()


async def process_uploaded_media_cover(
    message: Message,
    telegram_file,
    filename: str,
    media_step: dict,
) -> None:
    user_id = message.from_user.id
    kind = media_step.get("kind")
    info = pending_uploaded_media.get(user_id)
    if kind not in {"audio", "video"} or not info or info.kind != kind:
        pending_uploaded_media_steps.pop(user_id, None)
        await message.answer("Файл потерялся. Пришли его еще раз.")
        return

    pending_uploaded_media_steps.pop(user_id, None)
    status = await message.answer(download_started_text("Добавляю обложку", "🖼"))
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_IMAGE_EXTENSIONS:
        suffix = ".jpg"
    temp_path = downloader.download_dir / f"telegram-cover-{telegram_file.file_unique_id}{suffix}"
    cover_path = None
    result = None
    status_task = None
    try:
        jobs.start(user_id, JobKind.AUDIO if kind == "audio" else JobKind.VIDEO, "добавление обложки")
        jobs.update_progress(user_id, ProgressSnapshot(stage="Добавляю обложку", percent=None))
        status_task = asyncio.create_task(update_status_message(status, user_id))
        await download_telegram_file_with_retry(telegram_file, temp_path)
        cover_path = await images.prepare_media_cover(temp_path, info.path.parent)
        result = await downloader.embed_media_cover(
            info.path,
            cover_path,
            kind,
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        await finish_download_message(status, user_id, "Обложка готова. Загружаю файл в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_message(
            message,
            f"uploaded_{kind}_cover",
            detail={"title": info.title, "cover_file": filename, "delivered": delivered},
        )
        await answer_done_if_delivered(message, delivered)
    except DownloadCancelled:
        await audit_message(message, f"uploaded_{kind}_cover", status="cancelled", detail={"title": info.title})
        await status.edit_text("Задача отменена.")
    except Exception as exc:
        logging.exception("Uploaded %s cover processing failed", kind)
        await audit_message(
            message,
            f"uploaded_{kind}_cover",
            status="error",
            detail={"title": info.title, "cover_file": filename, "error": str(exc)},
        )
        await status.edit_text(f"Не получилось добавить обложку: {exc}")
    finally:
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task
        temp_path.unlink(missing_ok=True)
        if cover_path is not None:
            cover_path.unlink(missing_ok=True)


@dp.callback_query(F.data == "media_audio_convert_menu")
async def show_uploaded_audio_conversion_menu(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "audio":
        await callback.message.edit_text("Аудиофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(
        "🎧 В какой формат конвертировать аудио?",
        reply_markup=uploaded_audio_conversion_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "media_video_convert_menu")
async def show_uploaded_video_conversion_menu(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "video":
        await callback.message.edit_text("Видеофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(
        "🎬 Выбери формат видео или извлеки только звук:",
        reply_markup=uploaded_video_conversion_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "media_audio_convert_back")
async def return_to_uploaded_audio_menu(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "audio":
        await callback.message.edit_text("Аудиофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(uploaded_media_summary(info), reply_markup=uploaded_audio_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "media_video_convert_back")
async def return_to_uploaded_video_menu(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "video":
        await callback.message.edit_text("Видеофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(uploaded_media_summary(info), reply_markup=uploaded_video_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("media_audio_convert:"))
async def convert_uploaded_audio(callback: CallbackQuery) -> None:
    await process_uploaded_media_conversion(callback, "audio")


@dp.callback_query(F.data.startswith("media_video_convert:"))
async def convert_uploaded_video(callback: CallbackQuery) -> None:
    await process_uploaded_media_conversion(callback, "video")


@dp.callback_query(F.data.startswith("media_video_extract_audio:"))
async def extract_uploaded_video_audio(callback: CallbackQuery) -> None:
    await process_uploaded_media_conversion(callback, "video", extract_audio=True)


async def process_uploaded_media_conversion(
    callback: CallbackQuery,
    kind: str,
    *,
    extract_audio: bool = False,
) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    label = "Аудиофайл" if kind == "audio" else "Видеофайл"
    if not info or info.kind != kind:
        await callback.message.edit_text(f"{label} потерялся. Пришли его еще раз.")
        await callback.answer()
        return

    target = callback.data.rsplit(":", 1)[1]
    if extract_audio:
        allowed_formats = VIDEO_AUDIO_EXTRACTION_FORMATS
    else:
        allowed_formats = AUDIO_CONVERSION_PROFILES if kind == "audio" else VIDEO_CONVERSION_PROFILES
    if target not in allowed_formats:
        await callback.answer("Этот формат не поддерживается.", show_alert=True)
        return

    audit_action = "uploaded_video_extract_audio" if extract_audio else f"uploaded_{kind}_convert"
    action_text = (
        f"Начала извлекать аудио в {target.upper()}"
        if extract_audio
        else f"Начала конвертацию в {target.upper()}"
    )
    await callback.message.edit_text(download_started_text(action_text, "🔄"))
    await callback.answer()
    user_id = callback.from_user.id
    result = None
    status_task = None
    try:
        job_kind = JobKind.AUDIO if kind == "audio" or extract_audio else JobKind.VIDEO
        job_label = (
            f"извлечение аудио в {target.upper()}"
            if extract_audio
            else f"конвертация {kind} в {target.upper()}"
        )
        jobs.start(user_id, job_kind, job_label)
        jobs.update_progress(user_id, ProgressSnapshot(stage=action_text, percent=None))
        await audit_callback(
            callback,
            f"{audit_action}_started",
            status="started",
            detail={"title": info.title, "format": target},
        )
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        if kind == "audio" or extract_audio:
            result = await downloader.convert_audio_file(
                info.path,
                target,
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        else:
            result = await downloader.convert_video_file(
                info.path,
                target,
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        await finish_download_message(callback.message, user_id, "Файл готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(
            callback,
            audit_action,
            detail={"title": info.title, "format": target, "delivered": delivered},
        )
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled:
        await audit_callback(
            callback,
            audit_action,
            status="cancelled",
            detail={"title": info.title, "format": target},
        )
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Uploaded %s conversion failed", kind)
        await audit_callback(
            callback,
            audit_action,
            status="error",
            detail={"title": info.title, "format": target, "error": str(exc)},
        )
        failure_action = "извлечь аудио" if extract_audio else "конвертировать файл"
        await callback.message.answer(f"Не получилось {failure_action}: {exc}")
    finally:
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("media_audio_compress:"))
async def compress_uploaded_audio(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "audio":
        await callback.message.edit_text("Аудиофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text(f"Сжимаю аудио в MP3 {quality}...")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    try:
        jobs.start(user_id, JobKind.AUDIO, f"сжатие файла MP3 {quality}")
        result = await downloader.compress_audio_file(
            info.path,
            quality,
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(callback, "uploaded_audio_compress", detail={"title": info.title, "quality": quality, "delivered": delivered})
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled:
        await audit_callback(callback, "uploaded_audio_compress", status="cancelled", detail={"title": info.title, "quality": quality})
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Uploaded audio compression failed")
        await audit_callback(callback, "uploaded_audio_compress", status="error", detail={"title": info.title, "quality": quality, "error": str(exc)})
        await callback.message.answer(f"Не получилось сжать аудио: {exc}")
    finally:
        jobs.finish(user_id)


@dp.callback_query(F.data.startswith("media_video_compress:"))
async def compress_uploaded_video(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "video":
        await callback.message.edit_text("Видеофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text(f"Сжимаю видео до {quality}p...")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    try:
        jobs.start(user_id, JobKind.VIDEO, f"сжатие видео {quality}p")
        result = await downloader.compress_video_file(
            info.path,
            quality,
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(
            callback,
            "uploaded_video_compress",
            detail={"title": info.title, "quality": quality, "delivered": delivered},
        )
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled:
        await audit_callback(
            callback,
            "uploaded_video_compress",
            status="cancelled",
            detail={"title": info.title, "quality": quality},
        )
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Uploaded video compression failed")
        await audit_callback(
            callback,
            "uploaded_video_compress",
            status="error",
            detail={"title": info.title, "quality": quality, "error": str(exc)},
        )
        await callback.message.answer(f"Не получилось сжать видео: {exc}")
    finally:
        jobs.finish(user_id)


@dp.callback_query(F.data == "media_audio_trim")
async def ask_uploaded_audio_trim_start(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "audio":
        await callback.message.edit_text("Аудиофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    pending_uploaded_media_steps[callback.from_user.id] = {"kind": "audio", "action": "trim", "step": "start"}
    await audit_callback(callback, "uploaded_audio_trim_requested", detail={"title": info.title})
    await callback.message.edit_text("Введи начальное время аудиофрагмента. Например: 1:05")
    await callback.answer()


@dp.callback_query(F.data == "media_video_trim")
async def ask_uploaded_video_trim_start(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "video":
        await callback.message.edit_text("Видеофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    pending_uploaded_media_steps[callback.from_user.id] = {"kind": "video", "action": "trim", "step": "start"}
    await audit_callback(callback, "uploaded_video_trim_requested", detail={"title": info.title})
    await callback.message.edit_text("Введи начальное время фрагмента. Например: 1:05")
    await callback.answer()


@dp.callback_query(F.data == "media_video_gif")
async def ask_uploaded_video_gif_start(callback: CallbackQuery) -> None:
    info = pending_uploaded_media.get(callback.from_user.id)
    if not info or info.kind != "video":
        await callback.message.edit_text("Видеофайл потерялся. Пришли его еще раз.")
        await callback.answer()
        return
    pending_uploaded_media_steps[callback.from_user.id] = {"kind": "video", "action": "gif", "step": "start"}
    await audit_callback(callback, "uploaded_video_gif_requested", detail={"title": info.title})
    await callback.message.edit_text(
        f"Введи начальное время GIF. Например: 1:05\n"
        f"Максимальная длина GIF: {settings.gif_max_seconds} сек."
    )
    await callback.answer()


async def handle_uploaded_media_time(message: Message, media_step: dict) -> None:
    try:
        value = parse_time_input(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return

    if media_step["step"] == "start":
        media_step["start"] = value
        media_step["step"] = "end"
        await message.answer("Теперь введи конечное время. Например: 1:25")
        return

    start = int(media_step["start"])
    if value <= start:
        await message.answer("Конечное время должно быть больше начального.")
        return
    if media_step.get("action") == "gif" and value - start > settings.gif_max_seconds:
        await message.answer(f"GIF-фрагмент должен быть не длиннее {settings.gif_max_seconds} секунд.")
        return

    info = pending_uploaded_media.get(message.from_user.id)
    if not info:
        pending_uploaded_media_steps.pop(message.from_user.id, None)
        await message.answer("Файл потерялся. Пришли его еще раз.")
        return

    pending_uploaded_media_steps.pop(message.from_user.id, None)
    status = await message.answer(download_started_text("Начала обработку файла", "⚙️"))
    result = None
    user_id = message.from_user.id
    trim = TrimRequest(start=start, end=value)
    try:
        if media_step["kind"] == "audio":
            jobs.start(user_id, JobKind.AUDIO, "обрезка аудиофайла")
            result = await downloader.trim_audio_file(
                info.path,
                trim,
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        elif media_step["action"] == "gif":
            jobs.start(user_id, JobKind.GIF, "GIF из видеофайла")
            result = await downloader.convert_video_file_to_gif(
                info.path,
                trim,
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        else:
            jobs.start(user_id, JobKind.VIDEO, "обрезка видеофайла")
            result = await downloader.trim_video_file(
                info.path,
                trim,
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        await finish_download_message(status, user_id, "Файл готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_message(
            message,
            f"uploaded_{media_step['kind']}_{media_step['action']}_finished",
            detail={"title": info.title, "start": start, "end": value, "delivered": delivered},
        )
        await answer_done_if_delivered(message, delivered)
    except DownloadCancelled:
        await audit_message(message, f"uploaded_{media_step['kind']}_{media_step['action']}_finished", status="cancelled", detail={"title": info.title})
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Uploaded media processing failed")
        await audit_message(
            message,
            f"uploaded_{media_step['kind']}_{media_step['action']}_finished",
            status="error",
            detail={"title": info.title, "start": start, "end": value, "error": str(exc)},
        )
        await status.edit_text(f"Не получилось обработать файл: {exc}")
    finally:
        jobs.finish(user_id)


@dp.callback_query(F.data == NEXT_ACTION_CALLBACK)
async def next_action(callback: CallbackQuery) -> None:
    forget_user_state(callback.from_user.id)
    await callback.message.edit_text("🔗 Бросай новую ссылку 🎬🎧")
    await callback.answer()


@dp.callback_query(F.data.in_({"mode:root", RETURN_TO_SOURCE_CALLBACK}))
async def return_to_source(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    pending_trim.pop(callback.from_user.id, None)
    await callback.message.edit_text(
        "🔗 Что подготовить из этой ссылки?",
        reply_markup=action_keyboard_for_url(url),
    )
    await callback.answer()


@dp.callback_query(F.data == "mode:video")
async def choose_video(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Выбери качество видео:", reply_markup=video_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "mode:audio")
async def choose_audio(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Выбери качество аудио:", reply_markup=audio_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "mode:audio_compress")
async def choose_audio_compression(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Выбери степень сжатия MP3:", reply_markup=audio_compress_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "mode:subtitles")
async def choose_subtitles(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    url = pending_urls.get(user_id)
    if not url or not is_youtube_url(url):
        await callback.message.edit_text("Ссылка потерялась. Пришли YouTube-ссылку еще раз.")
        await callback.answer()
        return
    await callback.answer()
    await callback.message.edit_text("📝 Ищу доступные субтитры...")
    try:
        tracks = await downloader.list_subtitle_tracks(url)
        if not tracks:
            pending_subtitle_tracks.pop(user_id, None)
            await audit_callback(callback, "subtitle_tracks", status="error", detail={"url": url, "count": 0})
            await callback.message.edit_text("Субтитры для этого видео не нашла.")
            return
        pending_subtitle_tracks[user_id] = tracks
        await audit_callback(callback, "subtitle_tracks", detail={"url": url, "count": len(tracks)})
        await callback.message.edit_text(
            "📝 Выбери язык субтитров:",
            reply_markup=subtitle_tracks_keyboard(tracks),
        )
    except Exception as exc:
        logging.exception("Subtitle discovery failed")
        await audit_callback(callback, "subtitle_tracks", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.edit_text(
            "Не смогла получить список субтитров. Возможно, YouTube временно их не отдает."
        )


@dp.callback_query(F.data.startswith("subtitle:"))
async def download_subtitle(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    url = pending_urls.get(user_id)
    tracks = pending_subtitle_tracks.get(user_id) or []
    try:
        index = int(callback.data.split(":", 1)[1])
        track = tracks[index]
    except (IndexError, TypeError, ValueError):
        await callback.message.edit_text("Выбор устарел. Пришли YouTube-ссылку еще раз.")
        await callback.answer()
        return
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return

    await callback.message.edit_text(download_started_text("Начала загрузку субтитров", "📝"))
    await callback.answer()
    result = None
    status_task = None
    try:
        jobs.start(user_id, JobKind.SUBTITLES, f"субтитры {track.language}")
        jobs.update_progress(user_id, ProgressSnapshot(stage="Получение субтитров"))
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_subtitle(
            url,
            track,
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.is_cancelled(user_id):
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "TXT с субтитрами готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(
            callback,
            "subtitle_download",
            detail={"url": url, "language": track.language, "automatic": track.automatic, "delivered": delivered},
        )
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled:
        await audit_callback(callback, "subtitle_download", status="cancelled", detail={"url": url})
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Subtitle download failed")
        await audit_callback(callback, "subtitle_download", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.answer("Не смогла скачать субтитры. Попробуй другой язык.")
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data == "mode:comments")
async def choose_comments(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url or not is_youtube_url(url):
        await callback.message.edit_text("Ссылка потерялась. Пришли YouTube-ссылку еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text("💬 Какие комментарии собрать?", reply_markup=comments_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "comments:all")
async def download_all_comments(callback: CallbackQuery) -> None:
    await run_comments_export(callback, sort="top", limit=None)


@dp.callback_query(F.data.startswith("comments:"))
async def download_selected_comments(callback: CallbackQuery) -> None:
    try:
        _, sort, raw_limit = callback.data.split(":", 2)
        limit = int(raw_limit)
        if sort not in {"top", "new"} or limit != 100:
            raise ValueError
    except (AttributeError, ValueError):
        await callback.message.edit_text("Выбор устарел. Пришли YouTube-ссылку еще раз.")
        await callback.answer()
        return
    await run_comments_export(callback, sort=sort, limit=limit)


async def run_comments_export(callback: CallbackQuery, sort: str, limit: int | None) -> None:
    user_id = callback.from_user.id
    url = pending_urls.get(user_id)
    if not url or not is_youtube_url(url):
        await callback.message.edit_text("Ссылка потерялась. Пришли YouTube-ссылку еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(download_started_text("Начала собирать комментарии", "💬"))
    await callback.answer()
    result = None
    status_task = None
    try:
        label = "все комментарии" if limit is None else f"комментарии {limit}"
        jobs.start(user_id, JobKind.COMMENTS, label)
        jobs.update_progress(user_id, ProgressSnapshot(stage="Сбор комментариев"))
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_comments(
            url,
            sort,
            limit,
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.is_cancelled(user_id):
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "TXT с комментариями готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_callback(
            callback,
            "comments_download",
            detail={"url": url, "sort": sort, "limit": limit, "delivered": delivered},
        )
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled:
        await audit_callback(callback, "comments_download", status="cancelled", detail={"url": url})
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Comment export failed")
        await audit_callback(callback, "comments_download", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.answer(
            "Не смогла собрать комментарии. Возможно, они отключены или YouTube временно их не отдает."
        )
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("video_quality:"))
async def choose_video_delivery(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    url = pending_urls.get(callback.from_user.id, "")
    pending_playlists.pop(callback.from_user.id, None)
    context = youtube_collection_context(url)
    if context:
        await callback.message.edit_text(
            "Что скачать?",
            reply_markup=media_scope_keyboard("v", quality, context.kind),
        )
        await callback.answer()
        return
    await callback.message.edit_text(
        "Как скачать видео?",
        reply_markup=video_delivery_keyboard(quality),
    )
    await callback.answer()


@dp.callback_query(
    F.data.startswith("audio_quality:")
    | F.data.startswith("audio_compress_quality:")
    | F.data.startswith("audio:")
    | F.data.startswith("audio_compress:")
)
async def choose_audio_delivery(callback: CallbackQuery) -> None:
    mode, quality = callback.data.split(":", 1)
    quality_mode = "c" if "compress" in mode else "a"
    back_callback = quality_menu_callback(quality_mode)
    url = pending_urls.get(callback.from_user.id, "")
    pending_playlists.pop(callback.from_user.id, None)
    context = youtube_collection_context(url)
    if context:
        await callback.message.edit_text(
            "Что скачать?",
            reply_markup=media_scope_keyboard(quality_mode, quality, context.kind),
        )
        await callback.answer()
        return
    await callback.message.edit_text(
        "Как скачать аудио?",
        reply_markup=audio_delivery_keyboard(
            quality,
            back_callback,
            quality_mode,
        ),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("media_scope:single:"))
async def choose_single_item(callback: CallbackQuery) -> None:
    try:
        _, _, mode, quality = callback.data.split(":", 3)
        back_callback = quality_callback(mode, quality)
    except (KeyError, ValueError):
        await callback.message.edit_text("Выбор устарел. Пришли ссылку еще раз.")
        await callback.answer()
        return
    if mode == "v":
        await callback.message.edit_text(
            "Как скачать видео?",
            reply_markup=video_delivery_keyboard(quality, back_callback),
        )
    else:
        await callback.message.edit_text(
            "Как скачать аудио?",
            reply_markup=audio_delivery_keyboard(quality, back_callback, mode),
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("media_scope:playlist:"))
async def prepare_regular_playlist(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    context = youtube_collection_context(url or "")
    try:
        _, _, mode, quality = callback.data.split(":", 3)
        if not is_valid_media_choice(mode, quality):
            raise ValueError
    except (AttributeError, ValueError):
        context = None
    if not url or not context or context.kind != YouTubeCollectionKind.PLAYLIST:
        await callback.message.edit_text("Плейлист потерялся. Пришли ссылку еще раз.")
        await callback.answer()
        return

    configured_limit = settings.max_playlist_video_items if mode == "v" else settings.max_playlist_audio_items
    limit = min(configured_limit, 100)
    pending_playlists.pop(callback.from_user.id, None)
    await callback.message.edit_text("📚 Проверяю состав плейлиста...")
    await callback.answer()
    try:
        info = await downloader.list_playlist_entries(url, limit)
        pending_playlists[callback.from_user.id] = info
        available = len(info.entries)
        total = str(info.total_count) if info.total_count is not None else "неизвестно"
        if info.truncated:
            scope_text = (
                f"В плейлисте: {total}.\n"
                f"Безопасный лимит: первые {available}."
            )
        else:
            scope_text = f"В плейлисте: {available}. Скачаю все."
        await callback.message.edit_text(
            f"📚 {info.title[:200]}\n{scope_text}\n\n"
            "Каждый файл отправлю сразу, как только он будет готов. Начинаю?",
            reply_markup=playlist_confirmation_keyboard(mode, quality),
        )
        await audit_callback(
            callback,
            "playlist_inspected",
            detail={
                "url": url,
                "title": info.title,
                "total_count": info.total_count,
                "selected_count": available,
                "truncated": info.truncated,
            },
        )
    except Exception as exc:
        logging.exception("Playlist inspection failed")
        await audit_callback(callback, "playlist_inspected", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.edit_text(f"Не смогла прочитать плейлист: {exc}")


@dp.callback_query(F.data.startswith("playlist_start:"))
async def start_regular_playlist(callback: CallbackQuery) -> None:
    try:
        _, mode, quality = callback.data.split(":", 2)
        if not is_valid_media_choice(mode, quality):
            raise ValueError
    except (AttributeError, ValueError):
        await callback.message.edit_text("Выбор устарел. Пришли ссылку еще раз.")
        await callback.answer()
        return
    info = pending_playlists.pop(callback.from_user.id, None)
    if not info:
        await callback.message.edit_text("Данные плейлиста устарели. Выбери его еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(
        download_started_text(f"Начала загрузку плейлиста из {len(info.entries)} файлов", "📚")
    )
    await callback.answer()
    await run_playlist_download(callback, info, mode, quality)


@dp.callback_query(F.data.startswith("playlist_mix:"))
async def start_youtube_mix(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    context = youtube_collection_context(url or "")
    try:
        _, mode, raw_limit, quality = callback.data.split(":", 3)
        limit = int(raw_limit)
        if not is_valid_media_choice(mode, quality) or limit not in {10, 20}:
            raise ValueError
    except (AttributeError, ValueError):
        context = None
    if not url or not context or context.kind != YouTubeCollectionKind.MIX:
        await callback.message.edit_text("YouTube Mix потерялся. Пришли ссылку еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(f"📻 Собираю первые {limit} файлов из YouTube Mix...")
    await callback.answer()
    try:
        info = await downloader.list_playlist_entries(url, limit)
    except Exception as exc:
        logging.exception("YouTube Mix inspection failed")
        await audit_callback(callback, "youtube_mix_inspected", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.edit_text(f"Не смогла прочитать YouTube Mix: {exc}")
        return
    await callback.message.edit_text(
        download_started_text(f"Начала загрузку {len(info.entries)} файлов из Mix", "📻")
    )
    await audit_callback(callback, "youtube_mix_inspected", detail={"url": url, "count": len(info.entries)})
    await run_playlist_download(callback, info, mode, quality)


@dp.callback_query(F.data.startswith("playlist_options:"))
async def redirect_legacy_playlist_menu(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id, "")
    context = youtube_collection_context(url)
    try:
        _, kind, quality = callback.data.split(":", 2)
        mode = "v" if kind == "video" else "a"
    except ValueError:
        context = None
    if not context:
        await callback.message.edit_text("Выбор устарел. Пришли ссылку еще раз.")
    else:
        await callback.message.edit_text(
            "Меню плейлиста обновилось. Что скачать?",
            reply_markup=media_scope_keyboard(mode, quality, context.kind),
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("video_trim:"))
async def ask_trim_start(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    back_callback = quality_callback("v", quality) if youtube_collection_context(url) else "mode:video"
    pending_trim[callback.from_user.id] = {
        "url": url,
        "quality": quality,
        "step": "start",
        "back_callback": back_callback,
    }
    await callback.message.edit_text(
        "Введи начальное время фрагмента. Например: 1:05",
        reply_markup=trim_back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("audio_trim:"))
async def ask_audio_trim_start(callback: CallbackQuery) -> None:
    parts = callback.data.split(":", 2)
    quality = parts[1]
    quality_mode = parts[2] if len(parts) == 3 and parts[2] in {"a", "c"} else "a"
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    back_callback = (
        quality_callback(quality_mode, quality)
        if youtube_collection_context(url)
        else quality_menu_callback(quality_mode)
    )
    pending_trim[callback.from_user.id] = {
        "url": url,
        "quality": quality,
        "step": "start",
        "output": "audio",
        "back_callback": back_callback,
        "quality_mode": quality_mode,
    }
    await callback.message.edit_text(
        "Введи начальное время аудио. Например: 1:05",
        reply_markup=trim_back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("video_gif:"))
async def ask_gif_start(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    back_callback = quality_callback("v", quality) if youtube_collection_context(url) else "mode:video"
    pending_trim[callback.from_user.id] = {
        "url": url,
        "quality": quality,
        "step": "start",
        "output": "gif",
        "back_callback": back_callback,
    }
    await callback.message.edit_text(
        f"Введи начальное время GIF. Например: 1:05\n"
        f"Максимальная длина GIF: {settings.gif_max_seconds} сек.",
        reply_markup=trim_back_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "trim:back")
async def return_from_trim(callback: CallbackQuery) -> None:
    trim_state = pending_trim.pop(callback.from_user.id, None)
    if not trim_state:
        await callback.message.edit_text("Выбор устарел. Пришли ссылку еще раз.")
        await callback.answer()
        return
    quality = trim_state["quality"]
    if trim_state.get("output") == "audio":
        await callback.message.edit_text(
            "Как скачать аудио?",
            reply_markup=audio_delivery_keyboard(
                quality,
                trim_state.get("back_callback", "mode:audio"),
                trim_state.get("quality_mode", "a"),
            ),
        )
    else:
        await callback.message.edit_text(
            "Как скачать видео?",
            reply_markup=video_delivery_keyboard(
                quality,
                trim_state.get("back_callback", "mode:video"),
            ),
        )
    await callback.answer()


async def handle_trim_time(message: Message, trim_state: dict) -> None:
    try:
        value = parse_time_input(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return

    if trim_state["step"] == "start":
        trim_state["start"] = value
        trim_state["step"] = "end"
        await message.answer(
            "Теперь введи конечное время. Например: 1:25",
            reply_markup=trim_back_keyboard(),
        )
        return

    start = int(trim_state["start"])
    if value <= start:
        await message.answer("Конечное время должно быть больше начального.")
        return
    if trim_state.get("output") == "gif" and value - start > settings.gif_max_seconds:
        await message.answer(f"GIF-фрагмент должен быть не длиннее {settings.gif_max_seconds} секунд.")
        return
    url = trim_state["url"]
    quality = trim_state["quality"]
    pending_trim.pop(message.from_user.id, None)
    if trim_state.get("output") == "gif":
        status = await message.answer(download_started_text("Начала загрузку и создание GIF", "🎬"))
        await run_gif_download(message, status, message.from_user.id, url, quality, TrimRequest(start=start, end=value))
    elif trim_state.get("output") == "audio":
        status = await message.answer(download_started_text("Начала загрузку и обрезку аудио", "✂️"))
        await run_audio_download(
            message,
            status,
            message.from_user.id,
            url,
            quality,
            TrimRequest(start=start, end=value),
        )
    else:
        status = await message.answer(download_started_text("Начала загрузку и обрезку видео", "✂️"))
        await run_video_download(message, status, message.from_user.id, url, quality, TrimRequest(start=start, end=value))


@dp.callback_query(F.data == "mode:direct_audio")
async def choose_direct_audio(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text("Ищу прямые аудиофайлы на странице...")
    await callback.answer()
    try:
        found_audio = await show_direct_audio_choices(callback.message, callback.from_user.id, url)
        if not found_audio:
            await audit_callback(callback, "direct_audio_search", status="error", detail={"url": url, "result": "not_found"})
            await callback.message.answer("Прямых MP3/M4A/OGG/WAV ссылок на странице не нашла.")
            return
        await audit_callback(callback, "direct_audio_search", detail={"url": url, "result": "found"})
    except Exception as exc:
        logging.exception("Direct audio parse failed")
        await audit_callback(callback, "direct_audio_search", status="error", detail={"url": url, "error": str(exc)})
        await callback.message.answer(f"Не получилось разобрать страницу: {exc}")


@dp.callback_query(F.data.startswith("video_full:"))
async def download_video(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text(download_started_text("Начала загрузку видео", "🎬"))
    await callback.answer()
    await run_video_download(
        callback.message,
        callback.message,
        callback.from_user.id,
        url,
        quality,
        audit_user=callback.from_user,
    )


async def run_video_download(
    message: Message,
    status_message: Message,
    user_id: int,
    url: str,
    quality: str,
    trim: TrimRequest | None = None,
    *,
    audit_user=None,
) -> None:
    result = None
    status_task = None
    actor = audit_user or message.from_user
    audit_event = MediaDownloadAudit(
        message,
        actor,
        url=url,
        kind="video",
        quality=quality,
        trim=trim,
    )
    try:
        jobs.start(user_id, JobKind.VIDEO, f"видео {quality}")
        await audit_event.started()
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        result = await downloader.download_video(
            url,
            quality,
            trim=trim,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await audit_event.finished("cancelled", result=result)
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, "Файл готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_event.finished(
            "ok" if delivered else "error",
            result=result,
            delivered=delivered,
        )
        await answer_done_if_delivered(
            message,
            delivered,
            reuse_source=True,
        )
    except DownloadCancelled as exc:
        await audit_event.finished("cancelled", error=exc)
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Video download failed")
        queued = remember_failed_download(message, user_id, url, "video", quality, trim, exc)
        support_notified = await audit_event.finished("error", error=exc)
        await message.answer(
            media_download_error_text(
                "скачать видео",
                exc,
                support_notified=support_notified,
            )
            + ("\n\nЯ попробую снова и пришлю файл сюда, если загрузка восстановится 🔔" if queued else "")
        )
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


async def run_gif_download(
    message: Message,
    status_message: Message,
    user_id: int,
    url: str,
    quality: str,
    trim: TrimRequest,
    *,
    audit_user=None,
) -> None:
    result = None
    status_task = None
    actor = audit_user or message.from_user
    audit_event = MediaDownloadAudit(
        message,
        actor,
        url=url,
        kind="gif",
        quality=quality,
        trim=trim,
    )
    try:
        jobs.start(user_id, JobKind.GIF, f"GIF {quality}")
        await audit_event.started()
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        result = await downloader.download_gif(
            url,
            quality,
            trim=trim,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await audit_event.finished("cancelled", result=result)
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, "GIF готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_event.finished(
            "ok" if delivered else "error",
            result=result,
            delivered=delivered,
        )
        await answer_done_if_delivered(
            message,
            delivered,
            reuse_source=True,
        )
    except DownloadCancelled as exc:
        await audit_event.finished("cancelled", error=exc)
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("GIF download failed")
        support_notified = await audit_event.finished("error", error=exc)
        await message.answer(
            media_download_error_text(
                "создать GIF",
                exc,
                support_notified=support_notified,
            )
        )
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("audio_full:"))
async def download_audio(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text(download_started_text("Начала загрузку аудио", "🎧"))
    await callback.answer()
    await run_audio_download(
        callback.message,
        callback.message,
        callback.from_user.id,
        url,
        quality,
        audit_user=callback.from_user,
    )


async def run_audio_download(
    message: Message,
    status_message: Message,
    user_id: int,
    url: str,
    quality: str,
    trim: TrimRequest | None = None,
    *,
    audit_user=None,
) -> None:
    result = None
    status_task = None
    actor = audit_user or message.from_user
    audit_event = MediaDownloadAudit(
        message,
        actor,
        url=url,
        kind="audio",
        quality=quality,
        trim=trim,
    )
    try:
        label = f"аудио {quality}" + (" фрагмент" if trim else "")
        jobs.start(user_id, JobKind.AUDIO, label)
        await audit_event.started()
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        result = await downloader.download_audio(
            url,
            quality,
            trim=trim,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await audit_event.finished("cancelled", result=result)
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, "Файл готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(message, result)
        await audit_event.finished(
            "ok" if delivered else "error",
            result=result,
            delivered=delivered,
        )
        await answer_done_if_delivered(
            message,
            delivered,
            reuse_source=True,
        )
    except DownloadCancelled as exc:
        await audit_event.finished("cancelled", error=exc)
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Audio download failed")
        queued = remember_failed_download(message, user_id, url, "audio", quality, trim, exc)
        support_notified = await audit_event.finished("error", error=exc)
        await message.answer(
            media_download_error_text(
                "скачать аудио",
                exc,
                support_notified=support_notified,
            )
            + ("\n\nЯ попробую снова и пришлю файл сюда, если загрузка восстановится 🔔" if queued else "")
        )
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("direct:"))
async def download_direct_audio(callback: CallbackQuery) -> None:
    files = pending_direct_audio.get(callback.from_user.id) or []
    try:
        index = int(callback.data.split(":", 1)[1])
        item = files[index]
    except Exception:
        await callback.message.answer("Выбор устарел. Пришли ссылку еще раз.")
        await callback.answer()
        return
    await callback.message.edit_text(download_started_text("Начала загрузку аудиофайла", "🎧"))
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    status_task = None
    audit_event = MediaDownloadAudit(
        callback.message,
        callback.from_user,
        url=item.url,
        kind="direct_audio",
        quality="original",
    )
    try:
        jobs.start(user_id, JobKind.DIRECT_AUDIO, "аудиофайл")
        await audit_event.started()
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_direct_audio(
            item,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await audit_event.finished("cancelled", result=result)
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "Файл готов. Загружаю в чат 📤")
        delivered = await delivery.send_or_share_result(callback.message, result)
        await audit_event.finished(
            "ok" if delivered else "error",
            result=result,
            delivered=delivered,
        )
        await answer_done_if_delivered(callback.message, delivered)
    except DownloadCancelled as exc:
        await audit_event.finished("cancelled", error=exc)
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Direct audio download failed")
        support_notified = await audit_event.finished("error", error=exc)
        await callback.message.answer(
            media_download_error_text(
                "скачать файл",
                exc,
                support_notified=support_notified,
            )
        )
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(
    F.data.startswith("playlist_audio:") | F.data.startswith("playlist_video:")
)
async def redirect_legacy_playlist_start(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id, "")
    context = youtube_collection_context(url)
    try:
        prefix, _, quality = callback.data.split(":", 2)
        mode = "v" if prefix == "playlist_video" else "a"
    except (AttributeError, ValueError):
        context = None
    if not context:
        await callback.message.edit_text("Выбор устарел. Пришли ссылку еще раз.")
    else:
        await callback.message.edit_text(
            "Меню плейлиста обновилось. Что скачать?",
            reply_markup=media_scope_keyboard(mode, quality, context.kind),
        )
    await callback.answer()


async def run_playlist_download(
    callback: CallbackQuery,
    info: PlaylistInfo,
    mode: str,
    quality: str,
) -> None:
    message = callback.message
    user_id = callback.from_user.id
    audio = mode != "v"
    total = len(info.entries)
    delivered_count = 0
    failed_count = 0
    cancelled = False
    job_started = False
    status_task = None
    kind = JobKind.PLAYLIST_AUDIO if audio else JobKind.PLAYLIST_VIDEO
    label = f"плейлист {'аудио' if audio else 'видео'} x{total}"
    try:
        jobs.start(user_id, kind, label)
        job_started = True
        status_task = asyncio.create_task(update_status_message(message, user_id))
        for position, entry in enumerate(info.entries, start=1):
            if jobs.is_cancelled(user_id):
                cancelled = True
                break

            def update_item_progress(progress: ProgressSnapshot) -> None:
                jobs.update_progress(user_id, ProgressSnapshot(
                    stage=f"Файл {position}/{total} · {progress.stage}",
                    percent=progress.percent,
                    speed=progress.speed,
                    eta=progress.eta,
                ))

            result = None
            try:
                jobs.update_progress(
                    user_id,
                    ProgressSnapshot(stage=f"Файл {position}/{total} · подготовка", percent=0),
                )
                if audio:
                    result = await downloader.download_audio(
                        entry.url,
                        quality,
                        on_progress=update_item_progress,
                        should_cancel=lambda: jobs.is_cancelled(user_id),
                    )
                else:
                    result = await downloader.download_video(
                        entry.url,
                        quality,
                        on_progress=update_item_progress,
                        should_cancel=lambda: jobs.is_cancelled(user_id),
                    )
                if jobs.is_cancelled(user_id):
                    cancelled = True
                    break

                jobs.update_progress(
                    user_id,
                    ProgressSnapshot(stage=f"Файл {position}/{total} · отправляю в Telegram"),
                )
                numbered_result = DownloadResult(
                    path=result.path,
                    title=f"{position}/{total} · {result.title}",
                    kind=result.kind,
                )
                delivered = False
                for attempt in range(3):
                    try:
                        delivered = await delivery.send_or_share_result(message, numbered_result)
                        break
                    except TelegramRetryAfter as exc:
                        if attempt == 2:
                            raise
                        jobs.update_progress(
                            user_id,
                            ProgressSnapshot(
                                stage=f"Telegram попросил подождать {exc.retry_after} сек.",
                            ),
                        )
                        await asyncio.sleep(exc.retry_after + 1)
                if delivered:
                    delivered_count += 1
                else:
                    failed_count += 1
                await audit_callback(
                    callback,
                    "playlist_item_finished",
                    status="ok" if delivered else "error",
                    detail={
                        "playlist": info.title,
                        "index": entry.index,
                        "position": position,
                        "title": entry.title,
                        "kind": "audio" if audio else "video",
                        "quality": quality,
                        "delivered": delivered,
                    },
                )
            except DownloadCancelled:
                cancelled = True
                break
            except Exception as exc:
                failed_count += 1
                logging.exception("Playlist item failed: %s", entry.title)
                await audit_callback(
                    callback,
                    "playlist_item_finished",
                    status="error",
                    detail={
                        "playlist": info.title,
                        "index": entry.index,
                        "position": position,
                        "title": entry.title,
                        "kind": "audio" if audio else "video",
                        "quality": quality,
                        "error": str(exc),
                    },
                )
            finally:
                if result is not None:
                    downloader.cleanup(result.path)

        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task
            status_task = None

        if cancelled:
            summary = f"⏹ Загрузка остановлена.\nОтправлено: {delivered_count} из {total}."
            audit_status = "cancelled"
        else:
            summary = (
                f"✅ Плейлист завершён.\n"
                f"Отправлено: {delivered_count}.\n"
                f"Пропущено: {failed_count}."
            )
            audit_status = "ok" if failed_count == 0 else "partial"
        await finish_download_message(message, user_id, summary)
        await audit_callback(
            callback,
            "playlist_finished",
            status=audit_status,
            detail={
                "title": info.title,
                "kind": "audio" if audio else "video",
                "quality": quality,
                "requested": total,
                "delivered": delivered_count,
                "failed": failed_count,
            },
        )
        if not cancelled:
            await answer_done_if_delivered(message, delivered_count > 0, reuse_source=True)
    except Exception as exc:
        logging.exception("Playlist download failed")
        await message.answer(f"Не получилось скачать плейлист: {exc}")
    finally:
        if job_started:
            jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


async def main() -> None:
    retry_task = asyncio.create_task(retry_failed_downloads_loop())
    share_cleanup_task = asyncio.create_task(cleanup_expired_loop(shared_files))
    download_cleanup_task = asyncio.create_task(cleanup_stale_downloads_loop(
        downloader,
        max_age_seconds=settings.download_cleanup_age_hours * 3600,
        interval_seconds=settings.download_cleanup_interval_seconds,
    ))
    file_server = None
    if settings.public_base_url:
        file_server = await start_file_share_server(settings.file_share_host, settings.file_share_port, shared_files)
        logging.info("Direct download server is listening on %s:%s", settings.file_share_host, settings.file_share_port)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot)
    finally:
        for task in (share_cleanup_task, download_cleanup_task, retry_task):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if file_server is not None:
            await file_server.cleanup()
