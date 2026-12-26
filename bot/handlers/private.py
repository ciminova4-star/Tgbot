import asyncio
import html
import logging
import re
import secrets
import string
import time
from pathlib import Path

from aiogram.types import Message, BotCommand, FSInputFile

from bot.commands_registry import help_text, card, COMMANDS
from bot.config import OWNER_ID, TZ_NAME, SPAM_LIMIT, TROLL_LIMIT, is_allowed
from bot.keyboards import main_menu_kb, sections_kb, user_main_kb, connect_inline_kb, sponsor_kb, admin_kb
from bot.storage import (
    owner_data, connections, db, save, bot_info, mute_left, FOREVER,
)
from bot.userdb import (init_db, upsert_user, get_user, find_user, role, is_blocked, sponsors, create_ticket, all_user_ids, add_sponsor)

PENDING = {}
log = logging.getLogger("private")

# Тексты кнопок reply-клавиатуры: нажатие на них не должно «съедаться» как ответ на вопрос бота.
MENU_BUTTONS = {
    "💎 Подписка", "👤 Профиль", "🔗 Подключить", "🚀 Как подключить",
    "🛟 Техподдержка", "🛠 Админ-панель", "📚 Функции", "⚙️ Настройки", "📊 Статус", "❓ Помощь",
    "🏠 Главное меню",  # совместимость со старой клавиатурой
}

# Кэш подписки на каналы: uid -> (ok: bool, checked_at: float)
# Не дергаем Telegram API на каждое сообщение и не спамим «подпишись».
_SUB_CACHE: dict[int, tuple[bool, float]] = {}
_SUB_CACHE_TTL = 3600          # 1 час — после успешной проверки
_SUB_FAIL_TTL = 120            # 2 мин — после неуспеха (чтобы не долбить API)
_SUB_NOTIFY_COOLDOWN = 600     # не чаще раза в 10 мин уведомлять о подписке
_SUB_LAST_NOTIFY: dict[int, float] = {}


async def setup_commands(bot):
    await bot.set_my_commands([
        BotCommand(command="start", description="Старт"),
        BotCommand(command="functions", description="Список функций"),
        BotCommand(command="help", description="Справка"),
        BotCommand(command="settings", description="Настройки"),
        BotCommand(command="status", description="Статус подключения"),
        BotCommand(command="pass", description="Генератор пароля"),
        BotCommand(command="addtroll", description="Добавить фразу для подколок (админ)"),
        BotCommand(command="admin", description="Панель администратора"),
        BotCommand(command="tickets", description="Тикеты поддержки (модератор)"),
    ])


def connect_text() -> str:
    username = bot_info.get("username") or "имя_бота"
    return (
        "🔗 <b>Подключение бота к Telegram</b>\n\n"
        "⚠️ Для подключения требуется Telegram версии 13.3 или выше.\n\n"
        f"Ваш бот: <code>@{username}</code>\n\n"
        "1️⃣ Откройте <b>Настройки</b>.\n"
        "2️⃣ Перейдите в раздел <b>Аккаунт</b>.\n"
        "3️⃣ Откройте <b>Автоматизация чатов</b>.\n"
        f"4️⃣ Введите <code>@{username}</code>, выберите бота и нажмите <b>«Подключить»</b>.\n\n"
        "После подключения выберите чаты и разрешения, которые хотите предоставить боту. "
        "Для удаления сообщений в функциях .mute и фильтрах требуется право на удаление.\n\n"
        "Если пункты меню в вашей версии Telegram называются немного иначе, найдите "
        "«Telegram Business» или «Чат-боты» в настройках аккаунта."
    )


async def _refresh_connection_state(bot, uid: int):
    """Refresh Telegram Business connection state and persist it to users.db."""
    od = owner_data(uid)
    live = []
    known = list(od.get("conn_ids", []))
    for cid in known:
        try:
            conn = await bot.get_business_connection(cid)
            connections[cid] = conn
            if conn.user.id == uid and conn.is_enabled:
                live.append(conn)
        except Exception:
            # A revoked/deleted connection may no longer be queryable.
            connections.pop(cid, None)
    enabled = bool(live)
    from bot.userdb import set_connection
    set_connection(uid, enabled)
    return live


