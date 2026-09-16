import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import get_settings
from .downloader import DownloadCancelled, Downloader, TrimRequest, extract_first_url, format_time, parse_time_input
from .file_share import (
    FileShareStore,
    build_download_url,
    cleanup_expired_loop,
    file_size_mb,
    format_file_size,
    start_file_share_server,
)
from .jobs import JobKind, JobStatus, JobStore
from .telegram_session import IPv4AiohttpSession


logging.basicConfig(level=logging.INFO)
settings = get_settings()
telegram_proxy_url = None if settings.telegram_api_base_url else settings.outbound_proxy_url
bot = Bot(
    settings.telegram_bot_token,
    session=IPv4AiohttpSession(proxy=telegram_proxy_url, api_base_url=settings.telegram_api_base_url),
)
dp = Dispatcher()
downloader = Downloader(
    settings.download_dir,
    settings.max_file_mb,
    proxy_url=settings.outbound_proxy_url,
    gif_max_seconds=settings.gif_max_seconds,
    gif_width=settings.gif_width,
    gif_fps=settings.gif_fps,
)
jobs = JobStore()
shared_files = FileShareStore(ttl_seconds=settings.file_share_ttl_hours * 3600, storage_dir=settings.file_share_dir)
pending_urls: dict[int, str] = {}
pending_direct_audio: dict[int, list] = {}
pending_trim: dict[int, dict] = {}


def forget_user_state(user_id: int) -> None:
    pending_urls.pop(user_id, None)
    pending_direct_audio.pop(user_id, None)
    pending_trim.pop(user_id, None)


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


def direct_download_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Скачать файл", url=url)],
    ])


async def share_direct_download(message: Message, result, reason: str) -> bool:
    if not settings.public_base_url:
        await message.answer(
            f"{reason}\n\nПрямая ссылка не настроена на сервере. Нужно задать PUBLIC_BASE_URL."
        )
        return False

    token = await shared_files.register(result.path, result.title)
    url = build_download_url(settings.public_base_url, token, result.path.name)
    await message.answer(
        f"{reason}\n\nФайл: {result.title}\nРазмер: {format_file_size(result.path)}\n"
        f"Ссылка будет доступна {settings.file_share_ttl_hours} ч.",
        reply_markup=direct_download_keyboard(url),
    )
    return True


async def send_or_share_result(message: Message, result) -> bool:
    if file_size_mb(result.path) > settings.telegram_upload_limit_mb:
        return await share_direct_download(
            message,
            result,
            f"Файл больше лимита отправки в Telegram ({settings.telegram_upload_limit_mb} MB), поэтому даю прямую ссылку.",
        )

    try:
        if result.kind == "video":
            await message.answer_video(FSInputFile(result.path), caption=result.title)
        elif result.kind == "gif":
            await message.answer_animation(FSInputFile(result.path), caption=result.title)
        elif result.kind == "audio":
            await message.answer_audio(FSInputFile(result.path), caption=result.title)
        else:
            await message.answer_document(FSInputFile(result.path), caption=result.title)
        return True
    except (TelegramBadRequest, TelegramNetworkError) as exc:
        text = str(exc)
        if "Request Entity Too Large" not in text and "too large" not in text.lower():
            raise
        return await share_direct_download(
            message,
            result,
            "Telegram отказался принять файл из-за размера, поэтому даю прямую ссылку.",
        )


async def answer_done_if_delivered(message: Message, delivered: bool) -> None:
    if delivered:
        await message.answer("Готово.")


def action_keyboard(is_playlist: bool = False) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(text="Видео", callback_data="mode:video"),
            InlineKeyboardButton(text="Аудио", callback_data="mode:audio"),
        ],
        [InlineKeyboardButton(text="Найти MP3 на странице", callback_data="mode:direct_audio")],
    ]
    if is_playlist:
        buttons.extend([
            [
                InlineKeyboardButton(text="Первые 3 MP3", callback_data="playlist_audio:3:192"),
                InlineKeyboardButton(text="Первые 5 MP3", callback_data="playlist_audio:5:192"),
            ],
            [InlineKeyboardButton(text="Первые 10 MP3", callback_data="playlist_audio:10:192")],
            [
                InlineKeyboardButton(text="Первые 3 видео 720p", callback_data="playlist_video:3:720"),
                InlineKeyboardButton(text="Первые 5 видео 480p", callback_data="playlist_video:5:480"),
            ],
        ])
    buttons.append([InlineKeyboardButton(text="Отмена", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def video_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Лучшее", callback_data="video_quality:best"),
            InlineKeyboardButton(text="1080p", callback_data="video_quality:1080"),
        ],
        [
            InlineKeyboardButton(text="720p", callback_data="video_quality:720"),
            InlineKeyboardButton(text="480p", callback_data="video_quality:480"),
        ],
        [InlineKeyboardButton(text="Отмена", callback_data="cancel")],
    ])


