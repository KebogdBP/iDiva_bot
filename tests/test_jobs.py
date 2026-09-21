import pytest

from app.jobs import JobKind, JobStatus, JobStore, ProgressSnapshot, download_started_text


def test_download_started_text_uses_progress_bar_and_notification() -> None:
    text = download_started_text("Начала загрузку видео", "🎬")

    assert text == (
        "🎬 Начала загрузку видео\n"
        "Скачивание: ▱▱▱▱▱ 0%\n"
        "Я сообщу, когда файл будет готов 🔔"
    )


def test_job_store_allows_one_running_job_per_user() -> None:
    jobs = JobStore()
    job = jobs.start(1, JobKind.AUDIO, "audio 192")

    assert job.status == JobStatus.RUNNING
    assert jobs.get(1) == job

    with pytest.raises(RuntimeError, match="активная загрузка"):
        jobs.start(1, JobKind.VIDEO, "video 720")


def test_job_store_limits_global_running_jobs() -> None:
    jobs = JobStore(max_concurrent_jobs=1)
    jobs.start(1, JobKind.AUDIO, "audio")

    with pytest.raises(RuntimeError, match="слишком много активных задач"):
        jobs.start(2, JobKind.VIDEO, "video")


def test_job_store_cancel_and_finish() -> None:
    jobs = JobStore()
    jobs.start(1, JobKind.AUDIO, "audio")

    assert jobs.cancel(1) is True
    assert jobs.get(1).status == JobStatus.CANCELLED

    jobs.finish(1)
    assert jobs.get(1) is None
    assert jobs.cancel(1) is False


def test_job_store_describe() -> None:
    jobs = JobStore()
    assert jobs.describe(1) == "Активных загрузок нет."

    jobs.start(1, JobKind.VIDEO, "video")
    description = jobs.describe(1)
    assert "📥 video" in description
    assert "▱▱▱▱▱ 0%" in description
    assert "Я сообщу, когда файл будет готов 🔔" in description


def test_job_store_progress_updates_description() -> None:
    jobs = JobStore()
    jobs.start(1, JobKind.VIDEO, "video")

    jobs.update_progress(1, ProgressSnapshot(stage="Скачивание", percent=42.5, speed="1.2 MB/s", eta="00:10"))

    description = jobs.describe(1)
    assert "Скачивание" in description
    assert "▰▰▱▱▱ 43%" in description
    assert "1.2 MB/s" in description
    assert "00:10" in description
    assert "Я сообщу, когда файл будет готов 🔔" in description
