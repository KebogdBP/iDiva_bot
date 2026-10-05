import shutil
from pathlib import Path


def copy_local_bot_api_path(
    telegram_path: str,
    destination: Path,
    root: Path = Path("/var/lib/telegram-bot-api"),
) -> bool:
    if not telegram_path:
        return False

    root = root.resolve()
    api_root = Path("/var/lib/telegram-bot-api")
    source_path = Path(telegram_path)
    if source_path.is_absolute():
        try:
            relative_path = source_path.relative_to(api_root)
        except ValueError:
            return False
    else:
        relative_path = source_path

    source = (root / relative_path).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        return False

    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True