def audio_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Оригинал", callback_data="audio:original"),
            InlineKeyboardButton(text="MP3 320", callback_data="audio:320"),
        ],
        [
            InlineKeyboardButton(text="MP3 192", callback_data="audio:192"),
            InlineKeyboardButton(text="MP3 128", callback_data="audio:128"),
        ],
        [InlineKeyboardButton(text="Отмена", callback_data="cancel")],
    ])


def video_delivery_keyboard(quality: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Скачать полностью", callback_data=f"video_full:{quality}")],
        [InlineKeyboardButton(text="Обрезать фрагмент", callback_data=f"video_trim:{quality}")],
        [InlineKeyboardButton(text="Обрезать в GIF", callback_data=f"video_gif:{quality}")],
        [InlineKeyboardButton(text="Отмена", callback_data="cancel")],
    ])


@dp.message(Command("start", "help"))
async def start(message: Message) -> None:
    await message.answer(
        "Пришли ссылку на YouTube, TikTok, Instagram, VK, OK, SoundCloud или другой сайт. "
        "Я предложу скачать видео или аудио."
    )


@dp.message(Command("status"))
async def status(message: Message) -> None:
    await message.answer(jobs.describe(message.from_user.id))


@dp.message(Command("cancel"))
async def cancel_command(message: Message) -> None:
    forget_user_state(message.from_user.id)
    cancelled = jobs.cancel(message.from_user.id)
    await message.answer("Текущая задача будет остановлена." if cancelled else "Активных задач нет.")


@dp.message(F.text)
async def handle_text(message: Message) -> None:
    trim_state = pending_trim.get(message.from_user.id)
    if trim_state:
        await handle_trim_time(message, trim_state)
        return

    url = extract_first_url(message.text or "")
    if not url:
        await message.answer("Пришли ссылку, и я попробую достать из нее видео или аудио.")
        return

    status = await message.answer("Анализирую ссылку...")
    try:
        info = await downloader.analyze(url)
        pending_urls[message.from_user.id] = url
        playlist_note = f"\nПлейлист: {info.entry_count or 'неизвестно'} элементов. MVP скачивает первые элементы с лимитом." if info.is_playlist else ""
        await status.edit_text(
            f"Нашел: {info.title}\nДлительность: {format_time(info.duration)}{playlist_note}\n\nЧто скачать?",
            reply_markup=action_keyboard(info.is_playlist),
        )
    except Exception as exc:
        logging.exception("Analyze failed")
        await status.edit_text(f"Не смог разобрать ссылку: {exc}")


@dp.callback_query(F.data == "cancel")
async def cancel(callback: CallbackQuery) -> None:
    forget_user_state(callback.from_user.id)
    await callback.message.edit_text("Отменено.")
    await callback.answer()


