"""Автоматические бэкапы users.db, data.json и .env на устройство."""
from __future__ import annotations

import asyncio
import logging
import shutil
import sqlite3
import time
from pathlib import Path

from bot.config import DATA_PATH
from bot.storage import flush_data
from bot.userdb import flush_logs

log = logging.getLogger("backup")

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = DATA_PATH.with_name("users.db")
ENV_PATH = ROOT / ".env"
BACKUP_DIR = ROOT / "backups"
MAX_BACKUPS = 20  # сколько последних копий хранить
INTERVAL_SEC = 6 * 3600  # каждые 6 часов


def _stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def run_backup(reason: str = "auto") -> Path | None:
    """Скопировать критичные файлы в backups/<timestamp>/. Возвращает путь или None."""
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        dest = BACKUP_DIR / f"{_stamp()}_{reason}"
        dest.mkdir(parents=True, exist_ok=True)

        copied = []
        for src, name in (
            (DB_PATH, "users.db"),
            (DATA_PATH, "data.json"),
            (ENV_PATH, ".env"),
        ):
            if src.exists():
                if src == DB_PATH:
                    # обычное копирование теряет свежие записи из WAL
                    a, b = sqlite3.connect(src), sqlite3.connect(dest / name)
                    try:
                        a.backup(b)
                    finally:
                        a.close()
                        b.close()
                else:
                    shutil.copy2(src, dest / name)
                copied.append(name)

        # prune old
        dirs = sorted(
            [p for p in BACKUP_DIR.iterdir() if p.is_dir()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in dirs[MAX_BACKUPS:]:
            try:
                shutil.rmtree(old, ignore_errors=True)
            except Exception:
                pass

        log.info("Backup [%s] → %s (%s)", reason, dest, ", ".join(copied) or "empty")
        return dest
    except Exception:
        log.exception("Backup failed")
        return None


def list_backups(limit: int = 15) -> list[dict]:
    if not BACKUP_DIR.exists():
        return []
    items = []
    for p in sorted(BACKUP_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_dir():
            continue
        files = [f.name for f in p.iterdir() if f.is_file()]
        items.append({
            "name": p.name,
            "path": str(p),
            "mtime": p.stat().st_mtime,
            "files": files,
            "size": sum(f.stat().st_size for f in p.iterdir() if f.is_file()),
        })
        if len(items) >= limit:
            break
    return items


async def backup_loop():
    """Фоновая задача: бэкап при старте и далее по расписанию."""
    reason = "startup"
    while True:
        flush_logs()
        flush_data()
        await asyncio.to_thread(run_backup, reason)
        reason = "auto"
        await asyncio.sleep(INTERVAL_SEC)