def _welcome_text():
    return (
        "✨ <b>Добро пожаловать в Keroner1k!</b>\n\n"
        "Это Telegram Business-бот для автоматизации личных чатов.\n"
        "Автоответы, муты, фильтры, игры, ИИ, напоминания и многое другое — "
        "всё управляется прямо здесь.\n\n"
        "Подключи бота к своему аккаунту через «Автоматизация чатов», "
        "выбери нужные функции и пользуйся.\n\n"
        "Выберите раздел в меню ниже 👇"
    )


async def _send_main_menu(msg: Message, uid: int | None = None):
    uid = uid or (msg.from_user.id if msg.from_user else 0)
    is_admin = role(uid) in ("администратор", "владелец")
    welcome = Path(__file__).resolve().parents[2] / "assets" / "welcome.png"
    if welcome.exists():
        await msg.answer_photo(FSInputFile(welcome), caption=_welcome_text(), parse_mode="HTML", reply_markup=user_main_kb(is_admin))
    else:
        await msg.answer(_welcome_text(), parse_mode="HTML", reply_markup=user_main_kb(is_admin))


async def _status(msg: Message, bot, uid: int):
    od = owner_data(uid)
    live = await _refresh_connection_state(bot, uid)

    if live:
        r = live[0].rights
        if r:
            def mark(v):
                return "✅" if v else "❌"
            rights_info = (
                f"{mark(getattr(r, 'can_read_messages', True))} чтение  "
                f"{mark(getattr(r, 'can_reply', False))} ответы  "
                f"{mark(getattr(r, 'can_delete_all_messages', False))} удаление"
            )
        else:
            rights_info = "подключение есть (права см. в Telegram)"
    else:
        rights_info = "бот не подключён — нажми «🚀 Как подключить»"

    active_mutes = sum(1 for cd in (od.get("chats") or {}).values() if mute_left(cd))
    trolls = sum(1 for cd in (od.get("chats") or {}).values() if cd.get("troll"))
    rem = [x for x in db.get("reminders", []) if x.get("owner") == uid]
    await msg.answer(
        f"📊 Статус\n"
        f"Подключений: {len(live)}\n"
        f"Права: {rights_info}\n"
        f"Активных мутов: {active_mutes}\n"
        f"Чатов с .troll: {trolls}\n"
        f"AFK: {'да' if od.get('afk') else 'нет'}\n"
        f".auto: {'да' if od.get('auto_text') else 'нет'}\n"
        f"Напоминаний: {len(rem)}\n"
        f"ИИ сегодня: {od.get('ai_used_today', 0)}"
    )


async def _is_subscribed(bot, uid, force: bool = False) -> bool:
    """Подписан ли пользователь на ВСЕ обязательные каналы.

    - Админы/владелец — всегда да.
    - Результат кэшируется (успех ~1 ч, отказ ~2 мин), чтобы не проверять на каждое сообщение.
    - Если API не отвечает / бот не админ канала — считаем НЕподписанным (обойти нельзя).
    """
    if role(uid) in ("администратор", "владелец"):
        return True
    channels = list(sponsors())
    if not channels:
        return True

    now = time.time()
    if not force and uid in _SUB_CACHE:
        ok, ts = _SUB_CACHE[uid]
        ttl = _SUB_CACHE_TTL if ok else _SUB_FAIL_TTL
        if now - ts < ttl:
            return ok

    ok = True
    for row in channels:
        channel = row['channel']
        try:
            member = await bot.get_chat_member(channel, uid)
        except Exception as e:
            # Нельзя обойти: ошибка проверки = нет доступа
            log.warning(
                "Проверка подписки на %s для %s не удалась: %s "
                "(бот должен быть админом канала)", channel, uid, e,
            )
            ok = False
            break
        if member.status in ('left', 'kicked') or (
            member.status == 'restricted' and not getattr(member, 'is_member', True)
        ):
            ok = False
            break

    _SUB_CACHE[uid] = (ok, now)
    return ok