@dp.callback_query(F.data == "mode:video")
async def choose_video(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Выбери качество видео:", reply_markup=video_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "mode:audio")
async def choose_audio(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Выбери качество аудио:", reply_markup=audio_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("video_quality:"))
async def choose_video_delivery(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text("Как скачать видео?", reply_markup=video_delivery_keyboard(quality))
    await callback.answer()


@dp.callback_query(F.data.startswith("video_trim:"))
async def ask_trim_start(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    pending_trim[callback.from_user.id] = {"url": url, "quality": quality, "step": "start"}
    await callback.message.edit_text("Введи начальное время фрагмента. Например: 1:05")
    await callback.answer()


@dp.callback_query(F.data.startswith("video_gif:"))
async def ask_gif_start(callback: CallbackQuery) -> None:
    quality = callback.data.split(":", 1)[1]
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    pending_trim[callback.from_user.id] = {"url": url, "quality": quality, "step": "start", "output": "gif"}
    await callback.message.edit_text(
        f"Введи начальное время GIF. Например: 1:05\n"
        f"Максимальная длина GIF: {settings.gif_max_seconds} сек."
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
        await message.answer("Теперь введи конечное время. Например: 1:25")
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
        status = await message.answer("Скачиваю фрагмент и создаю GIF...")
        await run_gif_download(message, status, message.from_user.id, url, quality, TrimRequest(start=start, end=value))
    else:
        status = await message.answer("Скачиваю и обрезаю видео...")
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
        files, title = await downloader.find_direct_audio(url)
        if not files:
            await callback.message.answer("Прямых MP3/M4A/OGG/WAV ссылок на странице не нашел.")
            return
        pending_direct_audio[callback.from_user.id] = files
        buttons = [
            [InlineKeyboardButton(text=f"{i + 1}. {item.title[:40]}", callback_data=f"direct:{i}")]
            for i, item in enumerate(files[:10])
        ]
        buttons.append([InlineKeyboardButton(text="Отмена", callback_data="cancel")])
        await callback.message.answer(
            f"Нашел аудиофайлы: {len(files)}\nСтраница: {title}\nВыбери файл:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
    except Exception as exc:
        logging.exception("Direct audio parse failed")
        await callback.message.answer(f"Не получилось разобрать страницу: {exc}")


@dp.callback_query(F.data.startswith("video_full:"))
async def download_video(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text("Скачиваю видео. Это может занять пару минут...")
    await callback.answer()
    await run_video_download(callback.message, callback.message, callback.from_user.id, url, quality)


async def run_video_download(
    message: Message,
    status_message: Message,
    user_id: int,
    url: str,
    quality: str,
    trim: TrimRequest | None = None,
) -> None:
    result = None
    status_task = None
    try:
        jobs.start(user_id, JobKind.VIDEO, f"видео {quality}")
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        result = await downloader.download_video(
            url,
            quality,
            trim=trim,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, "Отправляю файл...")
        await answer_done_if_delivered(message, await send_or_share_result(message, result))
    except DownloadCancelled:
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Video download failed")
        await message.answer(f"Не получилось скачать видео: {exc}")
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
) -> None:
    result = None
    status_task = None
    try:
        jobs.start(user_id, JobKind.GIF, f"GIF {quality}")
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        result = await downloader.download_gif(
            url,
            quality,
            trim=trim,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, "Отправляю GIF...")
        await answer_done_if_delivered(message, await send_or_share_result(message, result))
    except DownloadCancelled:
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("GIF download failed")
        await message.answer(f"Не получилось создать GIF: {exc}")
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("audio:"))
async def download_audio(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text("Скачиваю аудио. Это может занять пару минут...")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    status_task = None
    try:
        jobs.start(user_id, JobKind.AUDIO, f"аудио {quality}")
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_audio(
            url,
            quality,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "Отправляю файл...")
        await answer_done_if_delivered(callback.message, await send_or_share_result(callback.message, result))
    except DownloadCancelled:
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Audio download failed")
        await callback.message.answer(f"Не получилось скачать аудио: {exc}")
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
    await callback.message.edit_text("Скачиваю аудиофайл...")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    status_task = None
    try:
        jobs.start(user_id, JobKind.DIRECT_AUDIO, "аудиофайл")
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_direct_audio(
            item,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "Отправляю файл...")
        await answer_done_if_delivered(callback.message, await send_or_share_result(callback.message, result))
    except DownloadCancelled:
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Direct audio download failed")
        await callback.message.answer(f"Не получилось скачать файл: {exc}")
    finally:
        if result is not None:
            downloader.cleanup(result.path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


@dp.callback_query(F.data.startswith("playlist_audio:"))
async def download_playlist_audio(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    _, raw_limit, quality = callback.data.split(":", 2)
    limit = min(int(raw_limit), settings.max_playlist_items)
    await callback.message.edit_text(f"Скачиваю первые {limit} треков в MP3 {quality}...")
    await callback.answer()
    await run_playlist_download(callback.message, callback.message, callback.from_user.id, url, limit, quality, audio=True)


@dp.callback_query(F.data.startswith("playlist_video:"))
async def download_playlist_video(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    _, raw_limit, quality = callback.data.split(":", 2)
    limit = min(int(raw_limit), settings.max_playlist_items)
    await callback.message.edit_text(f"Скачиваю первые {limit} видео в {quality}p...")
    await callback.answer()
    await run_playlist_download(callback.message, callback.message, callback.from_user.id, url, limit, quality, audio=False)


async def run_playlist_download(
    message: Message,
    status_message: Message,
    user_id: int,
    url: str,
    limit: int,
    quality: str,
    audio: bool,
) -> None:
    results = []
    status_task = None
    kind = JobKind.PLAYLIST_AUDIO if audio else JobKind.PLAYLIST_VIDEO
    label = f"плейлист {'MP3' if audio else 'видео'} x{limit}"
    try:
        jobs.start(user_id, kind, label)
        status_task = asyncio.create_task(update_status_message(status_message, user_id))
        if audio:
            results = await downloader.download_playlist_audio(
                url,
                limit,
                quality,
                on_progress=lambda progress: jobs.update_progress(user_id, progress),
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        else:
            results = await downloader.download_playlist_video(
                url,
                limit,
                quality,
                on_progress=lambda progress: jobs.update_progress(user_id, progress),
                should_cancel=lambda: jobs.is_cancelled(user_id),
            )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await message.answer("Задача отменена.")
            return
        await finish_download_message(status_message, user_id, f"Отправляю файлов: {len(results)}...")
        delivered_count = 0
        for result in results:
            if await send_or_share_result(message, result):
                delivered_count += 1
        await answer_done_if_delivered(message, delivered_count > 0)
    except DownloadCancelled:
        await message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Playlist download failed")
        await message.answer(f"Не получилось скачать плейлист: {exc}")
    finally:
        if results:
            downloader.cleanup(results[0].path)
        jobs.finish(user_id)
        if status_task is not None:
            status_task.cancel()
            with suppress(asyncio.CancelledError):
                await status_task


async def main() -> None:
    cleanup_task = asyncio.create_task(cleanup_expired_loop(shared_files))
    file_server = None
    if settings.public_base_url:
        file_server = await start_file_share_server(settings.file_share_host, settings.file_share_port, shared_files)
        logging.info("Direct download server is listening on %s:%s", settings.file_share_host, settings.file_share_port)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot)
    finally:
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        if file_server is not None:
            await file_server.cleanup()
