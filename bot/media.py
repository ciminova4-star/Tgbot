"""Картинки отправляются файлом один раз, дальше по file_id — это в разы быстрее."""
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile

from bot.storage import db, save


async def answer_cached_photo(msg, path, **kwargs):
    stat = path.stat()
    key = f"{path.name}:{stat.st_size}:{int(stat.st_mtime)}"
    cache = db.setdefault("file_ids", {})
    if key in cache:
        try:
            return await msg.answer_photo(cache[key], **kwargs)
        except TelegramBadRequest:
            cache.pop(key, None)   # например, сменили токен бота
    sent = await msg.answer_photo(FSInputFile(path), **kwargs)
    if sent.photo:
        cache[key] = sent.photo[-1].file_id
        save()
    return sent
