import asyncio
import logging
import random
import re
import secrets
import string
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram.types import BufferedInputFile

from bot.calc_util import calc
from bot.commands_registry import card, help_text, COMMANDS
from bot.config import SPAM_LIMIT, SPAM_PREMIUM_LIMIT, SPAM_DELAY, TROLL_LIMIT, TZ, AI_DAILY_LIMIT, AUTO_IDLE, REPLY_COOLDOWN
from bot.ctx import Ctx
from bot.keyboards import (
    mute_kb, stop_kb, off_kb, again_kb, rps_kb, ttt_kb, ttt_invite_kb,
    game_end_kb, blackjack_kb, quiz_kb, hangman_kb, truth_kb, either_kb,
    riddle_kb, poll_kb, reaction_kb, rps_invite_kb, rps_pvp_kb, ttt_symbol,
)
from bot.lists_data import (
    JOKES, FACTS, COMPLIMENTS, RIDDLES, QUIZ, CAPITALS,
    TRUTH, DARE, EITHER, NEVER, HANGMAN_WORDS,
)
from bot.storage import (
    owner_data, chat_data, save, duration, tasks, active_games, polls, db, cooldown,
    FOREVER, mute_left, mute_text, fmt_time,
)
from bot.services.external import (
    weather, wiki, rate, translate, ai_chat, make_qr, ai_configured, AIError,
)

CITIES = {
    "москва": "Europe/Moscow", "спб": "Europe/Moscow", "киев": "Europe/Kyiv",
    "минск": "Europe/Minsk", "амстердам": "Europe/Amsterdam", "лондон": "Europe/London",
    "берлин": "Europe/Berlin", "париж": "Europe/Paris", "нью-йорк": "America/New_York",
    "токио": "Asia/Tokyo", "дубай": "Asia/Dubai", "алматы": "Asia/Almaty",
    "ташкент": "Asia/Tashkent", "тбилиси": "Asia/Tbilisi", "ереван": "Asia/Yerevan",
}


def in_sleep(window):
    if not window:
        return False
    now, (a, b) = datetime.now(TZ).strftime("%H:%M"), window
    return a <= now < b if a < b else now >= a or now < b


def _ai_allowed(od) -> bool:
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    if od.get("ai_day") != day:
        od["ai_day"] = day
        od["ai_used_today"] = 0
    return od.get("ai_used_today", 0) < AI_DAILY_LIMIT


def _ai_use(od):
    od["ai_used_today"] = od.get("ai_used_today", 0) + 1


# ---------- games helpers ----------

def end_game(key):
    active_games.pop(key, None)


def new_ttt(vs_bot: bool = True, players: dict | None = None, names: dict | None = None):
    """players: {'X': user_id, 'O': user_id} for PvP; names: {'X': 'Name', 'O': 'Name'}."""
    return {
        "type": "ttt",
        "board": [""] * 9,
        "turn": "X",
        "vs_bot": vs_bot,
        "players": players or {},
        "names": names or {"X": "Ты", "O": "Бот"},
        "started": time.time(),
    }


def ttt_winner(board):
    lines = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
    for a, b, c in lines:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    if all(board):
        return "draw"
    return None


def ttt_bot_move(board):
    empties = [i for i, x in enumerate(board) if not x]
    if not empties:
        return None
    # try win / block
    for mark in ("O", "X"):
        for i in empties:
            board[i] = mark
            if ttt_winner(board) == mark:
                board[i] = ""
                return i
            board[i] = ""
    # prefer center, then corners
    for pref in (4, 0, 2, 6, 8, 1, 3, 5, 7):
        if pref in empties:
            return pref
    return random.choice(empties)


def ttt_board_text(board) -> str:
    """Pretty text representation of the board."""
    cells = [ttt_symbol(c) for c in board]
    return (
        f"{cells[0]} │ {cells[1]} │ {cells[2]}\n"
        f"───┼───┼───\n"
        f"{cells[3]} │ {cells[4]} │ {cells[5]}\n"
        f"───┼───┼───\n"
        f"{cells[6]} │ {cells[7]} │ {cells[8]}"
    )


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def ttt_status(g) -> str:
    names = g.get("names") or {}
    turn = g["turn"]
    turn_name = _esc(names.get(turn, turn))
    return (
        f"🎮 <b>Крестики-нолики</b>\n"
        f"Сейчас ходит: {ttt_symbol(turn)} <b>{turn_name}</b>"
    )


