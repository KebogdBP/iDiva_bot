import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import get_settings
from .downloader import DownloadCancelled, Downloader, extract_first_url, format_time
from .jobs import JobKind, JobStatus, JobStore
from .telegram_session import IPv4AiohttpSession


logging.basicConfig(level=logging.INFO)
settings = get_settings()
bot = Bot(settings.telegram_bot_token, session=IPv4AiohttpSession())
dp = Dispatcher()
downloader = Downloader(settings.download_dir, settings.max_file_mb)
jobs = JobStore()
pending_urls: dict[int, str] = {}
pending_direct_audio: dict[int, list] = {}


def forget_user_state(user_id: int) -> None:
    pending_urls.pop(user_id, None)
    pending_direct_audio.pop(user_id, None)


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


def action_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Видео", callback_data="mode:video"),
            InlineKeyboardButton(text="Аудио", callback_data="mode:audio"),
        ],
        [InlineKeyboardButton(text="Найти MP3 на странице", callback_data="mode:direct_audio")],
        [InlineKeyboardButton(text="Отмена", callback_data="cancel")],
    ])


def video_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Лучшее", callback_data="video:best"),
            InlineKeyboardButton(text="1080p", callback_data="video:1080"),
        ],
        [
            InlineKeyboardButton(text="720p", callback_data="video:720"),
            InlineKeyboardButton(text="480p", callback_data="video:480"),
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
    url = extract_first_url(message.text or "")
    if not url:
        await message.answer("Пришли ссылку, и я попробую достать из нее видео или аудио.")
        return

    status = await message.answer("Анализирую ссылку...")
    try:
        info = await downloader.analyze(url)
        pending_urls[message.from_user.id] = url
        playlist_note = "\nПлейлисты в этой MVP-версии пока скачиваем как одиночную ссылку." if info.is_playlist else ""
        await status.edit_text(
            f"Нашел: {info.title}\nДлительность: {format_time(info.duration)}{playlist_note}\n\nЧто скачать?",
            reply_markup=action_keyboard(),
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


@dp.callback_query(F.data.startswith("video:"))
async def download_video(callback: CallbackQuery) -> None:
    url = pending_urls.get(callback.from_user.id)
    if not url:
        await callback.message.edit_text("Ссылка потерялась. Пришли ее еще раз.")
        await callback.answer()
        return
    quality = callback.data.split(":", 1)[1]
    await callback.message.edit_text("Скачиваю видео. Это может занять пару минут...")
    await callback.answer()
    result = None
    user_id = callback.from_user.id
    status_task = None
    try:
        jobs.start(user_id, JobKind.VIDEO, f"видео {quality}")
        status_task = asyncio.create_task(update_status_message(callback.message, user_id))
        result = await downloader.download_video(
            url,
            quality,
            on_progress=lambda progress: jobs.update_progress(user_id, progress),
            should_cancel=lambda: jobs.is_cancelled(user_id),
        )
        if jobs.get(user_id) and jobs.get(user_id).status == JobStatus.CANCELLED:
            await callback.message.answer("Задача отменена.")
            return
        await finish_download_message(callback.message, user_id, "Отправляю файл...")
        await callback.message.answer_video(FSInputFile(result.path), caption=result.title)
        await callback.message.answer("Готово.")
    except DownloadCancelled:
        await callback.message.answer("Задача отменена.")
    except Exception as exc:
        logging.exception("Video download failed")
        await callback.message.answer(f"Не получилось скачать видео: {exc}")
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
        await callback.message.answer_audio(FSInputFile(result.path), caption=result.title)
        await callback.message.answer("Готово.")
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
        await callback.message.answer_audio(FSInputFile(result.path), caption=result.title)
        await callback.message.answer("Готово.")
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


async def main() -> None:
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)
