import logging
import random
import time

from aiogram.types import CallbackQuery

from bot.handlers.commands import (
    command, ttt_winner, ttt_bot_move, bj_value, bj_str, end_game,
    new_ttt, ttt_status, ttt_board_text, ttt_symbol,
)
from bot.keyboards import (
    mute_kb, ttt_kb, ttt_invite_kb, blackjack_kb, hangman_kb, riddle_kb, admin_kb,
    truth_kb, either_kb, sections_kb, commands_in_section_kb, command_card_kb,
    again_kb, rps_kb, rps_pvp_kb, rps_invite_kb,
)
from bot.commands_registry import card, COMMANDS
from bot.lists_data import TRUTH, DARE, RIDDLES
from bot.storage import (
    owner_data, chat_data, active_games, polls, save, duration, mute_left, mute_text, touch,
)
from bot import sponsors as sponsor_service
from bot.ctx import Ctx
from bot.config import OWNER_ID
from bot.userdb import (list_users, get_user, set_role, set_blocked, ticket_list, ticket_get, close_ticket, del_sponsor, is_blocked)
from bot.handlers.private import PENDING, _user_card, _user_admin_kb, _subscription_gate


async def handle_callback(cb: CallbackQuery, bot, conn=None):
    data = cb.data or ""
    user_id = cb.from_user.id

    # User-side reply inside an existing support ticket.
    if data.startswith("ticket:user_reply:"):
        tid = int(data.rsplit(":", 1)[1])
        t = ticket_get(tid)
        if not t or t['user_id'] != user_id or t['status']=='closed':
            return await cb.answer("Тикет недоступен для ответа",show_alert=True)
        PENDING[user_id]={"kind":"ticket_user_reply","ticket":tid}
        await cb.message.answer(f"Напишите сообщение для тикета #{tid}. /cancel — отмена.")
        return await cb.answer()

    # Оплата Premium: выбор тарифа/способа, Stars, карта, проверка чеков
    if data.startswith("pay:"):
        from bot.payments import handle_callback as pay_callback
        if await pay_callback(cb, bot):
            return

    # Public sponsor check (принудительная перепроверка, без кэша)
    if data == "sponsor:check":
        from bot.handlers.private import _SUB_LAST_NOTIFY
        if await sponsor_service.is_subscribed(bot, user_id, force=True):
            _SUB_LAST_NOTIFY.pop(user_id, None)
            await cb.message.answer("✅ Подписка подтверждена! Добро пожаловать.")
            await cb.answer("Готово")
        else:
            await cb.answer(
                "Подписка не найдена. Подпишись на все каналы и нажми снова.",
                show_alert=True,
            )
        return

    # Техподдержка: intro → continue
    if data == "support:continue":
        PENDING[user_id] = {"kind": "ticket", "body": "", "photos": []}
        await cb.message.edit_text(
            "✍️ <b>Опиши проблему или вопрос</b>\n\n"
            "Можно сразу прикрепить <b>1–2 фото</b> (скриншоты).\n"
            "Когда всё готово — отправь текст (или /done, если уже есть фото).\n\n"
            "/cancel — отмена.",
            parse_mode="HTML",
        )
        return await cb.answer()
    if data == "support:cancel":
        PENDING.pop(user_id, None)
        await cb.message.edit_text("❌ Обращение отменено.")
        return await cb.answer()

    # Ticket workflow is available to moderators and above; other admin tools to admins/owner.
    if data.startswith("adm:"):
        from bot.userdb import role as user_role, take_ticket, ticket_messages, reopen_ticket, add_ticket_message
        current_role = user_role(user_id)
        parts = data.split(":")
        # Business inbox is private to the configured owner, regardless of other admin roles.
        if len(parts) >= 2 and parts[1] in ("chats", "chatsuser", "chatsacc", "chat", "chatreply"):
            if user_id != OWNER_ID:
                return await cb.answer("Только владелец может читать личные чаты", show_alert=True)
            from bot.userdb import business_chat_list, business_chat_accounts, business_chat_list_for_connection, business_chat_messages, business_chat_get
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            import html
            target_owner = OWNER_ID
            if parts[1] == "chatsuser":
                target_owner = int(parts[2])
                accounts = business_chat_accounts(target_owner)
                buttons=[]
                for acc in accounts:
                    cid=acc["connection_id"]
                    label=f"Аккаунт {cid[:8]} · {acc['chat_count']} чатов"
                    try:
                        bc=await bot.get_business_connection(cid)
                        u=bc.user
                        label=f"{u.full_name or u.username or u.id} (@{u.username}) · {acc['chat_count']} чатов" if u.username else f"{u.full_name or u.id} · {acc['chat_count']} чатов"
                    except Exception:
                        pass
                    buttons.append([InlineKeyboardButton(text=label[:64],callback_data=f"adm:chatsacc:{target_owner}:{cid}:0")])
                if not buttons: buttons=[[InlineKeyboardButton(text="🔄 Обновить",callback_data=f"adm:chatsuser:{target_owner}")]]
                await cb.message.edit_text(f"💬 <b>Чаты пользователя {target_owner}</b>\nВыберите аккаунт, с которого хотите открыть переписки:",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
                return await cb.answer()
            if parts[1] == "chats":
                accounts=business_chat_accounts(OWNER_ID)
                buttons=[]
                for acc in accounts:
                    cid=acc["connection_id"]
                    label=f"Аккаунт {cid[:8]} · {acc['chat_count']} чатов"
                    try:
                        bc=await bot.get_business_connection(cid); u=bc.user
                        label=f"{u.full_name or u.username or u.id} (@{u.username}) · {acc['chat_count']} чатов" if u.username else f"{u.full_name or u.id} · {acc['chat_count']} чатов"
                    except Exception:
                        pass
                    buttons.append([InlineKeyboardButton(text=label[:64],callback_data=f"adm:chatsacc:{OWNER_ID}:{cid}:0")])
                if not buttons: buttons=[[InlineKeyboardButton(text="🔄 Обновить",callback_data="adm:chats:0")]]
                await cb.message.edit_text(f"💬 <b>Чаты · аккаунты ({len(accounts)})</b>\nСначала выберите аккаунт, затем нужный диалог:",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
                return await cb.answer()
            if parts[1] == "chatsacc":
                target_owner=int(parts[2]); connection_id=parts[3]; page=max(0,int(parts[4]))
                rows,total=business_chat_list_for_connection(target_owner,connection_id,page,15)
                buttons=[]
                for chat in rows:
                    label=(chat["title"] or str(chat["chat_id"]))[:32]
                    buttons.append([InlineKeyboardButton(text=f"{label} · {chat['chat_id']}",callback_data=f"adm:chat:{chat['chat_id']}:{connection_id}:{target_owner}")])
                nav=[]
                if page: nav.append(InlineKeyboardButton(text="⬅️",callback_data=f"adm:chatsacc:{target_owner}:{connection_id}:{page-1}"))
                if (page+1)*15<total: nav.append(InlineKeyboardButton(text="➡️",callback_data=f"adm:chatsacc:{target_owner}:{connection_id}:{page+1}"))
                if nav: buttons.append(nav)
                buttons.append([InlineKeyboardButton(text="⬅️ Выбрать аккаунт",callback_data=f"adm:chatsuser:{target_owner}")])
                await cb.message.edit_text(f"💬 <b>Чаты аккаунта</b> · всего {total}\nВыберите диалог:",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
                return await cb.answer()
            if parts[1] == "chat":
                chat_id=int(parts[2]); connection_id=parts[3]
                target_owner=int(parts[4]) if len(parts)>4 else OWNER_ID
                chat=business_chat_get(target_owner,chat_id,connection_id)
                if not chat: return await cb.answer("Чат не найден",show_alert=True)
                rows=business_chat_messages(target_owner,chat_id,connection_id,30)
                history="\n\n".join(("➡️ " if r["outgoing"] else "⬅️ ")+html.escape(r["sender"])+":\n"+html.escape(r["body"][:1200]) for r in rows)
                if not history: history="Сообщений пока нет."
                # Быстрое переключение: соседние чаты того же аккаунта
                quick = []
                try:
                    siblings, _ = business_chat_list_for_connection(target_owner, connection_id, 0, 8)
                    for s in siblings:
                        if s["chat_id"] == chat_id:
                            continue
                        label = (s["title"] or str(s["chat_id"]))[:20]
                        quick.append(InlineKeyboardButton(
                            text=f"↪️ {label}",
                            callback_data=f"adm:chat:{s['chat_id']}:{connection_id}:{target_owner}",
                        ))
                except Exception:
                    pass
                kb_rows = [
                    [InlineKeyboardButton(text="✍️ Ответить", callback_data=f"adm:chatreply:{chat_id}:{connection_id}:{target_owner}")],
                ]
                # по 2 кнопки быстрого перехода
                for i in range(0, min(len(quick), 6), 2):
                    kb_rows.append(quick[i:i+2])
                kb_rows.append([
                    InlineKeyboardButton(text="📋 Чаты аккаунта", callback_data=f"adm:chatsacc:{target_owner}:{connection_id}:0"),
                    InlineKeyboardButton(text="👤 Аккаунты", callback_data=f"adm:chatsuser:{target_owner}"),
                ])
                kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
                await cb.message.edit_text(
                    f"💬 <b>{html.escape(chat['title'])}</b> · <code>{chat_id}</code>\n\n{history}",
                    parse_mode="HTML",
                    reply_markup=kb,
                )
                return await cb.answer()
            if parts[1] == "chatreply":
                chat_id=int(parts[2]); connection_id=parts[3]
                target_owner=int(parts[4]) if len(parts)>4 else OWNER_ID
                chat=business_chat_get(target_owner,chat_id,connection_id)
                if not chat: return await cb.answer("Чат не найден",show_alert=True)
                PENDING[user_id]={"kind":"business_chat_reply","target":chat_id,"connection":connection_id,"owner":target_owner}
                await cb.message.answer(
                    f"✍️ Ответ в чат <b>{html.escape(chat.get('title') or str(chat_id))}</b>\n"
                    f"<code>{chat_id}</code>\n\nНапиши сообщение. /cancel — отмена.",
                    parse_mode="HTML",
                )
                return await cb.answer()
        if parts[1] in ("tickets", "ticket", "take", "close", "reply", "resume"):
            if current_role not in ("модератор", "администратор", "владелец"):
                return await cb.answer("Раздел доступен только поддержке", show_alert=True)
        elif current_role not in ("администратор", "владелец"):
            return await cb.answer("Недостаточно прав", show_alert=True)

        if parts[1] == "pay":
            from bot.payments import admin_callback
            return await admin_callback(cb, bot, parts)

        if data == "adm:broadcast":
            PENDING[user_id]={"kind":"broadcast"}; await cb.message.answer("Отправь текст рассылки одним сообщением. /cancel — отмена."); return await cb.answer()
        if data == "adm:find":
            PENDING[user_id]={"kind":"find"}; await cb.message.answer("Введи Telegram ID или @username пользователя."); return await cb.answer()
        if parts[1] == "users":
            page=max(0,int(parts[2])); rows,total=list_users(page,20)
            from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
            buttons=[[InlineKeyboardButton(text=f"{u['username']} · {u['user_id']}",callback_data=f"adm:user:{u['user_id']}")] for u in rows]
            nav=[]
            if page: nav.append(InlineKeyboardButton(text="⬅️",callback_data=f"adm:users:{page-1}"))
            if (page+1)*20<total: nav.append(InlineKeyboardButton(text="➡️",callback_data=f"adm:users:{page+1}"))
            if nav: buttons.append(nav)
            buttons.append([InlineKeyboardButton(text="💬 Все мои чаты",callback_data="adm:chats:0")])
            await cb.message.edit_text(f"👥 Пользователи · страница {page+1} · всего {total}",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)); return await cb.answer()
        if parts[1] == "user":
            uid=int(parts[2]); u=get_user(uid)
            if u: await cb.message.edit_text(_user_card(u),parse_mode="HTML",reply_markup=_user_admin_kb(uid))
            return await cb.answer()
        if parts[1] == "tickets":
            page=max(0,int(parts[2])); rows,total=ticket_list(page)
            from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
            buttons=[]
            for t in rows:
                status={"open":"🆕 новый", "in_progress":"🟡 в работе", "closed":"✅ закрыт"}.get(t['status'],t['status'])
                assignee=f" · мод. {t['assigned_to']}" if t['assigned_to'] else " · не назначен"
                buttons.append([InlineKeyboardButton(text=f"#{t['id']} · {status}{assignee} · {str(t['body'])[:24]}",callback_data=f"adm:ticket:{t['id']}")])
            nav=[]
            if page: nav.append(InlineKeyboardButton(text="⬅️",callback_data=f"adm:tickets:{page-1}"))
            if (page+1)*15<total: nav.append(InlineKeyboardButton(text="➡️",callback_data=f"adm:tickets:{page+1}"))
            if nav: buttons.append(nav)
            if not rows:
                buttons.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:tickets:0")])
            await cb.message.edit_text(f"📨 <b>ЦЕНТР ПОДДЕРЖКИ</b>\nВсего обращений: <b>{total}</b>\nСтраница: {page+1}\n\nВыберите тикет:",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)); return await cb.answer()
        if parts[1] == "ticket":
            tid=int(parts[2]); t=ticket_get(tid)
            if not t: return await cb.answer("Тикет не найден",show_alert=True)
            from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
            status={"open":"Новый", "in_progress":"В работе", "closed":"Закрыт"}.get(t['status'],t['status'])
            history=ticket_messages(tid)
            import html
            lines=[]
            media_ids=[]
            for m in (history[-12:] if history else []):
                body = (m['body'] or '').strip()
                mid = None
                try:
                    mid = m['media_file_id']
                except (KeyError, IndexError):
                    mid = None
                if mid:
                    media_ids.append(mid)
                    lines.append(f"<code>{m['sender_id']}</code>: 📷 фото" + (f" · {html.escape(body)}" if body else ""))
                elif body:
                    lines.append(f"<code>{m['sender_id']}</code>: {html.escape(body)}")
            history_text="\n\n".join(lines) if lines else html.escape(t['body'] or '')
            buttons=[]
            if t['status']=='open': buttons.append([InlineKeyboardButton(text="✋ Взять тикет",callback_data=f"adm:take:{tid}")])
            elif t['status']=='in_progress' and t['assigned_to']==user_id:
                buttons.append([InlineKeyboardButton(text="💬 Ответить",callback_data=f"adm:reply:{tid}"),InlineKeyboardButton(text="✅ Закрыть",callback_data=f"adm:close:{tid}")])
                buttons.append([InlineKeyboardButton(text="↩️ Вернуться к тикету",callback_data=f"adm:resume:{tid}")])
            elif t['status']=='in_progress':
                buttons.append([InlineKeyboardButton(text=f"В работе у {t['assigned_to']}",callback_data="adm:noop")])
            elif t['status']=='closed':
                buttons.append([InlineKeyboardButton(text="↩️ Вернуться к тикету",callback_data=f"adm:resume:{tid}")])
            buttons.append([InlineKeyboardButton(text="⬅️ Ко всем тикетам",callback_data="adm:tickets:0")])
            await cb.message.edit_text(f"📨 <b>Тикет #{tid}</b>\nПользователь: <code>{t['user_id']}</code>\nСтатус: {status}\nНазначен: {t['assigned_to'] or '—'}\n\n{history_text}",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
            for fid in media_ids[:4]:
                try:
                    await bot.send_photo(cb.message.chat.id, fid, caption=f"📎 Тикет #{tid}")
                except Exception:
                    pass
            return await cb.answer()
        if parts[1] == "take":
            tid=int(parts[2]); ok,why=take_ticket(tid,user_id)
            if not ok: return await cb.answer({"taken":"Тикет уже взял другой модератор","closed":"Тикет закрыт","not_found":"Тикет не найден"}.get(why,"Не удалось взять тикет"),show_alert=True)
            t=ticket_get(tid)
            try: await bot.send_message(t['user_id'],f"👨‍💻 Ваш тикет #{tid} взял модератор. Вы можете продолжать переписку в этом обращении.")
            except Exception: pass
            await cb.answer("Тикет закреплён за вами")
            from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
            history = ticket_messages(tid)
            import html
            history_text = "\n\n".join(f"<code>{m['sender_id']}</code>: {html.escape(m['body'])}" for m in history[-12:]) or html.escape(t['body'])
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💬 Ответить",callback_data=f"adm:reply:{tid}"),InlineKeyboardButton(text="✅ Закрыть",callback_data=f"adm:close:{tid}")],
                [InlineKeyboardButton(text="↩️ Вернуться к тикету",callback_data=f"adm:resume:{tid}")],
                [InlineKeyboardButton(text="⬅️ Ко всем тикетам",callback_data="adm:tickets:0")],
            ])
            await cb.message.edit_text(f"📨 <b>Тикет #{tid}</b> · 🟡 В работе у вас\nПользователь: <code>{t['user_id']}</code>\n\n{history_text}",parse_mode="HTML",reply_markup=kb); return
        if parts[1] == "resume":
            tid=int(parts[2]); t=ticket_get(tid)
            if not t: return await cb.answer("Тикет не найден",show_alert=True)
            if t['assigned_to'] != user_id and current_role != 'владелец': return await cb.answer("Этот тикет закреплён за другим модератором",show_alert=True)
            reopen_ticket(tid,t['assigned_to'])
            await cb.answer("Тикет снова открыт")
            from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
            history = ticket_messages(tid)
            import html
            history_text = "\n\n".join(f"<code>{m['sender_id']}</code>: {html.escape(m['body'])}" for m in history[-12:]) or html.escape(t['body'])
            await cb.message.edit_text(f"📨 <b>Тикет #{tid}</b> · 🟡 В работе\nПользователь: <code>{t['user_id']}</code>\n\n{history_text}",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💬 Ответить",callback_data=f"adm:reply:{tid}"),InlineKeyboardButton(text="✅ Закрыть",callback_data=f"adm:close:{tid}")],[InlineKeyboardButton(text="⬅️ Ко всем тикетам",callback_data="adm:tickets:0")]])); return
        if parts[1] == "close":
            tid=int(parts[2]); t=ticket_get(tid)
            if t and (t['assigned_to']==user_id or current_role=='владелец'):
                close_ticket(tid); await bot.send_message(t['user_id'],f"✅ Тикет #{tid} закрыт поддержкой.")
                await cb.message.edit_text(f"Тикет #{tid} закрыт.")
            else: await cb.answer("Только назначенный модератор может закрыть тикет",show_alert=True)
            return await cb.answer()
        if parts[1] == "reply":
            tid=int(parts[2]); t=ticket_get(tid)
            if t and t['assigned_to']==user_id and t['status']!='closed':
                PENDING[user_id]={"kind":"ticket_reply","target":t['user_id'],"ticket":tid}; await cb.message.answer(f"Напиши ответ пользователю по тикету #{tid}. /cancel — отмена.")
            else: await cb.answer("Сначала возьми тикет в работу",show_alert=True)
            return await cb.answer()
        if data == "adm:menu":
            PENDING.pop(user_id, None)
            await cb.message.edit_text("🛠 <b>Панель администратора</b>", parse_mode="HTML", reply_markup=admin_kb())
            return await cb.answer()
        if parts[1] in ("sponsors", "sponsor_del"):
            if parts[1] == "sponsor_del":
                if not parts[2].isdigit():
                    return await cb.answer("Кнопка устарела, открой список заново", show_alert=True)
                del_sponsor(int(parts[2])); sponsor_service.reset_cache()
                await cb.answer("Канал удалён")
            else:
                await cb.answer()
            text, kb = sponsor_service.admin_menu()
            await cb.message.edit_text(text, parse_mode="HTML", reply_markup=kb); return
        if parts[1] == "sponsor_add":
            PENDING[user_id]={"kind":"sponsor_add"}
            await cb.message.answer(sponsor_service.HELP, parse_mode="HTML"); return await cb.answer()
        if parts[1] == "sponsor_check":
            await cb.answer("Проверяю…")
            await cb.message.answer(await sponsor_service.diagnose(bot), parse_mode="HTML"); return
        if parts[1] == "noop": return await cb.answer()
        return await cb.answer()

    if data.startswith("usr:"):
        from bot.userdb import role as user_role
        if user_role(user_id)!="владелец": return await cb.answer("Только владелец может менять пользователей",show_alert=True)
        parts=data.split(":")
        if parts[1]=="rolemenu":
            uid=int(parts[2])
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="👤 Обычный", callback_data=f"usr:role:{uid}:обычный")],
                [InlineKeyboardButton(text="💎 Премиум", callback_data=f"usr:role:{uid}:премиум")],
                [InlineKeyboardButton(text="🛡 Модератор", callback_data=f"usr:role:{uid}:модератор")],
                [InlineKeyboardButton(text="⭐ Администратор", callback_data=f"usr:role:{uid}:администратор")],
                [InlineKeyboardButton(text="👑 Владелец", callback_data=f"usr:role:{uid}:владелец")],
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm:user:{uid}")],
            ])
            await cb.message.edit_text(
                f"🎭 <b>Выбор роли</b> для <code>{uid}</code>\n\n"
                "После выбора роли укажи срок (1 день, 7 дней, бессрочно…).",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return await cb.answer()
        uid=int(parts[2])
        if parts[1]=="role":
            allowed={"обычный","премиум","модератор","администратор","владелец"}; new=parts[3]
            if new not in allowed: return await cb.answer("Неизвестная роль",show_alert=True)
            if new == "обычный":
                set_role(uid, "обычный", until=None)
                u=get_user(uid)
                await cb.message.edit_text(_user_card(u),parse_mode="HTML",reply_markup=_user_admin_kb(uid))
                return await cb.answer("Роль: обычный")
            from bot.keyboards import role_duration_kb
            await cb.message.edit_text(
                f"⏳ <b>Срок роли «{new}»</b> для <code>{uid}</code>\n\nВыбери, на сколько выдать:",
                parse_mode="HTML",
                reply_markup=role_duration_kb(uid, new),
            )
            return await cb.answer()
        if parts[1]=="roledur":
            new=parts[3]; dur=parts[4]
            import time as _t
            mapping = {"1d": 86400, "3d": 3*86400, "7d": 7*86400, "30d": 30*86400, "forever": None}
            seconds = mapping.get(dur)
            until = (_t.time() + seconds) if seconds else None
            set_role(uid, new, until=until)
            u=get_user(uid)
            label = {"1d":"1 день","3d":"3 дня","7d":"7 дней","30d":"30 дней","forever":"бессрочно"}.get(dur, dur)
            await cb.message.edit_text(_user_card(u),parse_mode="HTML",reply_markup=_user_admin_kb(uid))
            return await cb.answer(f"Роль «{new}» · {label}")
        if parts[1]=="block":
            set_blocked(uid,not is_blocked(uid)); u=get_user(uid); await cb.message.edit_text(_user_card(u),parse_mode="HTML",reply_markup=_user_admin_kb(uid)); return await cb.answer("Статус блокировки изменён")
        if parts[1]=="dm":
            PENDING[user_id]={"kind":"dm","target":uid}; await cb.message.answer(f"Напиши сообщение для пользователя {uid}."); return await cb.answer()

    # --- private menu ---
    if data.startswith("menu:"):
        from bot.keyboards import SECTION_EMOJI
        if data == "menu:home":
            await cb.message.edit_text(
                "🏠 Главное меню функций закрыто.\nНажми «📚 Функции» снова, когда понадобится.",
            )
            return await cb.answer()
        if data == "menu:sections":
            await cb.message.edit_text(
                "📚 <b>Функции бота</b>\n\n"
                "Выбери раздел — внутри команды с точкой.\n"
                "Нажми на команду, чтобы увидеть описание.",
                parse_mode="HTML",
                reply_markup=sections_kb(),
            )
            return await cb.answer()
        if data.startswith("menu:sec:"):
            sec = data[9:]
            emoji = SECTION_EMOJI.get(sec, "📌")
            await cb.message.edit_text(
                f"{emoji} <b>{sec}</b>\n\nВыбери команду:",
                parse_mode="HTML",
                reply_markup=commands_in_section_kb(sec),
            )
            return await cb.answer()
        if data.startswith("menu:cmd:"):
            name = data[9:]
            cinfo = COMMANDS.get(name, {})
            text = (
                f"📌 <b>.{name}</b> — {cinfo.get('title', name)}\n\n"
                f"<b>Синтаксис:</b> <code>{cinfo.get('syntax', '.'+name)}</code>\n"
                f"{cinfo.get('desc', '')}\n\n"
                f"<b>Пример:</b> <code>{cinfo.get('example', '.'+name)}</code>"
            )
            if cinfo.get("buttons"):
                text += f"\n\n🔘 Кнопки: {cinfo['buttons']}"
            if cinfo.get("limits"):
                text += f"\n⚠️ {cinfo['limits']}"
            await cb.message.edit_text(text, parse_mode="HTML", reply_markup=command_card_kb(name))
            return await cb.answer()
        if data.startswith("menu:backsec:"):
            name = data[13:]
            sec = COMMANDS.get(name, {}).get("section", "Чат")
            emoji = SECTION_EMOJI.get(sec, "📌")
            await cb.message.edit_text(
                f"{emoji} <b>{sec}</b>\n\nВыбери команду:",
                parse_mode="HTML",
                reply_markup=commands_in_section_kb(sec),
            )
            return await cb.answer()
        return await cb.answer()

    # business callbacks need connection
    if not conn:
        await cb.answer("Нет подключения", show_alert=True)
        return

    c = Ctx(bot, cb.message, conn)
    od, cd = owner_data(c.owner), chat_data(c.owner, c.chat)
    is_owner = user_id == c.owner
    if is_owner:
        touch(c.owner)

    # --- actions (mostly owner) ---
    if data.startswith("act:"):
        act = data[4:]
        if act == "mutetime":
            if not mute_left(cd):
                await cb.answer("Мута нет", show_alert=True)
            else:
                await cb.answer(f"Мут: {mute_text(cd)}", show_alert=True)
            return
        if not is_owner:
            return await cb.answer("Это не твоя кнопка", show_alert=True)
        if act == "unmute":
            cd.pop("mute", None)
            save()
            await cb.message.edit_text("🔊 Мут снят")
            await cb.answer("Мут снят")
        elif act == "stop":
            from bot.storage import tasks
            for t in list(tasks[c.key]):
                t.cancel()
            tasks[c.key].clear()
            end_game(c.key)
            await cb.answer("Остановлено")
            try:
                await cb.message.edit_text((cb.message.text or "") + "\n⏹ Стоп")
            except Exception:
                pass
        elif act == "untroll":
            cd.pop("troll", None)
            save()
            await cb.message.edit_text("Подколки выключены")
            await cb.answer()
        elif act == "back":
            od["afk"] = None
            save()
            await cb.message.edit_text("👋 Автоответ выключен")
            await cb.answer()
        elif act == "auto_off":
            od["auto_text"] = None
            save()
            await cb.message.edit_text("🔕 .auto выключен")
            await cb.answer()
        elif act == "sleep_off":
            od["sleep"] = None
            save()
            await cb.message.edit_text("Ночной режим выключен")
            await cb.answer()
        elif act == "ai_off":
            od["ai_on"] = False
            save()
            await cb.message.edit_text("ИИ выключен")
            await cb.answer()
        elif act == "filter_off":
            cd.get("words", []).clear()
            save()
            await cb.message.edit_text("Фильтр очищен")
            await cb.answer()
        elif act.endswith("_off"):
            key = act[:-4]
            if key in ("nolinks", "nostickers", "novoice", "antiflood"):
                cd[key] = False
                save()
                await cb.message.edit_text(f"{key}: выкл")
            await cb.answer()
        else:
            await cb.answer()
        return

    # --- again ---
    if data.startswith("again:"):
        if not is_owner:
            return await cb.answer("Это не твоя кнопка", show_alert=True)
        cmd = data[6:]
        await cb.answer()
        # fake command without original message edit issues
        await command(c, cmd, "")
        return

    # --- poll ---
    if data.startswith("poll:"):
        parts = data.split(":")
        if len(parts) != 3:
            return await cb.answer()
        _, pid, idx_s = parts
        poll = polls.get(pid)
        if not poll:
            return await cb.answer("Опрос устарел", show_alert=True)
        if user_id in poll["votes"]:
            return await cb.answer("Ты уже голосовал", show_alert=True)
        idx = int(idx_s)
        if idx < 0 or idx >= len(poll["opts"]):
            return await cb.answer()
        poll["votes"][user_id] = idx
        counts = [0] * len(poll["opts"])
        for v in poll["votes"].values():
            counts[v] += 1
        total = len(poll["votes"])
        lines = [f"📊 {poll['q']}", ""]
        for i, opt in enumerate(poll["opts"]):
            lines.append(f"{opt}: {counts[i]} ({100 * counts[i] // total if total else 0}%)")
        try:
            await cb.message.edit_text("\n".join(lines), reply_markup=cb.message.reply_markup)
        except Exception:
            pass
        await cb.answer("Голос учтён")
        return

    # --- games ---
    if data.startswith("game:"):
        g = active_games.get(c.key)
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""

        if action == "end":
            # owner always can end; in PvP either player can end
            pvp_types = ("ttt", "rps_pvp", "ttt_invite", "rps_invite")
            if not is_owner and (not g or g.get("type") not in pvp_types + ("quiz", "either", "truth", "reaction", "rps")):
                return await cb.answer("Это не твоя кнопка", show_alert=True)
            end_game(c.key)
            try:
                await cb.message.edit_text("🏁 Игра закончена")
            except Exception:
                pass
            return await cb.answer()

        if action == "noop":
            return await cb.answer()

        # ----- TTT invite accept / decline -----
        if action == "ttt_accept":
            if not g or g.get("type") != "ttt_invite":
                return await cb.answer("Приглашение уже неактуально", show_alert=True)
            if time.time() - g.get("at", 0) > 600:
                end_game(c.key)
                return await cb.answer("Приглашение истекло (10 мин)", show_alert=True)
            if is_owner:
                return await cb.answer("Принять должен собеседник 😊", show_alert=True)
            # random first player 50/50
            owner_name = "Владелец"
            opp_name = (cb.from_user.first_name or "Собеседник")[:20]
            if random.random() < 0.5:
                players = {"X": c.owner, "O": user_id}
                names = {"X": owner_name, "O": opp_name}
            else:
                players = {"X": user_id, "O": c.owner}
                names = {"X": opp_name, "O": owner_name}
            game = new_ttt(vs_bot=False, players=players, names=names)
            active_games[c.key] = game
            text = (
                f"🎮 <b>Крестики-нолики</b> — игра началась!\n"
                f"❌ {names['X']}  vs  ⭕ {names['O']}\n"
                f"Сейчас ходит: ❌ <b>{names['X']}</b>"
            )
            await cb.message.edit_text(text, reply_markup=ttt_kb(game["board"]), parse_mode="HTML")
            return await cb.answer("Игра началась! Удачи 🍀")

        if action == "ttt_decline":
            if not g or g.get("type") != "ttt_invite":
                return await cb.answer("Уже неактуально")
            if is_owner:
                return await cb.answer("Отклонить может только собеседник", show_alert=True)
            end_game(c.key)
            await cb.message.edit_text("😔 Приглашение в крестики-нолики отклонено.")
            return await cb.answer()

        # ----- RPS invite accept / decline -----
        if action == "rps_accept":
            if not g or g.get("type") != "rps_invite":
                return await cb.answer("Приглашение уже неактуально", show_alert=True)
            if time.time() - g.get("at", 0) > 600:
                end_game(c.key)
                return await cb.answer("Приглашение истекло (10 мин)", show_alert=True)
            if is_owner:
                return await cb.answer("Принять должен собеседник 😊", show_alert=True)
            opp_name = (cb.from_user.first_name or "Собеседник")[:20]
            active_games[c.key] = {
                "type": "rps_pvp",
                "players": {c.owner: "Владелец", user_id: opp_name},
                "choices": {},
                "at": time.time(),
            }
            await cb.message.edit_text(
                f"✊✌️✋ <b>Камень-ножницы-бумага</b>\n\n"
                f"Оба игрока выбирают ход. Когда оба выберут — покажем результат.\n"
                f"Игроки: Владелец и {opp_name}",
                reply_markup=rps_pvp_kb(),
                parse_mode="HTML",
            )
            return await cb.answer("Игра началась!")

        if action == "rps_decline":
            if not g or g.get("type") != "rps_invite":
                return await cb.answer("Уже неактуально")
            if is_owner:
                return await cb.answer("Отклонить может только собеседник", show_alert=True)
            end_game(c.key)
            await cb.message.edit_text("😔 Приглашение в КНБ отклонено.")
            return await cb.answer()

        if not g:
            return await cb.answer("Уже неактуально", show_alert=True)

        # RPS vs bot
        if action == "rps" and g.get("type") == "rps":
            you = parts[2] if len(parts) > 2 else ""
            items = ["камень", "ножницы", "бумага"]
            emojis = {"камень": "🪨", "ножницы": "✂️", "бумага": "📄"}
            if you not in items:
                return await cb.answer()
            bot_item = random.choice(items)
            d = (items.index(bot_item) - items.index(you)) % 3
            result = ["🤝 Ничья!", "🎉 Победа!", "😢 Проигрыш"][d]
            end_game(c.key)
            await cb.message.edit_text(
                f"{emojis[you]} Ты: <b>{you}</b>\n"
                f"{emojis[bot_item]} Бот: <b>{bot_item}</b>\n\n{result}",
                parse_mode="HTML",
            )
            return await cb.answer()

        # RPS PvP
        if action == "rps_pvp" and g.get("type") == "rps_pvp":
            choice = parts[2] if len(parts) > 2 else ""
            items = ["камень", "ножницы", "бумага"]
            if choice not in items:
                return await cb.answer()
            if user_id not in g["players"]:
                return await cb.answer("Ты не в этой игре", show_alert=True)
            if user_id in g["choices"]:
                return await cb.answer("Ты уже выбрал!", show_alert=True)
            g["choices"][user_id] = choice
            if len(g["choices"]) < 2:
                await cb.answer("Выбор принят, ждём соперника…")
                return
            # both chose
            emojis = {"камень": "🪨", "ножницы": "✂️", "бумага": "📄"}
            uids = list(g["players"].keys())
            a, b = uids[0], uids[1]
            ca, cb_ = g["choices"][a], g["choices"][b]
            d = (items.index(cb_) - items.index(ca)) % 3
            if d == 0:
                res = "🤝 Ничья!"
            elif d == 1:
                res = f"🎉 Победа: <b>{g['players'][a]}</b>!"
            else:
                res = f"🎉 Победа: <b>{g['players'][b]}</b>!"
            end_game(c.key)
            await cb.message.edit_text(
                f"✊✌️✋ <b>Результат</b>\n\n"
                f"{emojis[ca]} {g['players'][a]}: <b>{ca}</b>\n"
                f"{emojis[cb_]} {g['players'][b]}: <b>{cb_}</b>\n\n{res}",
                parse_mode="HTML",
            )
            return await cb.answer()

        # TTT move (bot or PvP)
        if action == "ttt" and g.get("type") == "ttt":
            try:
                idx = int(parts[2])
            except (IndexError, ValueError):
                return await cb.answer()
            board = g["board"]
            if board[idx]:
                return await cb.answer("Клетка занята")
            turn = g["turn"]
            players = g.get("players") or {}
            vs_bot = g.get("vs_bot", True)

            if vs_bot:
                if not is_owner:
                    return await cb.answer("Сейчас ходит владелец (❌)", show_alert=True)
                if turn != "X":
                    return await cb.answer("Не твой ход")
                board[idx] = "X"
            else:
                # PvP: only current player may move
                expected = players.get(turn)
                if expected is None or user_id != expected:
                    who = g.get("names", {}).get(turn, turn)
                    return await cb.answer(f"Сейчас ходит {who}", show_alert=True)
                board[idx] = turn

            w = ttt_winner(board)
            if vs_bot and not w:
                bi = ttt_bot_move(board)
                if bi is not None:
                    board[bi] = "O"
                w = ttt_winner(board)

            names = g.get("names") or {}
            if w == "X":
                end_game(c.key)
                winner = names.get("X", "X")
                await cb.message.edit_text(
                    f"🏆 <b>Победа ❌ {winner}!</b>",
                    reply_markup=ttt_kb(board, finished=True),
                    parse_mode="HTML",
                )
            elif w == "O":
                end_game(c.key)
                winner = names.get("O", "O")
                await cb.message.edit_text(
                    f"🏆 <b>Победа ⭕ {winner}!</b>",
                    reply_markup=ttt_kb(board, finished=True),
                    parse_mode="HTML",
                )
            elif w == "draw":
                end_game(c.key)
                await cb.message.edit_text(
                    "🤝 <b>Ничья!</b>",
                    reply_markup=ttt_kb(board, finished=True),
                    parse_mode="HTML",
                )
            else:
                # switch turn for PvP
                if not vs_bot:
                    g["turn"] = "O" if turn == "X" else "X"
                text = ttt_status(g)
                await cb.message.edit_text(
                    text, reply_markup=ttt_kb(board), parse_mode="HTML",
                )
            return await cb.answer()

        # Blackjack
        if action == "bj" and g.get("type") == "bj":
            if not is_owner:
                return await cb.answer("Это не твоя кнопка", show_alert=True)
            move = parts[2] if len(parts) > 2 else ""
            if move == "hit":
                g["player"].append(g["deck"].pop())
                pv = bj_value(g["player"])
                if pv > 21:
                    end_game(c.key)
                    await cb.message.edit_text(
                        f"🃏 Ты: {bj_str(g['player'])} ({pv}) — перебор!\n"
                        f"Дилер: {bj_str(g['dealer'])} ({bj_value(g['dealer'])})"
                    )
                else:
                    await cb.message.edit_text(
                        f"🃏 Ты: {bj_str(g['player'])} ({pv})\nДилер: {g['dealer'][0]} ?",
                        reply_markup=blackjack_kb(),
                    )
            elif move == "stand":
                while bj_value(g["dealer"]) < 17:
                    g["dealer"].append(g["deck"].pop())
                pv, dv = bj_value(g["player"]), bj_value(g["dealer"])
                if dv > 21 or pv > dv:
                    res = "🎉 Победа!"
                elif pv == dv:
                    res = "🤝 Ничья"
                else:
                    res = "😢 Проигрыш"
                end_game(c.key)
                await cb.message.edit_text(
                    f"🃏 Ты: {bj_str(g['player'])} ({pv})\n"
                    f"Дилер: {bj_str(g['dealer'])} ({dv})\n{res}"
                )
            return await cb.answer()

        # Quiz / capital
        if action == "quiz" and g.get("type") == "quiz":
            idx = int(parts[2])
            correct = idx == g["ans"]
            end_game(c.key)
            mark = "✅ Верно!" if correct else f"❌ Неверно. Ответ: {g['opts'][g['ans']]}"
            await cb.message.edit_text(f"{cb.message.text}\n\n{mark}")
            return await cb.answer()

        # Hangman
        if action == "hm" and g.get("type") == "hm":
            if not is_owner:
                return await cb.answer("Ходит владелец", show_alert=True)
            ch = parts[2]
            if ch in g["used"]:
                return await cb.answer("Уже было")
            g["used"].add(ch)
            if ch in g["word"]:
                g["open"].add(ch)
            else:
                g["lives"] -= 1
            masked = " ".join(c if c in g["open"] else "_" for c in g["word"])
            if set(g["word"]) <= g["open"]:
                end_game(c.key)
                await cb.message.edit_text(f"Победа! Слово: {g['word']}")
            elif g["lives"] <= 0:
                end_game(c.key)
                await cb.message.edit_text(f"Проигрыш. Слово было: {g['word']}")
            else:
                await cb.message.edit_text(
                    f"Виселица\n{masked}\nЖизни: {g['lives']}",
                    reply_markup=hangman_kb(g["used"]),
                )
            return await cb.answer()

        # Riddle
        if action == "riddle" and g.get("type") == "riddle":
            if parts[2] == "show":
                await cb.message.edit_text(
                    f"{cb.message.text}\n\nОтвет: {g['answer']}",
                    reply_markup=riddle_kb(),
                )
            elif parts[2] == "next":
                q, a = random.choice(RIDDLES)
                g["answer"] = a
                await cb.message.edit_text(f"🧩 {q}", reply_markup=riddle_kb())
            return await cb.answer()

        # Truth
        if action == "truth" and g.get("type") == "truth":
            text = random.choice(TRUTH if parts[2] == "t" else DARE)
            await cb.message.edit_text(text, reply_markup=truth_kb())
            return await cb.answer()

        # Either
        if action == "either" and g.get("type") == "either":
            await cb.answer(f"Выбор: вариант {int(parts[2]) + 1}")
            return

        # Reaction
        if action == "reaction" and g.get("type") == "reaction":
            dt = time.time() - g.get("at", time.time())
            end_game(c.key)
            await cb.message.edit_text(f"⚡ Реакция: {dt:.2f} с")
            return await cb.answer()

        await cb.answer("Уже неактуально", show_alert=True)
        return

    await cb.answer()
