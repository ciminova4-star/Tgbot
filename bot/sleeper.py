"""Раз в минуту освобождает память, занятую спящими пользователями (см. activity.py)."""
import asyncio
import logging
import time

from bot import activity, sponsors, userdb
from bot.config import REPLY_COOLDOWN
from bot.handlers import incoming
from bot.storage import cooldown, flood, history


def sweep():
    now = time.time()
    for uid in list(userdb._users):
        if activity.is_sleeping(uid):
            userdb.forget_user(uid)
    for key, items in list(history.items()):
        if activity.is_sleeping(key[0]):
            while len(items) > 100:       # .del берёт не больше 100
                items.popleft()
    for key, times in list(flood.items()):
        if not times or now - times[-1] > 10:
            del flood[key]
    for key, ts in list(cooldown.items()):
        if now - ts > REPLY_COOLDOWN:
            del cooldown[key]
    for key, lock in list(incoming._locks.items()):
        if activity.is_sleeping(key[0]) and not lock.locked():
            del incoming._locks[key]
    sponsors.drop_expired(now)


async def sleeper_loop():
    while True:
        await asyncio.sleep(60)
        try:
            sweep()
        except Exception:
            logging.exception("sleeper")