async def _subscription_gate(msg, bot, uid, force: bool = False) -> bool:
    """Блокирует действие, если нет подписки. Не спамит одно и то же чаще cooldown."""
    if await _is_subscribed(bot, uid, force=force):
        return True
    now = time.time()
    last = _SUB_LAST_NOTIFY.get(uid, 0)
    if now - last >= _SUB_NOTIFY_COOLDOWN or force:
        _SUB_LAST_NOTIFY[uid] = now
        await msg.answer(
            "🔒 Чтобы пользоваться ботом, подпишись на обязательные каналы "
            "и нажми «Проверить подписку».",
            reply_markup=sponsor_kb([(r['channel'], r['title']) for r in sponsors()]),
        )
    return False

async def on_private(msg: Message, bot):
    if not msg.from_user: return
    uid=msg.from_user.id; text=(msg.text or '').strip(); parts=text.split()
    init_db(); upsert_user(msg.from_user)
    try:
        from bot.userdb import save_private_message
        body = msg.text or msg.caption or ("[фото]" if msg.photo else "[вложение]")
        save_private_message(uid, False, msg.from_user.full_name or str(uid), body)
    except Exception:
        log.exception("save private incoming message")
    if is_blocked(uid):
        await msg.answer("🚫 Доступ к боту ограничен."); return
    if not is_allowed(uid):
        await msg.answer("Бот сейчас недоступен."); return

    # Чек об оплате картой (фото / PDF) — только если не ждём тикет
    pending_early = PENDING.get(uid)
    if (msg.photo or msg.document) and not (pending_early and pending_early.get('kind') in ('ticket', 'ticket_media')):
        from bot.payments import handle_receipt
        if await handle_receipt(msg, bot): return

    # Нажатие кнопки меню или команда отменяют ожидание ввода (иначе текст кнопки стал бы тикетом/рассылкой)
    if PENDING.get(uid) and (text in MENU_BUTTONS or (text.startswith('/') and text != '/cancel')):
        PENDING.pop(uid, None)

    if re.fullmatch(r"/start(?:@\w+)?(?:\s+.*)?",text,re.I):
        if not await _subscription_gate(msg,bot,uid): return
        await _send_main_menu(msg)
        return

    if text == '/cancel':
        PENDING.pop(uid,None); await msg.answer("Действие отменено."); return

    # Awaiting input for support, broadcasts, user lookup and direct messages.
    pending=PENDING.get(uid)
    if pending:
        kind=pending.get('kind')

        # Тикет: можно текст и/или фото (до 2 шт.)
        if kind in ('ticket', 'ticket_media'):
            photos = pending.get('photos') or []
            body = (text or pending.get('body') or '').strip()

            if msg.photo:
                file_id = msg.photo[-1].file_id
                if len(photos) >= 2:
                    await msg.answer("Можно прикрепить максимум 2 фото. Отправь текст или нажми /cancel.")
                    return
                photos.append(file_id)
                PENDING[uid] = {'kind': 'ticket_media', 'body': body, 'photos': photos}
                left = 2 - len(photos)
                hint = f"Фото добавлено ({len(photos)}/2). Можно ещё {left}." if left else "Фото добавлено (2/2)."
                if body:
                    await msg.answer(f"📷 {hint}\nТекст уже есть — отправь /done чтобы создать обращение, или добавь ещё фото.")
                else:
                    await msg.answer(f"📷 {hint}\nТеперь опиши проблему текстом (или отправь /done если достаточно).")
                return

            if text and text.strip().lower() in ('/done', 'готово', 'done'):
                body = body or '(без текста)'
            elif text:
                body = text[:3000]
                PENDING[uid] = {'kind': 'ticket_media', 'body': body, 'photos': photos}
                if photos:
                    await msg.answer(
                        f"Текст сохранён. Фото: {len(photos)}/2.\n"
                        "Можешь добавить ещё фото или отправь /done чтобы создать обращение."
                    )
                    return
                # текста достаточно — создаём сразу, фото опционально
            else:
                await msg.answer(
                    "Опиши проблему текстом или прикрепи фото (до 2 шт.).\n"
                    "Когда готово — отправь /done. /cancel — отмена."
                )
                return

            from bot.userdb import create_ticket, add_ticket_message, list_users
            tid = create_ticket(uid, body[:3000] or '(медиа)')
            add_ticket_message(tid, uid, body[:3000] or '(медиа)')
            for fid in photos:
                add_ticket_message(tid, uid, '', media_file_id=fid, media_kind='photo')
            PENDING.pop(uid, None)
            await msg.answer(
                f"✅ Обращение <b>#{tid}</b> зарегистрировано.\n\n"
                "Первый свободный модератор возьмёт его в работу. "
                "Повторные обращения по той же теме не нужны — переписка будет в этом тикете.\n"
                "Ответ обычно приходит в течение нескольких часов.",
                parse_mode="HTML", reply_markup=user_main_kb(role(uid) in ('администратор', 'владелец')),
            )
            users, _ = list_users(0, 10000)
            recipients = {x['user_id'] for x in users if x['role'] in ('модератор', 'администратор', 'владелец')}
            recipients.update(_admins())
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            ticket_actions = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="👀 Открыть тикет", callback_data=f"adm:ticket:{tid}")],
            ])
            for admin_id in recipients:
                try:
                    await bot.send_message(
                        admin_id,
                        f"📨 <b>Новый тикет #{tid}</b>\nОт: <code>{uid}</code>\n\n{body[:1500]}",
                        parse_mode="HTML",
                        reply_markup=ticket_actions,
                    )
                    for fid in photos:
                        try:
                            await bot.send_photo(admin_id, fid, caption=f"📎 Тикет #{tid}")
                        except Exception:
                            pass
                except Exception:
                    pass
            return

        if not text:
            await msg.answer("Нужен текстовый ответ. Отправь текст или /cancel для отмены."); return
        PENDING.pop(uid,None)
        if kind=='reject_reason':
            from bot.payments import handle_reject_reason_text, is_reviewer
            if not is_reviewer(uid): return
            if not await handle_reject_reason_text(msg, bot, pending['order']):
                PENDING[uid]=pending   # некорректная причина — спросим ещё раз
            return
        if kind=='ticket':
            # legacy path (should not reach here after rewrite)
            from bot.userdb import create_ticket
            tid=create_ticket(uid,text[:3000])
            from bot.userdb import add_ticket_message
            add_ticket_message(tid, uid, text[:3000])
            await msg.answer(
                f"✅ Обращение <b>#{tid}</b> зарегистрировано.\n\n"
                "Первый свободный модератор возьмёт его в работу. Пожалуйста, не отправляйте "
                "повторные обращения по той же проблеме — вся переписка будет в этом тикете.\n"
                "Ответ может занять до 6 часов. Мы напишем вам сюда, когда появится ответ.",
                parse_mode="HTML", reply_markup=user_main_kb())
            from bot.userdb import list_users
            users,_=list_users(0,10000)
            recipients={x['user_id'] for x in users if x['role'] in ('модератор','администратор','владелец')}
            recipients.update(_admins())
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            ticket_actions = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="👀 Открыть тикет", callback_data=f"adm:ticket:{tid}")],
                [InlineKeyboardButton(text="✋ Взять тикет", callback_data=f"adm:take:{tid}")],
            ])
            for admin_id in recipients:
                try:
                    await bot.send_message(admin_id, f"📨 <b>Новый тикет #{tid}</b>\nОт пользователя: <code>{uid}</code>\n\n{text[:3000]}", parse_mode="HTML", reply_markup=ticket_actions)
                except Exception:
                    pass
            return
        if role(uid) in ('администратор','владелец') and kind=='broadcast':
            ok=fail=0
            for target in all_user_ids():
                try: await bot.send_message(target,text); ok+=1
                except Exception: fail+=1
                await asyncio.sleep(0.05)   # лимит Telegram ~30 сообщений/сек
            await msg.answer(f"📣 Рассылка завершена. Доставлено: {ok}; не доставлено: {fail}.",reply_markup=user_main_kb(True)); return
        if role(uid) in ('администратор','владелец') and kind=='find':
            u=find_user(text)
            await msg.answer(_user_card(u) if u else "Пользователь не найден. Введи Telegram ID или @username.",parse_mode='HTML' if u else None,reply_markup=_user_admin_kb(u['user_id']) if u else admin_kb()); return
        if kind=='business_chat_reply' and uid == OWNER_ID:
            try:
                sent = await bot.send_message(
                    chat_id=pending['target'], text=text,
                    business_connection_id=pending['connection'],
                )
                from bot.userdb import save_business_message
                save_business_message(pending.get('owner', uid), pending['target'], pending['connection'], sent.message_id,
                                      True, "Вы", text)
                await msg.answer("✅ Ответ отправлен в выбранный чат.")
            except Exception as e:
                await msg.answer(f"Не удалось отправить ответ: {e}")
            return
        if role(uid) in ('администратор','владелец') and kind=='dm':
            target=pending.get('target')
            try: await bot.send_message(target,text); await msg.answer("Сообщение отправлено.")
            except Exception as e: await msg.answer(f"Не удалось отправить: {e}")
            return
        if role(uid) in ('администратор','владелец') and kind=='sponsor_add':
            add_sponsor(text.strip(),text.strip()); await msg.answer("Канал добавлен. Убедись, что бот — администратор канала."); return
        if kind=='ticket_reply':
            from bot.userdb import add_ticket_message, ticket_get
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            tid=pending['ticket']; t=ticket_get(tid)
            if not t or t['status']=='closed':
                await msg.answer("Этот тикет закрыт или не существует."); return
            try:
                await bot.send_message(pending['target'], f"💬 Поддержка · тикет #{tid}:\n\n{text}", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ Ответить по тикету", callback_data=f"ticket:user_reply:{tid}")]]))
                add_ticket_message(tid, uid, text[:3000])
                await msg.answer("Ответ отправлен пользователю.")
            except Exception as e: await msg.answer(f"Не удалось отправить: {e}")
            return
        if kind=='ticket_user_reply':
            from bot.userdb import add_ticket_message, ticket_get
            tid=pending['ticket']; t=ticket_get(tid)
            if not t or t['user_id'] != uid or t['status']=='closed':
                await msg.answer("Тикет закрыт. Чтобы продолжить, создайте новое обращение через «Техподдержка»."); return
            add_ticket_message(tid, uid, text[:3000])
            if t['assigned_to']:
                try: await bot.send_message(t['assigned_to'], f"📩 Новое сообщение по тикету #{tid} от пользователя {uid}:\n\n{text[:3000]}")
                except Exception: pass
            await msg.answer(f"✅ Сообщение добавлено в тикет #{tid}.")
            return

    if text in ("💎 Подписка",):
        from bot.payments import show_plans
        await show_plans(msg); return
    if text == "🛠 Админ-панель":
        if role(uid) not in ("администратор", "владелец"):
            await msg.answer("⛔ Эта функция доступна только администрации."); return
        await msg.answer("🛠 <b>Панель администратора</b>", parse_mode="HTML", reply_markup=admin_kb()); return
    if text in ("👤 Профиль",):
        live = await _refresh_connection_state(bot, uid)
        u = get_user(uid)
        role_name = role(uid) if u else 'обычный'
        connected = bool(live)
        status = '🟢 Активен' if not is_blocked(uid) else '🔴 Заблокирован'
        import datetime as _dt
        until_line = ""
        if u:
            ru = None
            try:
                ru = u['role_until']
            except (KeyError, IndexError):
                ru = None
            if role_name == 'премиум' and u['premium_until']:
                until_line = f"⏳ <b>До:</b> {_dt.datetime.fromtimestamp(u['premium_until']).strftime('%d.%m.%Y %H:%M')}\n"
            elif ru:
                until_line = f"⏳ <b>Роль до:</b> {_dt.datetime.fromtimestamp(ru).strftime('%d.%m.%Y %H:%M')}\n"
        profile = (
            "╭━━━━━━━━━━━━━━╮\n"
            "       👤 <b>ВАШ ПРОФИЛЬ</b>\n"
            "╰━━━━━━━━━━━━━━╯\n\n"
            f"🆔 <b>ID:</b> <code>{uid}</code>\n"
            f"✏️ <b>Имя:</b> {html.escape((u['first_name'] or '—') if u else '—')}\n"
            f"🔖 <b>Username:</b> {html.escape((u['username'] or '—') if u else '—')}\n\n"
            f"💎 <b>Роль:</b> {role_name.title()}\n"
            f"{until_line}"
            f"🔌 <b>Подключение:</b> {'🟢 Подключён' if connected else '🔴 Не подключён'}\n"
            f"📌 <b>Статус:</b> {status}\n\n"
            "━━━━━━━━━━━━━━━━━━"
        )
        await msg.answer(profile, parse_mode='HTML', reply_markup=user_main_kb(role_name in ('администратор','владелец'))); return
    if text in ("🔗 Подключить", "🚀 Как подключить"):
        username=bot_info.get('username') or 'bot'
        guide = Path(__file__).resolve().parents[2] / "assets" / "connect_guide.png"
        if guide.exists():
            await msg.answer_photo(FSInputFile(guide), caption=connect_text(), parse_mode='HTML', reply_markup=connect_inline_kb(username))
        else:
            await msg.answer(connect_text(),parse_mode='HTML',reply_markup=connect_inline_kb(username))
        return
    if text in ("🏠 Главное меню",):
        # Старая кнопка — просто возвращаем главное меню с актуальными кнопками
        await _send_main_menu(msg)
        return
    if text in ("🛟 Техподдержка",):
        from bot.keyboards import support_intro_kb
        await msg.answer(
            "🛟 <b>Техподдержка</b>\n\n"
            "Здесь можно сообщить о проблеме, задать вопрос или оставить предложение.\n\n"
            "📋 <b>Как это работает:</b>\n"
            "1. Нажми «Продолжить»\n"
            "2. Опиши ситуацию текстом\n"
            "3. При необходимости прикрепи <b>1–2 фото</b> (скриншоты)\n\n"
            "⏱ Ответ обычно приходит в течение нескольких часов.\n"
            "Пожалуйста, не создавай несколько обращений по одной теме.",
            parse_mode="HTML",
            reply_markup=support_intro_kb(),
        )
        return
    if re.fullmatch(r"/tickets(?:@\w+)?", text, re.I):
        if role(uid) not in ("модератор", "администратор", "владелец"):
            await msg.answer("⛔ Тикеты доступны только модераторам и администрации."); return
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        await msg.answer("📨 Откройте список всех обращений:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📨 Все тикеты", callback_data="adm:tickets:0")]])); return
    if re.fullmatch(r"/admin(?:@\w+)?", text, re.I):
        if role(uid) not in ("администратор", "владелец"):
            await msg.answer("⛔ Эта команда доступна только администрации."); return
        await msg.answer("🛠 <b>Панель администратора</b>", parse_mode="HTML", reply_markup=admin_kb()); return

    # Existing personal commands retained.
    if parts[:1] and re.fullmatch(r"/start(@\w+)?",parts[0]): return
    troll_match=re.fullmatch(r"/addtroll(?:@\w+)?(?:\s+(.*))?",text,re.I|re.S)
    if troll_match:
        if role(uid) not in ('администратор', 'владелец'):
            await msg.answer("Добавлять фразы может только администратор или владелец."); return
        phrase = (troll_match.group(1) or '').strip()
        if not phrase or len(phrase) > 1500:
            await msg.answer("Использование: /addtroll текст (до 1500 символов)"); return
        from bot.userdb import add_global_troll, global_trolls_count
        if add_global_troll(phrase):
            await msg.answer(f"✅ Фраза добавлена в общую базу. Всего: {global_trolls_count()}.")
        else:
            await msg.answer("Такая фраза уже есть в базе.")
        return
    if text in ("📚 Функции","/functions","❓ Помощь","/help"):
        if not await _subscription_gate(msg,bot,uid): return
        if role(uid)=='обычный':
            await msg.answer(
                "🔒 <b>Функции доступны с Premium</b>\n\n"
                "Оформи подписку через «💎 Подписка», чтобы открыть все команды:\n"
                "муты, автоответы, игры, ИИ и многое другое.",
                parse_mode="HTML",
            )
            return
        await msg.answer(
            "📚 <b>Функции бота</b>\n\n"
            "Выбери раздел — внутри команды с точкой (например <code>.mute</code>).\n"
            "Нажми на команду, чтобы увидеть описание и пример.",
            parse_mode="HTML",
            reply_markup=sections_kb(),
        )
        return
    if text in ("⚙️ Настройки","/settings"):
        od=owner_data(uid); await msg.answer(f"⚙️ Настройки\nЧасовой пояс: {TZ_NAME}\nAFK: {'вкл' if od.get('afk') else 'выкл'}"); return
    if text in ("📊 Статус","/status"):
        await _status(msg,bot,uid); return
    if text.startswith('/pass'):
        n=int(parts[1]) if len(parts)>1 and parts[1].isdecimal() else 16; n=max(8,min(n,64)); abc=string.ascii_letters+string.digits+'!@#$%^&*-_'; await msg.answer(''.join(secrets.choice(abc) for _ in range(n))); return
    if text.startswith('.help') or text.startswith('/help'):
        arg=text.split(maxsplit=1)[1] if ' ' in text else ''; await msg.answer(card(arg.lower()) if arg.lower() in COMMANDS else help_text()); return

    # Пользователь должен прислать чек, а пишет текст — подскажем
    if text and not text.startswith(('/', '.')):
        from bot.payments import awaiting_receipt_hint
        hint = awaiting_receipt_hint(uid)
        if hint: await msg.answer(hint, parse_mode="HTML")