def bj_value(cards):
    total, aces = 0, 0
    for c in cards:
        if c in ("J", "Q", "K"):
            total += 10
        elif c == "A":
            aces += 1
            total += 11
        else:
            total += c
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def bj_deal():
    deck = [2, 3, 4, 5, 6, 7, 8, 9, 10, "J", "Q", "K", "A"] * 4
    random.shuffle(deck)
    return deck


def bj_str(cards):
    return " ".join(str(c) for c in cards)


# ---------- main command ----------

async def command(c: Ctx, name: str, arg: str):
    od, cd = owner_data(c.owner), chat_data(c.owner, c.chat)

    # ===== Чат =====
    if name == "mute":
        from bot.userdb import role
        premium = role(c.owner) != "обычный"
        if not premium and not arg:
            return await c.reply("🔒 Обычный ранг: максимум 30 минут. Премиум снимает ограничение.")
        if not arg:
            cd["mute"] = FOREVER
            return await c.reply(
                "🔇 <b>Мут навсегда</b>\n"
                "Сообщения собеседника удаляются мгновенно.\n"
                "Снять: .unmute или кнопка ниже.",
                reply_markup=mute_kb(),
            )
        sec = duration(arg, cap=10 * 365 * 86400)
        if not sec or (not premium and sec > 30 * 60):
            return await c.reply(
                "Обычный ранг: максимум 30 минут. Пример: .mute 30m"
                if not premium else
                "Не понял время. Примеры: .mute 30s / 5m / 2h / 1h30m"
            )
        cd["mute"] = time.time() + sec
        await c.reply(
            f"🔇 <b>Мут на {fmt_time(sec)}</b>\nСообщения удаляются мгновенно.",
            reply_markup=mute_kb(),
        )

    elif name in ("mutetime", "mutecheck"):
        left = mute_left(cd)
        if not left:
            return await c.reply("Мута нет")
        t = mute_text(cd)
        text = f"⏳ Осталось: {t}" if name == "mutetime" else f"🔇 Твои сообщения сейчас удаляются. Мут: {t}"
        await c.reply(text, reply_markup=mute_kb())

    elif name == "unmute":
        cd.pop("mute", None)
        await c.reply("🔊 Мут снят")

    elif name == "onmute":
        if arg.lower() in ("off", "0", "выкл"):
            cd["onmute"] = False
            return await c.reply("🛡 Антимут выключен. Сообщения снова уходят как обычно.")
        cd["onmute"] = True
        await c.reply(
            "🛡 <b>Антимут включён</b>\n"
            "Выключить: .onmute off"
        )

    elif name == "del":
        if not arg.isdecimal() or not 0 < int(arg) <= 100:
            return await c.reply("Пример: .del 10 (не больше 100)")
        from bot.storage import history
        h = history[c.key]
        ids = [h.pop()[0] for _ in range(min(int(arg), len(h)))]
        await c.delete(ids + [c.msg.message_id])

    elif name == "filter":
        words = cd.setdefault("words", [])
        if arg.lower() == "off":
            words.clear()
        elif arg:
            words.append(arg.lower())
        await c.reply(
            "Фильтр: " + (", ".join(words) or "пусто"),
            reply_markup=off_kb("filter_off") if words else None,
        )

    elif name in ("nolinks", "nostickers", "novoice", "antiflood"):
        cd[name] = not cd.get(name)
        await c.reply(
            f"{name}: {'вкл' if cd[name] else 'выкл'}",
            reply_markup=off_kb(f"{name}_off") if cd[name] else None,
        )

    elif name == "read":
        from bot.storage import history
        last = next((i for i, inc in reversed(history[c.key]) if inc), None)
        if last:
            try:
                await c.bot.read_business_message(
                    business_connection_id=c.conn.id, chat_id=c.chat, message_id=last
                )
            except Exception:
                logging.exception("read failed")
        await c.delete([c.msg.message_id])

    elif name == "stop":
        for t in list(tasks[c.key]):
            t.cancel()
        tasks[c.key].clear()
        end_game(c.key)
        await c.reply("⏹ Остановлено")

    elif name == "spam":
        n, _, text = arg.partition(" ")
        from bot.userdb import role
        limit = SPAM_PREMIUM_LIMIT if role(c.owner) != "обычный" else SPAM_LIMIT
        if not n.isdecimal() or not 0 < int(n) <= limit or not text:
            return await c.reply(f"Пример: .spam 5 привет (максимум {limit})")
        if tasks[c.key]:
            return await c.reply("Уже что-то выполняется, сначала .stop")
        # .spam намеренно не регистрируется в cancellable tasks:
        # после запуска его нельзя остановить кнопкой или командой .stop.
        await c.delete([c.msg.message_id])
        for _ in range(int(n)):
            await c.send(text)
            await asyncio.sleep(SPAM_DELAY)

    elif name == "troll":
        n = TROLL_LIMIT
        if arg:
            if not arg.isdecimal() or not 0 < int(arg) <= 5000:
                return await c.reply("Пример: .troll  или  .troll 50 (количество ответов, до 5000)")
            n = int(arg)
        cd["troll"] = n
        cd.pop("troll_used", None)  # новый цикл — фразы снова могут идти с начала
        await c.reply(
            f"😜 Подколки включены: {n} ответов. Выключить: .untroll",
            reply_markup=off_kb("untroll"),
        )

    elif name == "untroll":
        cd.pop("troll", None)
        cd.pop("troll_used", None)
        await c.reply("Подколки выключены")


    elif name == "afk":
        od["afk"] = arg or "Меня сейчас нет, отвечу позже."
        await c.reply(
            f"💤 AFK включён. Отвечу так (раз в {REPLY_COOLDOWN // 60} мин на чат):\n{od['afk']}",
            reply_markup=off_kb("back"),
        )

    elif name == "back":
        od["afk"] = None
        await c.reply("👋 AFK выключен")

    elif name == "sleep":
        if arg == "off":
            od["sleep"] = None
            return await c.reply("Ночной режим выключен")
        parts = arg.split() or ["23:00", "07:00"]
        if len(parts) != 2 or not all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", p) for p in parts):
            return await c.reply("Пример: .sleep 23:00 07:00")
        od["sleep"] = parts
        await c.reply(f"🌙 Ночной режим {parts[0]}–{parts[1]}", reply_markup=off_kb("sleep_off"))

    elif name == "auto":
        low = arg.lower()
        if low in ("off", "выкл", "0"):
            od["auto_text"] = None
            return await c.reply("🔕 .auto выключен")
        if not arg:
            if od.get("auto_text"):
                return await c.reply(
                    f"📨 .auto включён. Текст:\n{od['auto_text']}\n\nВыключить: .auto off",
                    reply_markup=off_kb("auto_off"),
                )
            return await c.reply("Пример: .auto Я не в сети, отвечу позже")
        if " | " in arg or low.startswith("off "):
            return await c.reply("Автоответы на слова теперь делаются командой .trigger слово | ответ")
        od["auto_text"] = arg[:1000]
        # Включаем немедленные автоответы по умолчанию. Раньше .auto
        # ждал 2 минуты тишины владельца, из-за чего создавалось впечатление,
        # что бот видит входящие сообщения, но ничего не отправляет.
        # Пользователь при желании может вернуть задержку командой .autoidle 5m.
        od["auto_idle"] = 0
        od["last_active"] = time.time()
        await c.reply(
            f"📨 .auto включён — отвечаю на каждое входящее сообщение сразу:\n{od['auto_text']}\n\n"
            "Задержка: .autoidle 5m. Выключить: .auto off",
            reply_markup=off_kb("auto_off"),
        )

    elif name == "autoidle":
        if not arg:
            idle = od.get("auto_idle")
            idle = AUTO_IDLE if idle is None else idle
            return await c.reply(
                f"Для .auto «нет в сети» = ты ничего не писал {fmt_time(idle) if idle else 'ноль секунд (всегда)'}.\n"
                "Изменить: .autoidle 10m  (0 — отвечать всегда)"
            )
        if arg == "0":
            od["auto_idle"] = 0
            return await c.reply("Теперь .auto отвечает всегда, пока включён")
        sec = duration(arg, cap=86400)
        if not sec:
            return await c.reply("Пример: .autoidle 5m")
        od["auto_idle"] = sec
        await c.reply(f"Хорошо: «нет в сети» = молчу {fmt_time(sec)}")

    elif name == "trigger":
        if arg.lower().startswith("off "):
            ok = od["triggers"].pop(arg[4:].strip().lower(), None)
            return await c.reply("Удалено" if ok else "Такого слова нет")
        word, _, answer = (x.strip() for x in arg.partition("|"))
        if not word or not answer:
            return await c.reply("Пример: .trigger цена | Напишу вечером\nУдалить: .trigger off цена")
        od["triggers"][word.lower()] = answer
        await c.reply("Триггер сохранён")

    elif name == "autolist":
        lines = []
        if od.get("auto_text"):
            lines.append(f"📨 .auto: {od['auto_text']}")
        if od.get("afk"):
            lines.append(f"💤 .afk: {od['afk']}")
        lines += [f"🔑 {k} → {v}" for k, v in od["triggers"].items()]
        await c.reply("\n".join(lines) or "Список пуст")

    elif name == "ai":
        if arg.lower() in ("on", "вкл", "1"):
            if not ai_configured():
                return await c.reply(
                    "ИИ не подключён: добавь AI_API_KEY в .env и перезапусти бота. "
                    "Пока ключа нет, .ai on не включается."
                )
            od["ai_on"] = True
            await c.reply(
                "🤖 ИИ-ответчик включён. Переписка уходит внешнему сервису. "
                "Ответы помечаются как от бота.",
                reply_markup=off_kb("ai_off"),
            )
        elif arg.lower() in ("off", "выкл", "0"):
            od["ai_on"] = False
            await c.reply("ИИ-ответчик выключен")
        else:
            state = "вкл" if od.get("ai_on") else "выкл"
            key = "ключ подключён" if ai_configured() else "ключа нет"
            await c.reply(f"ИИ сейчас: {state} ({key}). .ai on / .ai off")

    elif name == "style":
        od["ai_style"] = arg
        await c.reply("Стиль сохранён" if arg else "Стиль сброшен")

    elif name in ("ask", "fix", "short"):
        text = arg
        if not text and c.msg.reply_to_message:
            text = c.msg.reply_to_message.text or c.msg.reply_to_message.caption or ""
        if not text:
            return await c.reply(f"Пример: .{name} текст (или ответом на сообщение)")
        if not ai_configured():
            return await c.reply("ИИ не подключён: добавь AI_API_KEY в .env и перезапусти бота.")
        if not _ai_allowed(od):
            return await c.reply("Дневной лимит ИИ исчерпан")
        system = "Ты полезный ассистент. Отвечай по-русски, кратко."
        if name == "fix":
            system = "Исправь ошибки в тексте. Верни только исправленный текст."
        elif name == "short":
            system = "Кратко перескажи текст по-русски, 2–4 предложения."
        if od.get("ai_style"):
            system += f" Стиль: {od['ai_style']}"
        _ai_use(od)
        await c.reply("⏳ Думаю...")
        try:
            ans = await ai_chat([{"role": "user", "content": text}], system)
            await c.send(f"🤖 {ans}")
        except AIError as e:
            await c.send(f"⚠️ {e}")
        except Exception:
            logging.exception("ai")
            await c.send("Ошибка ИИ")

    elif name == "stt":
        await c.reply("STT пока не подключён (нужна локальная модель или API).")

    # ===== Игры =====
    elif name == "coin":
        await c.reply("🪙 " + random.choice(["Орёл", "Решка"]), reply_markup=again_kb("coin"))

    elif name == "dice":
        await c.reply(f"🎲 Выпало: {random.randint(1, 6)}", reply_markup=again_kb("dice"))

    elif name == "8ball":
        await c.reply(
            f"{arg}\n🎱 " + random.choice(
                ["Да", "Нет", "Скорее да", "Скорее нет", "Спроси позже", "Без сомнений"]
            ),
            reply_markup=again_kb("8ball"),
        )

    elif name == "rps":
        arg_l = (arg or "").strip().lower()
        if arg_l in ("bot", "бот", "ai"):
            active_games[c.key] = {"type": "rps"}
            await c.reply(
                "✊ Камень · ✌️ Ножницы · ✋ Бумага\nВыбирай — играешь против бота:",
                reply_markup=rps_kb(),
            )
        else:
            # PvP invite
            active_games[c.key] = {
                "type": "rps_invite",
                "from": c.owner,
                "at": time.time(),
            }
            await c.reply(
                "✊✌️✋ <b>Камень-ножницы-бумага</b>\n\n"
                "Приглашение отправлено! Собеседник может принять или проигнорировать.\n"
                "Игра начнётся только после нажатия «Принять».",
                reply_markup=rps_invite_kb(),
            )

    elif name == "guess":
        active_games[c.key] = {"type": "guess", "n": random.randint(1, 100)}
        await c.reply(
            "🔢 Я загадал число от <b>1</b> до <b>100</b>.\nПиши варианты — подскажу «больше» или «меньше»!",
            reply_markup=game_end_kb(),
        )

    elif name == "ttt":
        arg_l = (arg or "").strip().lower()
        if arg_l in ("bot", "бот", "ai"):
            g = new_ttt(vs_bot=True)
            active_games[c.key] = g
            await c.reply(
                "🎮 <b>Крестики-нолики</b> против бота\nТы — ❌, бот — ⭕\nХоди первым:",
                reply_markup=ttt_kb(g["board"]),
            )
        else:
            # PvP invite — default
            active_games[c.key] = {
                "type": "ttt_invite",
                "from": c.owner,
                "at": time.time(),
            }
            await c.reply(
                "🎮 <b>Крестики-нолики</b>\n\n"
                "Приглашение в игру! Собеседник может нажать «Принять» или проигнорировать.\n"
                "Кто ходит первым — выбирается случайно (50/50).\n"
                "Игра начнётся только после принятия.",
                reply_markup=ttt_invite_kb(),
            )

    elif name == "slots":
        symbols = ["🍒", "🍋", "🔔", "⭐", "7️⃣"]
        a, b, c_ = random.choice(symbols), random.choice(symbols), random.choice(symbols)
        win = a == b == c_
        text = f"🎰 {a} {b} {c_}\n" + ("🎉 Джекпот!" if win else "Почти...")
        await c.reply(text, reply_markup=again_kb("slots"))

    elif name == "blackjack":
        deck = bj_deal()
        player = [deck.pop(), deck.pop()]
        dealer = [deck.pop(), deck.pop()]
        active_games[c.key] = {
            "type": "bj", "deck": deck, "player": player, "dealer": dealer,
        }
        pv = bj_value(player)
        text = f"🃏 Ты: {bj_str(player)} ({pv})\nДилер: {dealer[0]} ?"
        if pv == 21:
            text += "\nБлэкджек!"
            end_game(c.key)
            await c.reply(text)
        else:
            await c.reply(text, reply_markup=blackjack_kb())

    elif name == "quiz":
        q, opts, ans = random.choice(QUIZ)
        active_games[c.key] = {"type": "quiz", "ans": ans, "opts": opts}
        await c.reply(f"❓ {q}", reply_markup=quiz_kb(opts))

    elif name == "hangman":
        word = random.choice(HANGMAN_WORDS)
        active_games[c.key] = {
            "type": "hm", "word": word, "open": set(), "used": set(), "lives": 6,
        }
        masked = " ".join("_" for _ in word)
        await c.reply(f"Виселица ({len(word)} букв)\n{masked}\nЖизни: 6", reply_markup=hangman_kb(set()))

    elif name == "riddle":
        q, a = random.choice(RIDDLES)
        active_games[c.key] = {"type": "riddle", "answer": a}
        await c.reply(f"🧩 {q}", reply_markup=riddle_kb())

    elif name == "truth":
        active_games[c.key] = {"type": "truth"}
        await c.reply("Правда или действие?", reply_markup=truth_kb())

    elif name == "either":
        a, b = random.choice(EITHER)
        active_games[c.key] = {"type": "either"}
        await c.reply("Что выберешь?", reply_markup=either_kb(a, b))

    elif name == "never":
        await c.reply("🚫 " + random.choice(NEVER), reply_markup=again_kb("never"))

    elif name == "capital":
        country, capital = random.choice(CAPITALS)
        opts = [capital]
        while len(opts) < 4:
            cnd = random.choice(CAPITALS)[1]
            if cnd not in opts:
                opts.append(cnd)
        random.shuffle(opts)
        active_games[c.key] = {"type": "quiz", "ans": opts.index(capital), "opts": opts}
        await c.reply(f"🏛 Столица страны: {country}?", reply_markup=quiz_kb(opts))

    elif name == "words":
        letter = random.choice("абвгдежзиклмнопрстуфхцчшщэюя")
        active_games[c.key] = {"type": "words", "letter": letter, "used": set()}
        await c.reply(
            f"Слова на букву «{letter.upper()}». Пиши слово!",
            reply_markup=game_end_kb(),
        )

    elif name == "math":
        a, b = random.randint(2, 20), random.randint(2, 20)
        op = random.choice(["+", "-", "*"])
        expr = f"{a} {op} {b}"
        ans = eval(expr)  # safe: only ints and +-*
        active_games[c.key] = {"type": "math", "ans": ans, "started": time.time()}
        await c.reply(f"🧮 Сколько будет {expr}?", reply_markup=game_end_kb())

    elif name == "reaction":
        active_games[c.key] = {"type": "reaction_wait"}
        await c.reply("Жди кнопку...")
        await asyncio.sleep(random.uniform(1.5, 4.0))
        if active_games.get(c.key, {}).get("type") != "reaction_wait":
            return
        active_games[c.key] = {"type": "reaction", "at": time.time()}
        await c.send("Жми!", reply_markup=reaction_kb())

    # ===== Развлечения =====
    elif name in ("type", "love", "load"):
        if name == "type":
            text = arg[:60]
            if not text:
                return await c.reply("Пример: .type привет")
            frames = [text[:i] + "▌" for i in range(1, len(text))] + [text]
        elif name == "love":
            frames = ["❤️", "🧡💛", "💚💙💜", "💖💖💖💖", "❤️ С любовью ❤️"]
        else:
            frames = [f"[{'█' * i}{'░' * (10 - i)}] {i * 10}%" for i in range(0, 11, 2)] + ["✅ Готово"]
        if tasks[c.key]:
            return await c.reply("Уже что-то выполняется, .stop")
        tasks[c.key].add(asyncio.current_task())
        try:
            for i, f in enumerate(frames):
                await c.edit(f, reply_markup=stop_kb("stop") if i == 0 else None)
                await asyncio.sleep(0.55)
        except asyncio.CancelledError:
            await c.send("⏹ Остановлено")

    elif name == "reverse":
        await c.reply(arg[::-1] or "Пример: .reverse привет")

    elif name == "mock":
        await c.reply(
            "".join(ch.upper() if i % 2 else ch.lower() for i, ch in enumerate(arg))
            or "Пример: .mock привет"
        )

    elif name == "ship":
        await c.reply(f"💘 Совместимость: {random.randint(0, 100)}% (шутка)", reply_markup=again_kb("ship"))

    elif name == "ascii":
        if not arg:
            return await c.reply("Пример: .ascii hi")
        try:
            import pyfiglet
            art = await asyncio.to_thread(pyfiglet.figlet_format, arg[:20], font="standard")
            if len(art) > 4000:
                art = art[:4000]
            await c.reply(f"<pre>{art}</pre>" if False else art)  # plain
        except Exception:
            await c.reply("Не удалось сделать ASCII (проверь pyfiglet)")

    elif name == "joke":
        await c.reply("😄 " + random.choice(JOKES), reply_markup=again_kb("joke"))

    elif name == "fact":
        await c.reply("ℹ️ " + random.choice(FACTS), reply_markup=again_kb("fact"))

    elif name == "compliment":
        await c.reply("💖 " + random.choice(COMPLIMENTS), reply_markup=again_kb("compliment"))

    # ===== Полезное =====
    elif name == "help":
        if arg and arg.lower() in COMMANDS:
            await c.reply(card(arg.lower()))
        else:
            await c.reply(help_text())

    elif name == "calc":
        try:
            await c.reply(f"{arg} = {calc(arg)}")
        except Exception:
            await c.reply("Не могу посчитать")

    elif name in ("remind", "timer"):
        t, _, text = arg.partition(" ")
        sec = duration(t)
        if not sec:
            return await c.reply(f"Пример: .{name} 30m текст")
        db["reminders"].append({
            "at": time.time() + sec,
            "conn": c.conn.id,
            "chat": c.chat,
            "owner": c.owner,
            "private": name == "remind",
            "text": text or ("Напоминание" if name == "remind" else "Время вышло!"),
        })
        await c.reply(f"⏰ Поставил на {t}")

    elif name == "time":
        zone = CITIES.get(arg.lower(), arg)
        try:
            now = datetime.now(ZoneInfo(zone) if zone else TZ)
            await c.reply(f"🕒 {arg or 'Сейчас'}: {now:%H:%M, %d.%m}")
        except Exception:
            await c.reply("Не знаю такой город. Можно так: .time Asia/Seoul")

    elif name in ("note", "todo"):
        items = od["notes" if name == "note" else "todo"]
        if arg.startswith("del ") and arg[4:].isdecimal() and 0 < int(arg[4:]) <= len(items):
            items.pop(int(arg[4:]) - 1)
            await c.reply("Удалено")
            return
        if arg:
            items.append(arg)
            await c.reply("Сохранено")
            return
        text = "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1)) or "Пусто"
        await c.bot.send_message(c.conn.user_chat_id, f"{'Заметки' if name == 'note' else 'Дела'}:\n{text}"[:4096])
        await c.delete([c.msg.message_id])

    elif name == "random":
        options = [x.strip() for x in arg.split(",") if x.strip()]
        if not options:
            return await c.reply("Пример: .random пицца, суши")
        await c.reply("🎯 " + random.choice(options), reply_markup=again_kb("random"))

    elif name == "pass":
        await c.reply("Пароли только в личке с ботом (/pass)")

    elif name == "tr":
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            return await c.reply("Пример: .tr en привет")
        try:
            await c.reply(await translate(parts[0], parts[1]))
        except Exception as e:
            logging.exception("tr")
            await c.reply(f"Ошибка перевода: {e}")

    elif name == "weather":
        try:
            await c.reply(await weather(arg))
        except Exception as e:
            logging.exception("weather")
            await c.reply(f"Не удалось получить погоду: {e}")

    elif name == "rate":
        try:
            await c.reply(await rate(arg or "usd"))
        except Exception as e:
            logging.exception("rate")
            await c.reply(f"Ошибка курса: {e}")

    elif name == "wiki":
        try:
            await c.reply(await wiki(arg))
        except Exception as e:
            logging.exception("wiki")
            await c.reply(f"Ошибка вики: {e}")

    elif name == "poll":
        parts = [p.strip() for p in arg.split("|") if p.strip()]
        if len(parts) < 3:
            return await c.reply("Пример: .poll Вопрос | вариант1 | вариант2")
        question, options = parts[0], parts[1:6]
        pid = secrets.token_hex(4)
        polls[pid] = {"q": question, "opts": options, "votes": {}, "owner": c.owner, "chat": c.chat}
        await c.reply(f"📊 {question}", reply_markup=poll_kb(pid, options))

    elif name == "qr":
        if not arg:
            return await c.reply("Пример: .qr https://example.com")
        try:
            data = await asyncio.to_thread(make_qr, arg)
            await c.bot.send_photo(
                c.chat,
                BufferedInputFile(data, filename="qr.png"),
                business_connection_id=c.conn.id,
            )
            await c.delete([c.msg.message_id])
        except Exception as e:
            logging.exception("qr")
            await c.reply(f"Ошибка QR: {e}")

    elif name == "settings":
        lines = [
            f"AFK: {'да' if od.get('afk') else 'нет'}",
            f"Сон: {od.get('sleep') or 'выкл'}",
            f"ИИ: {'вкл' if od.get('ai_on') else 'выкл'}",
            f".auto: {'вкл' if od.get('auto_text') else 'выкл'}",
            f"Триггеров: {len(od.get('triggers') or {})}",
            f"Мут в чате: {mute_text(cd) if mute_left(cd) else 'нет'}",
            f"Антимут: {'вкл' if cd.get('onmute') else 'выкл'}",
            f"Подколки: {('осталось ' + str(cd['troll'])) if cd.get('troll') else 'выкл'}",
        ]
        await c.reply("⚙️ " + "\n".join(lines))

    else:
        await c.reply(f"Неизвестная команда .{name}. .help")
