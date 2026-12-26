import logging
import random
import re
import time

import asyncio

from bot.config import REPLY_COOLDOWN, AUTO_IDLE
from bot.ctx import Ctx
from bot.handlers.commands import in_sleep, _ai_allowed, _ai_use
from bot.lists_data import TROLLS_DEFAULT
from bot.services.external import ai_chat, ai_configured, AIError
from bot.storage import (
    owner_data, chat_data, flood, cooldown, active_games, save, mute_left,
)


async def handle_guess_and_text_games(c: Ctx):
    """Number guess, words, math — message input games."""
    g = active_games.get(c.key)
    if not g:
        return False
    text = (c.msg.text or "").strip()
    if not text:
        return False

    if g.get("type") == "guess":
        if not text.isdecimal() or len(text) > 3:
            return False
        n = int(text)
        number = g["n"]
        if n == number:
            active_games.pop(c.key, None)
            await c.send(f"🎉 Верно, это {n}!")
        else:
            await c.send("⬆️ Больше" if n < number else "⬇️ Меньше")
        return True

    if g.get("type") == "words":
        word = text.lower().strip()
        letter = g["letter"]
        if not word.startswith(letter):
            await c.send(f"Нужно на букву «{letter.upper()}»")
            return True
        if word in g["used"]:
            await c.send("Уже было")
            return True
        g["used"].add(word)
        last = word[-1]
        if last in "ьъы":
            last = word[-2] if len(word) > 1 else letter
        g["letter"] = last
        await c.send(f"Ок! Теперь на «{last.upper()}»")
        return True

    if g.get("type") == "math":
        if not re.fullmatch(r"-?\d+", text):
            return False
        if int(text) == g["ans"]:
            dt = time.time() - g.get("started", time.time())
            active_games.pop(c.key, None)
            await c.send(f"✅ Верно за {dt:.1f} с!")
        else:
            await c.send("Неверно, попробуй ещё")
        return True

    return False


# ---------- служебное ----------

_locks: dict = {}          # (owner, chat) -> asyncio.Lock — ответы в чате идут по очереди
_last_troll: dict = {}     # (owner, chat) -> последняя отправленная подколка
_groups: dict = {}         # (owner, chat, media_group_id) -> время (один ответ на альбом)
_ai_warned: dict = {}      # owner -> когда последний раз предупреждали об ошибке ИИ


def _lock(key) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


def _album_seen(c: Ctx, now: float) -> bool:
    """Альбом из 10 фото — это 10 сообщений; отвечаем на него один раз."""
    gid = c.msg.media_group_id
    if not gid:
        return False
    for k in [k for k, t in _groups.items() if now - t > 120]:
        _groups.pop(k, None)
    key = (*c.key, gid)
    if key in _groups:
        return True
    _groups[key] = now
    return False


def owner_offline(od, now: float) -> bool:
    """Владельца «нет в сети»: он давно ничего не писал в Telegram."""
    idle = od.get("auto_idle")
    idle = AUTO_IDLE if idle is None else idle
    return now - od.get("last_active", 0) >= idle


async def _notify_owner(c: Ctx, text: str):
    now = time.time()
    if now - _ai_warned.get(c.owner, 0) < 1800:
        return
    _ai_warned[c.owner] = now
    try:
        await c.bot.send_message(c.conn.user_chat_id, text)
    except Exception:
        logging.exception("notify owner")


async def _troll(c: Ctx, od, cd):
    """.troll: на КАЖДОЕ сообщение собеседника — фраза ТОЛЬКО из списка
    (стандартные + глобальные от админов). В одном чате фразы не повторяются,
    пока не пройдут все; после — цикл начинается заново. Без ИИ."""
    from bot.userdb import global_trolls
    pool = list(dict.fromkeys(TROLLS_DEFAULT + global_trolls() + od.get("trolls", [])))
    if not pool:
        cd.pop("troll", None)
        cd.pop("troll_used", None)
        save()
        return
    async with _lock(c.key):
        if cd.get("troll", 0) <= 0:
            return
        used = set(cd.get("troll_used") or [])
        choices = [p for p in pool if p not in used]
        if not choices:
            # все фразы уже были в этом чате — начинаем круг заново
            used = set()
            choices = list(pool)
        phrase = random.choice(choices)
        try:
            await c.send(phrase)
        except Exception:
            return  # не получилось отправить — счётчик не тратим
        used.add(phrase)
        cd["troll_used"] = list(used)
        _last_troll[c.key] = phrase
        cd["troll"] -= 1
        finished = cd["troll"] <= 0
        if finished:
            cd.pop("troll", None)
            cd.pop("troll_used", None)
        save()
    if finished:
        try:
            await c.bot.send_message(
                c.conn.user_chat_id, "😜 Подколки в одном из чатов закончились (счётчик дошёл до 0)."
            )
        except Exception:
            pass


