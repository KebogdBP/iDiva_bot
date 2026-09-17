import shutil
import time
from pathlib import Path


def copy_local_bot_api_file(
    bot_token: str,
    telegram_file,
    destination: Path,
    root: Path = Path("/var/lib/telegram-bot-api"),
    max_age_seconds: int = 3600,
) -> bool:
    storage_dir = root / bot_token
    if not storage_dir.exists():
        return False

    file_size = getattr(telegram_file, "file_size", None)
    file_name = getattr(telegram_file, "file_name", "") or ""
    suffix = Path(file_name).suffix.lower()
    now = time.time()
    candidates = []
    for path in storage_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if now - stat.st_mtime > max_age_seconds:
            continue
        if file_size and stat.st_size != file_size:
            continue
        if suffix and path.suffix.lower() != suffix:
            continue
        candidates.append((stat.st_mtime, path))

    if not candidates and file_size:
        for path in storage_dir.rglob("*"):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size == file_size:
                candidates.append((stat.st_mtime, path))

    if not candidates:
        return False

    source = max(candidates, key=lambda item: item[0])[1]
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True
