from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from threading import Lock


class JobKind(StrEnum):
    VIDEO = "video"
    GIF = "gif"
    AUDIO = "audio"
    DIRECT_AUDIO = "direct_audio"
    PLAYLIST_VIDEO = "playlist_video"
    PLAYLIST_AUDIO = "playlist_audio"
    DOCUMENT = "document"


class JobStatus(StrEnum):
    RUNNING = "running"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class ProgressSnapshot:
    stage: str
    percent: float | None = None
    speed: str | None = None
    eta: str | None = None


@dataclass
class UserJob:
    user_id: int
    kind: JobKind
    label: str
    status: JobStatus
    created_at: datetime
    progress: ProgressSnapshot


class JobStore:
    def __init__(self, max_concurrent_jobs: int | None = None) -> None:
        self._jobs: dict[int, UserJob] = {}
        self.max_concurrent_jobs = max_concurrent_jobs
        self._lock = Lock()

    def start(self, user_id: int, kind: JobKind, label: str) -> UserJob:
        with self._lock:
            existing = self._jobs.get(user_id)
            if existing and existing.status == JobStatus.RUNNING:
                raise RuntimeError("У тебя уже есть активная загрузка. Дождись завершения или отправь /cancel.")
            running_jobs = sum(1 for job in self._jobs.values() if job.status == JobStatus.RUNNING)
            if self.max_concurrent_jobs is not None and running_jobs >= self.max_concurrent_jobs:
                raise RuntimeError("Сейчас слишком много активных задач. Попробуй еще раз чуть позже.")
            job = UserJob(
                user_id=user_id,
                kind=kind,
                label=label,
                status=JobStatus.RUNNING,
                created_at=datetime.now(UTC),
                progress=ProgressSnapshot(stage="Скачивание", percent=0),
            )
            self._jobs[user_id] = job
            return job

    def get(self, user_id: int) -> UserJob | None:
        with self._lock:
            return self._jobs.get(user_id)

    def cancel(self, user_id: int) -> bool:
        with self._lock:
            job = self._jobs.get(user_id)
            if not job:
                return False
            job.status = JobStatus.CANCELLED
            job.progress = ProgressSnapshot(stage="Отмена")
            return True

    def is_cancelled(self, user_id: int) -> bool:
        with self._lock:
            job = self._jobs.get(user_id)
            return bool(job and job.status == JobStatus.CANCELLED)

    def update_progress(self, user_id: int, progress: ProgressSnapshot) -> None:
        with self._lock:
            job = self._jobs.get(user_id)
            if job and job.status == JobStatus.RUNNING:
                job.progress = progress

    def finish(self, user_id: int) -> None:
        with self._lock:
            self._jobs.pop(user_id, None)

    def describe(self, user_id: int) -> str:
        job = self.get(user_id)
        if not job:
            return "Активных загрузок нет."
        age_seconds = int((datetime.now(UTC) - job.created_at).total_seconds())
        minutes, seconds = divmod(max(age_seconds, 0), 60)
        lines = [f"Задача: {job.label}", f"Стадия: {job.progress.stage}"]
        if job.progress.percent is not None:
            lines.append(f"{progress_bar(job.progress.percent)} {display_percent(job.progress.percent)}%")
        if job.progress.speed:
            lines.append(f"Скорость: {job.progress.speed}")
        if job.progress.eta:
            lines.append(f"Осталось: {job.progress.eta}")
        lines.append(f"В работе: {minutes:02d}:{seconds:02d}")
        if job.progress.percent is None:
            return "\n".join(lines)

        summary_parts = [f"{job.progress.stage}: {display_percent(job.progress.percent)}%"]
        if job.progress.speed:
            summary_parts.append(job.progress.speed)
        if job.progress.eta:
            summary_parts.append(f"осталось {job.progress.eta}")
        return "\n".join(lines + [" · ".join(summary_parts)])


def progress_bar(percent: float, width: int = 5) -> str:
    bounded = max(0, min(100, percent))
    filled = min(width, int(bounded / 100 * width))
    if bounded > 0 and filled == 0:
        filled = 1
    return "▰" * filled + "▱" * (width - filled)


def display_percent(percent: float) -> int:
    return int(max(0, min(100, percent)) + 0.5)