def _admins():
    return [OWNER_ID] if OWNER_ID else []

def _user_card(u):
    """HTML-карточка пользователя (отправлять с parse_mode='HTML')."""
    import datetime
    if not u: return 'Пользователь не найден'
    e=html.escape
    dt=lambda x: datetime.datetime.fromtimestamp(x).strftime('%d.%m.%Y %H:%M') if x else '—'
    current_role = role(u['user_id'])
    role_until = None
    try:
        role_until = u['role_until']
    except (KeyError, IndexError):
        role_until = None
    if current_role == 'премиум' and u['premium_until']:
        expiry = dt(u['premium_until'])
    elif role_until:
        expiry = dt(role_until)
    elif current_role not in ('обычный',):
        expiry = 'бессрочно'
    else:
        expiry = '—'
    return (
        f"╭━━━━━━━━━━━━━━━━╮\n"
        f"   👤 <b>Пользователь</b>\n"
        f"╰━━━━━━━━━━━━━━━━╯\n\n"
        f"🆔 <code>{u['user_id']}</code>\n"
        f"🔖 {e(u['username'] or '—')}\n"
        f"✏️ {e(u['first_name'] or '—')}\n\n"
        f"💎 <b>Роль:</b> {current_role}\n"
        f"⏳ <b>До:</b> {expiry}\n"
        f"🔌 Бот: {'🟢 да' if u['bot_enabled'] else '🔴 нет'}\n"
        f"🚫 Блок: {'да' if u['blocked'] else 'нет'}\n\n"
        f"📅 Первый запуск: {dt(u['first_started'])}\n"
        f"🕐 Активность: {dt(u['last_active'])}"
    )

def _user_admin_kb(uid):
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎭 Роль", callback_data=f"usr:rolemenu:{uid}")],
        [InlineKeyboardButton(text="🚫 Блок / разблок", callback_data=f"usr:block:{uid}")],
        [InlineKeyboardButton(text="✉️ Написать в ЛС", callback_data=f"usr:dm:{uid}")],
        [InlineKeyboardButton(text="💬 Чаты", callback_data=f"adm:chatsuser:{uid}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="adm:users:0")],
    ])
