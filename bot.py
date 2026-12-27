"""
Telegram Business / Secretary Mode бот для личных чатов.
Команды с точки от имени владельца.
"""
import asyncio
import logging
import re
import time

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import BusinessConnection, Message, CallbackQuery, PreCheckoutQuery

from bot.config import BOT_TOKEN, OWNER_ID, PUBLIC_MODE, is_allowed, PROXY
from bot.ctx import Ctx
from bot.storage import (
    connections, history, tasks, save, db, active_games, owner_data, touch,
    remember_connection, bot_info, chat_data, flush_loop, flush_data,
)
from bot.handlers.commands import command
from bot.handlers.incoming import incoming, handle_guess_and_text_games
from bot.handlers.callbacks import handle_callback
from bot.handlers.private import on_private, setup_commands, PENDING, _user_card, _user_admin_kb
from bot import activity
from bot.services.external import close_http
from bot.sleeper import sleeper_loop
from bot.sponsors import is_subscribed
from bot.userdb import (
    init_db, upsert_user, set_connection, role, is_blocked, get_user, set_role,
    save_business_message, save_private_message, flush_logs,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

dp = Dispatcher()


class ResilientAiohttpSession(AiohttpSession):
    """Короткие повторы временных сетевых сбоев Telegram API.

    Длинный backoff 1+2+4+8+12 секунд добавлял до 27 секунд ожидания
    поверх сетевого таймаута и делал обычные ответы похожими на зависание.
    Повторяем максимум дважды с короткой паузой; стабильность при длительном
    отключении сети обеспечивается следующим polling/update, а не ожиданием
    десятков секунд внутри каждого действия.
    """

    async def make_request(self, bot, method, timeout=None):
        delays = (0.25, 0.75)  # максимум 1 секунда искусственной задержки
        for attempt in range(len(delays) + 1):
            try:
                return await super().make_request(bot, method, timeout=timeout)
            except TelegramNetworkError:
                if attempt >= len(delays):
                    log.exception(
                        "Telegram API request failed after %s attempts (%s)",
                        len(delays) + 1, type(method).__name__,
                    )
                    raise
                delay = delays[attempt]
                log.warning(
                    "Temporary Telegram API network failure during %s; "
                    "retry %s/%s in %.2fs",
                    type(method).__name__, attempt + 1, len(delays), delay,
                )
                await asyncio.sleep(delay)
            except Exception as e:
                # Сохраняем повторы для низкоуровневых сетевых ошибок,
                # но не повторяем ошибки Telegram (например, неверные параметры).
                name = type(e).__name__
                if "Timeout" not in name and "Connection" not in name and "Client" not in name and "OSError" not in name:
                    raise
                if attempt >= len(delays):
                    log.exception(
                        "Network request failed after %s attempts (%s): %s",
                        len(delays) + 1, type(method).__name__, e,
                    )
                    raise
                delay = delays[attempt]
                log.warning(
                    "Network error during %s (%s); retry %s/%s in %.2fs",
                    type(method).__name__, name, attempt + 1, len(delays), delay,
                )
                await asyncio.sleep(delay)


@dp.business_connection()
async def on_connection(conn: BusinessConnection, bot: Bot):
    activity.wake(conn.user.id)
    upsert_user(conn.user)
    set_connection(conn.user.id, conn.is_enabled)
    if conn.user.id == OWNER_ID:
        set_role(conn.user.id, "владелец")
    if not is_allowed(conn.user.id):
        return
    od = owner_data(conn.user.id)
    is_new = conn.id not in od["conn_ids"]
    connections[conn.id] = conn
    remember_connection(conn.user.id, conn.id, conn.is_enabled)
    save()
    log.info("business_connection %s user=%s enabled=%s", conn.id, conn.user.id, conn.is_enabled)
    if not conn.is_enabled:
        try:
            await bot.send_message(conn.user_chat_id, "🔌 Бот отключён от твоего аккаунта.")
        except Exception:
            pass
        return
    # check rights if available
    rights = conn.rights
    missing = []
    if rights is not None:
        if hasattr(rights, "can_reply") and not rights.can_reply:
            missing.append("ответы")
        if hasattr(rights, "can_delete_all_messages") and not rights.can_delete_all_messages:
            missing.append("удаление всех сообщений")
        if hasattr(rights, "can_read_messages") and not getattr(rights, "can_read_messages", True):
            missing.append("чтение")
    if is_new and not missing:
        try:
            await bot.send_message(
                conn.user_chat_id,
                "✅ Бот подключён! Теперь в твоих чатах работают команды с точки.\n"
                "Попробуй написать в любом чате: .help",
            )
        except Exception:
            log.exception("welcome")
    if missing:
        try:
            await bot.send_message(
                conn.user_chat_id,
                "⚠️ Не хватает прав: " + ", ".join(missing) + ".\n"
                "Открой Автоматизацию чатов и выдай недостающие права.",
            )
        except Exception:
            log.exception("notify rights")


@dp.business_message()
async def on_business(msg: Message, bot: Bot):
    if msg.sender_business_bot:
        return
    cid = msg.business_connection_id
    conn = connections.get(cid)
    if not conn:
        try:
            conn = await bot.get_business_connection(cid)
            connections[cid] = conn
        except Exception:
            log.exception("get_business_connection")
            return
    if not conn.is_enabled or not is_allowed(conn.user.id) or is_blocked(conn.user.id):
        return
    remember_connection(conn.user.id, conn.id)
    upsert_user(conn.user)

    # Persist the Business conversation so the owner can inspect/reply from /admin.
    try:
        sender_obj = msg.from_user
        sender_name = ("Вы" if sender_obj and sender_obj.id == conn.user.id else
                       ((sender_obj.full_name or sender_obj.username or str(sender_obj.id)) if sender_obj else "Собеседник"))
        chat_title = getattr(msg.chat, "full_name", None) or getattr(msg.chat, "title", None) or str(msg.chat.id)
        save_business_message(
            conn.user.id, msg.chat.id, cid, msg.message_id,
            bool(sender_obj and sender_obj.id == conn.user.id), sender_name,
            msg.text or msg.caption or ("[фото]" if msg.photo else "[вложение]"),
            chat_title, getattr(msg.chat, "username", None) or "",
        )
    except Exception:
        log.exception("save business message")

    c = Ctx(bot, msg, conn)
    mine = msg.from_user and msg.from_user.id == c.owner
    if mine:
        touch(c.owner)  # владелец сейчас в сети

    # owner command
    m = re.match(r"\.(\w+)(?:\s+(.*))?$", msg.text or "", re.S) if mine else None
    if m:
        activity.wake(c.owner)
        try:
            from bot.handlers.private import _SUB_LAST_NOTIFY, _SUB_NOTIFY_COOLDOWN
            if not await is_subscribed(bot, c.owner):
                # Не спамим в личку на каждую точку-команду — максимум раз в 10 минут
                now_ts = time.time()
                last = _SUB_LAST_NOTIFY.get(c.owner, 0)
                if now_ts - last >= _SUB_NOTIFY_COOLDOWN:
                    _SUB_LAST_NOTIFY[c.owner] = now_ts
                    try:
                        await bot.send_message(
                            conn.user_chat_id,
                            "🔒 Подпишись на обязательные каналы и нажми "
                            "«Проверить подписку» в личке с ботом.",
                        )
                    except Exception:
                        pass
                return
            user_role = role(c.owner)
            if user_role == "обычный" and m[1].lower() not in ("mute", "spam"):
                await c.reply("🔒 Для этой команды нужна подписка «Премиум».")
            else:
                await command(c, m[1].lower(), (m[2] or "").strip())
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("command")
            try:
                await c.reply("Ошибка выполнения команды")
            except Exception:
                pass
        finally:
            tasks[c.key].discard(asyncio.current_task())
            save()
        return

    # .onmute — переслать от имени бизнес-бота, чтобы чужой .mute не снёс сообщение
    if mine and chat_data(c.owner, c.chat).get("onmute") and not active_games.get(c.key):
        try:
            await c.relay_onmute()
        except Exception:
            log.exception("onmute")
        return

    history[c.key].append((msg.message_id, not mine))

    # text games (guess etc.) for owner messages too
    if mine:
        await handle_guess_and_text_games(c)
        return

    await incoming(c)


@dp.edited_business_message()
async def on_business_edit(msg: Message, bot: Bot):
    """Правка своего сообщения — тоже признак, что владелец в сети."""
    cid = msg.business_connection_id
    conn = connections.get(cid)
    if not conn:
        try:
            conn = await bot.get_business_connection(cid)
            connections[cid] = conn
        except Exception:
            return
    if conn.is_enabled and is_allowed(conn.user.id) and msg.from_user and msg.from_user.id == conn.user.id:
        touch(conn.user.id)


@dp.callback_query()
async def on_callback(cb: CallbackQuery, bot: Bot):
    # try resolve business connection from message
    conn = None
    bcid = getattr(cb.message, "business_connection_id", None) if cb.message else None
    if bcid:
        conn = connections.get(bcid)
        if not conn:
            try:
                conn = await bot.get_business_connection(bcid)
                connections[bcid] = conn
            except Exception:
                pass
    activity.wake(cb.from_user.id)
    try:
        await handle_callback(cb, bot, conn)
    except Exception:
        log.exception("callback")
        try:
            await cb.answer("Ошибка", show_alert=True)
        except Exception:
            pass
    finally:
        save()


# --- оплата (должна стоять ДО общего private_handler) ---
@dp.pre_checkout_query()
async def on_pre_checkout(q: PreCheckoutQuery):
    from bot.payments import on_pre_checkout as handler
    await handler(q)


@dp.message(F.successful_payment)
async def on_successful_payment(msg: Message, bot: Bot):
    from bot.payments import on_successful_payment as handler
    try:
        await handler(msg, bot)
    except Exception:
        # Деньги уже списаны — нельзя молча проглотить ошибку
        log.exception("successful_payment")
        from bot.payments import notify_reviewers
        sp = msg.successful_payment
        await notify_reviewers(
            bot,
            f"🚨 <b>Ошибка обработки платежа!</b>\nПользователь <code>{msg.from_user.id}</code>, {sp.total_amount} {sp.currency}\n"
            f"Payload: <code>{sp.invoice_payload}</code>\nCharge: <code>{sp.telegram_payment_charge_id}</code>",
        )


@dp.message(F.chat.type == "private")
async def private_handler(msg: Message, bot: Bot):
    await on_private(msg, bot)


async def reminders(bot: Bot):
    while True:
        now = time.time()
        due = [r for r in db.get("reminders", []) if r["at"] <= now]
        for r in due:
            try:
                db["reminders"].remove(r)
            except ValueError:
                continue
            try:
                if r.get("private"):
                    conn = connections.get(r["conn"])
                    if not conn:
                        conn = await bot.get_business_connection(r["conn"])
                        connections[r["conn"]] = conn
                    await bot.send_message(conn.user_chat_id, "⏰ " + r["text"])
                else:
                    await bot.send_message(
                        r["chat"], "⏰ " + r["text"],
                        business_connection_id=r["conn"],
                    )
            except Exception:
                log.exception("reminder")
        if due:
            save()
        await asyncio.sleep(5)


async def main():
    init_db()
    if OWNER_ID:
        if not get_user(OWNER_ID):
            class Owner: id=OWNER_ID; username=None; first_name="Владелец"
            upsert_user(Owner())
        set_role(OWNER_ID, "владелец")
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан в .env")
    session = ResilientAiohttpSession(proxy=PROXY) if PROXY else ResilientAiohttpSession()
    bot = Bot(BOT_TOKEN, session=session)
    _send_message_original = bot.send_message
    async def _logged_send_message(*args, **kwargs):
        result = await _send_message_original(*args, **kwargs)
        try:
            chat_id = kwargs.get("chat_id", args[0] if args else None)
            text_body = kwargs.get("text", args[1] if len(args) > 1 else "")
            if chat_id is not None and text_body and not kwargs.get("business_connection_id"):
                if get_user(int(chat_id)):
                    save_private_message(int(chat_id), True, "Бот", str(text_body))
        except Exception:
            log.exception("save private outgoing message")
        return result
    bot.send_message = _logged_send_message
    me = await bot.get_me()
    bot_info["username"] = me.username or ""
    await setup_commands(bot)
    workers = [asyncio.create_task(x) for x in (reminders(bot), flush_loop(), sleeper_loop())]
    web_runner = None
    try:
        from bot.config import WEBAPP_URL
        if WEBAPP_URL:
            from bot.admin_webapp import start_server
            web_runner = await start_server(bot)
        else:
            log.warning("WEBAPP_URL is empty; admin WebApp button is hidden")
    except Exception:
        log.exception("Admin WebApp failed to start")
    # Автобэкапы users.db / data.json / .env на устройство
    try:
        from bot.backup import backup_loop
        workers.append(asyncio.create_task(backup_loop()))
    except Exception:
        log.exception("Backup loop failed to start")
    # Сообщить владельцу актуальный WEBAPP_URL (кнопка в админке)
    try:
        from bot.config import WEBAPP_URL
        if OWNER_ID and WEBAPP_URL:
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Открыть админ-панель", web_app=WebAppInfo(url=WEBAPP_URL))],
            ])
            text = "Админ-панель запущена.\n\nURL: %s\nПароль: ADMIN_PASSWORD в .env\n\nБэкапы: папка backups/ (каждые 6 ч + при старте)." % WEBAPP_URL
            await bot.send_message(OWNER_ID, text, reply_markup=kb)
    except Exception:
        log.exception("Failed to notify owner about WebApp")

    log.info(
        "Bot @%s starting (OWNER_ID=%s, public=%s, proxy=%s)",
        bot_info["username"], OWNER_ID or "-", PUBLIC_MODE, "yes" if PROXY else "no",
    )
    try:
        # длинный polling: новые сообщения приходят сразу, а в тишине меньше пустых запросов
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(), polling_timeout=30)
    finally:
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        if web_runner:
            await web_runner.cleanup()
        flush_logs()
        flush_data()
        await close_http()
        await bot.session.close()


if __name__ == "__main__":
    try:
        import uvloop  # более быстрый цикл событий, если установлен
    except ImportError:
        asyncio.run(main())
    else:
        uvloop.run(main())