async def incoming(c: Ctx):
    """Сообщение собеседника. Порядок (важен!):
    1) мут и фильтры  2) .troll  3) игры  4) слова-триггеры
    5) .auto (владельца нет в сети)  6) .afk / .sleep  7) ИИ (только при .ai on)
    Каждая ступень, сработав, завершает обработку — в следующую сообщение не проваливается.
    """
    od, cd, m = owner_data(c.owner), chat_data(c.owner, c.chat), c.msg
    if m.from_user and m.from_user.is_bot:
        return
    text = (m.text or m.caption or "").lower()
    now = time.time()
    flood[c.key].append(now)
    entities = (m.entities or []) + (m.caption_entities or [])

    # 1) Мут — самый приоритетный путь: сразу ставим запрос удаления в event loop
    # и не выполняем никаких дополнительных действий до отправки запроса в Telegram.
    if mute_left(cd, now):
        c.delete_now([m.message_id])
        return

    # Остальные фильтры также удаляются без ожидания ответа Telegram.
    if (
        any(w in text for w in cd.get("words", []))
        or cd.get("nolinks") and any(e.type in ("url", "text_link") for e in entities)
        or cd.get("nostickers") and m.sticker
        or cd.get("novoice") and m.voice
        or cd.get("antiflood") and len(flood[c.key]) == 6 and now - flood[c.key][0] < 10
    ):
        c.delete_now([m.message_id])
        return

    # 2) .troll — абсолютный приоритет: только готовые фразы, дальше НИЧЕГО не идёт
    if cd.get("troll", 0) > 0:
        if not _album_seen(c, now):
            await _troll(c, od, cd)
        return

    # 3) текстовые игры
    if await handle_guess_and_text_games(c):
        return

    # 4) слова-триггеры (.trigger слово | ответ)
    for word, answer in od["triggers"].items():
        if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
            if now - cooldown.get((c.key, word), 0) > 60:
                cooldown[(c.key, word)] = now
                await c.send(answer)
            return

    # 5) .auto — владельца нет в сети: отвечаем на КАЖДОЕ сообщение
    if od.get("auto_text") and owner_offline(od, now):
        if not _album_seen(c, now):
            async with _lock(c.key):
                await c.send(od["auto_text"])
        return

    # 6) .afk / .sleep — один ответ раз в REPLY_COOLDOWN на чат
    if od.get("afk") or in_sleep(od.get("sleep")):
        if now - cooldown.get(c.key, 0) > REPLY_COOLDOWN:
            cooldown[c.key] = now
            await c.send(od.get("afk") or "Я сплю, отвечу утром.")
        return

    # 7) ИИ — только если включён .ai on и подключён ключ
    if od.get("ai_on") and text and ai_configured() and _ai_allowed(od):
        if now - cooldown.get((c.key, "ai"), 0) > 15:
            cooldown[(c.key, "ai")] = now
            _ai_use(od)
            system = (
                "Ты отвечаешь в личной переписке от имени владельца аккаунта. "
                "Всегда начинай ответ с «🤖 Бот:». Кратко, по-русски."
            )
            if od.get("ai_style"):
                system += f" Стиль: {od['ai_style']}"
            try:
                ans = await ai_chat([{"role": "user", "content": m.text or ""}], system)
                await c.send(ans if ans.startswith("🤖") else "🤖 Бот: " + ans)
            except AIError as e:
                logging.warning("ai incoming: %s", e)
                await _notify_owner(c, f"⚠️ ИИ-ответчик не смог ответить: {e}")
            except Exception:
                logging.exception("ai incoming")
            save()
