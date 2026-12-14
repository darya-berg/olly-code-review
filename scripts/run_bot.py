from __future__ import annotations

import fcntl
import os
import signal
from contextlib import contextmanager
from typing import Iterator, TextIO

from olly.bot import build_application
from olly.config import BASE_DIR, load_settings
from olly.db import Database


def main() -> None:
    settings = load_settings()
    if not settings.bot_token:
        raise RuntimeError("OLLY_BOT_TOKEN is missing. Add it to .env before running the bot.")

    with _exclusive_bot_lock():
        db = Database(settings.db_path)
        db.init()

        application = build_application(settings.bot_token, db)
        application.run_polling(stop_signals=(signal.SIGINT, signal.SIGTERM))


@contextmanager
def _exclusive_bot_lock() -> Iterator[TextIO]:
    lock_dir = BASE_DIR / "data" / "logs"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = (lock_dir / "bot.lock").open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another Olly bot process is already running for this checkout.") from exc
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(f"{os.getpid()}\n")
        lock_file.flush()
        yield lock_file
    finally:
        lock_file.close()


if __name__ == "__main__":
    main()
