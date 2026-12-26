"""Оплата Premium: подарок Stars на @Homigg и перевод на карту с проверкой чека.

⭐ Stars (подарок на личный аккаунт)
    Пользователь выбирает тариф → бот показывает инструкцию: отправить подарок
    нужной стоимости (звёзды) на профиль @Homigg.
    После кнопки «Я отправил подарок» заказ уходит на проверку администратору.
    Если бот/админ подтверждает — Premium выдаётся автоматически.
    Без Telethon / api_id / api_hash: проверка через историю, доступную боту,
    или ручная проверка владельцем.

💳 Карта
    Реквизиты → «Я оплатил(а)» → пользователь присылает чек (фото/PDF) →
    чек уходит владельцу с кнопками «Подтвердить» / «Отклонить (с причиной)».
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time
from datetime import datetime

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup,
    LabeledPrice, Message, PreCheckoutQuery,
)

from bot.config import (
    CARD_BANK, CARD_HOLDER, CARD_NUMBER, OWNER_ID, PAYMENT_ADMINS, PRICE_RUB,
    STARS_GIFT_MODE, STARS_GIFT_TO, TZ, is_allowed,
)
from bot.userdb import (
    active_review_order, attach_receipt, begin_receipt, cancel_premium_order,
    confirm_gift_sent, create_premium_order, get_premium_order, get_user, is_blocked, mark_paid,
    orders_by_status, payment_stats, premium_orders_history, reject_order,
    set_gift_result, user_order,
)

log = logging.getLogger("payments")

# --------------------------------------------------------------------------- настройки

PLANS = {
    "7d": {"title": "7 дней", "stars": 15, "days": 7},
    "30d": {"title": "30 дней", "stars": 50, "days": 30},
    "forever": {"title": "Навсегда", "stars": 100, "days": None},
}
STARS_ORDER_TTL = 60 * 60        # счёт в Stars действует 1 час
MAX_RECEIPT_ATTEMPTS = 3         # сколько раз можно присылать чек по одному заказу
MAX_GIFTS_PER_ORDER = 12         # защита от бесконечного цикла в режиме «max»
MAX_RECEIPT_BYTES = 10 * 1024 * 1024

REJECT_REASONS = [
    "Платёж не найден на карте",
    "Сумма перевода не совпадает с заказом",
    "Чек нечитаемый или неполный",
    "Это не чек об оплате",
]

# order_id -> [(chat_id, message_id)] — сообщения с чеком у проверяющих (чтобы убрать кнопки после решения)
REVIEW_MSGS: dict[int, list[tuple[int, int]]] = {}

_esc = html.escape


# --------------------------------------------------------------------------- утилиты

def is_reviewer(uid: int) -> bool:
    return uid in PAYMENT_ADMINS


def fmt_dt(ts) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%d.%m.%Y %H:%M") if ts else "—"


def fmt_card(number: str) -> str:
    return " ".join(number[i:i + 4] for i in range(0, len(number), 4))


def plan_title(plan: str) -> str:
    return PLANS.get(plan, {}).get("title", plan)


def money(amount, currency) -> str:
    return f"{amount} ⭐" if currency == "XTR" else f"{amount} ₽"


def fmt_until(until) -> str:
    if until == "forever":
        return "навсегда"
    if until is None:
        return "доступ не менялся (у тебя особая роль)"
    return "до " + fmt_dt(until)


def mention(uid: int) -> str:
    u = get_user(uid)
    name = (u["first_name"] if u and u["first_name"] else None) or str(uid)
    uname = f" · {_esc(u['username'])}" if u and u["username"] and u["username"] != "-" else ""
    return f'<a href="tg://user?id={uid}">{_esc(name)}</a>{uname} (<code>{uid}</code>)'


def method_title(method: str) -> str:
    return "⭐ Telegram Stars" if method == "stars" else "💳 Банковская карта"


STATUS_TITLES = {
    "pending": "⏳ ожидает оплаты",
    "awaiting_receipt": "📎 ждём чек",
    "review": "🕵️ на проверке",
    "paid": "✅ оплачен",
    "rejected": "❌ отклонён",
    "cancelled": "🚫 отменён",
}


async def _show(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None):
    """Показать текст на месте нажатой кнопки (текст/подпись фото), а при неудаче — новым сообщением."""
    m = cb.message
    if not isinstance(m, Message):
        await cb.bot.send_message(cb.from_user.id, text, parse_mode="HTML", reply_markup=kb)
        return
    try:
        if m.text is not None:
            await m.edit_text(text, parse_mode="HTML", reply_markup=kb)
        else:
            await m.edit_caption(caption=text, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return
        await m.answer(text, parse_mode="HTML", reply_markup=kb)


def _kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def _btn(text, data=None, **kw) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, **kw)


# --------------------------------------------------------------------------- витрина

def plans_text() -> str:
    lines = [
        "💎 <b>Premium · Keroner1k</b>",
        "━━━━━━━━━━━━━━━━━━",
        "Открывает все команды бота: игры, ИИ, автоответы, фильтры, напоминания и многое другое.",
        "",
    ]
    for key, p in PLANS.items():
        lines.append(f"▫️ <b>{p['title']}</b> — {p['stars']} ⭐  ·  {PRICE_RUB[key]} ₽")
    lines += ["", "Выбери тариф 👇"]
    return "\n".join(lines)


def plans_keyboard() -> InlineKeyboardMarkup:
    return _kb(*[
        [_btn(f"{p['title']} · {p['stars']} ⭐ / {PRICE_RUB[k]} ₽", f"pay:plan:{k}")]
        for k, p in PLANS.items()
    ])


async def show_plans(msg: Message):
    from pathlib import Path
    from aiogram.types import FSInputFile
    banner = Path(__file__).resolve().parents[1] / "assets" / "premium.png"
    if banner.exists():
        await msg.answer_photo(
            FSInputFile(banner),
            caption=plans_text(),
            parse_mode="HTML",
            reply_markup=plans_keyboard(),
        )
    else:
        await msg.answer(plans_text(), parse_mode="HTML", reply_markup=plans_keyboard())


def _method_text(plan: str) -> str:
    p = PLANS[plan]
    return (
        f"🧾 <b>Premium · {p['title']}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Выбери способ оплаты:\n\n"
        f"⭐ <b>Telegram Stars</b> — {p['stars']} ⭐\n"
        "   Отправь подарок на @Homigg — бот проверит и выдаст Premium.\n\n"
        f"💳 <b>Банковская карта</b> — {PRICE_RUB[plan]} ₽\n"
        "   Перевод по реквизитам + чек, проверка вручную."
    )


def _method_keyboard(plan: str) -> InlineKeyboardMarkup:
    return _kb(
        [_btn(f"⭐ Подарок Stars · {PLANS[plan]['stars']} ⭐", f"pay:m:stars:{plan}")],
        [_btn(f"💳 Картой · {PRICE_RUB[plan]} ₽", f"pay:m:card:{plan}")],
        [_btn("⬅️ Назад к тарифам", "pay:plans")],
    )


# --------------------------------------------------------------------------- ⭐ Stars (подарок на @Homigg)

STARS_GIFT_USERNAME = "Homigg"


def stars_gift_text(order) -> str:
    stars = order["stars"] or order["amount"]
    return (
        f"⭐ <b>Оплата Stars · заказ #{order['id']}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Тариф: <b>Premium · {plan_title(order['plan'])}</b>\n"
        f"Нужно отправить: <b>{stars} ⭐</b>\n\n"
        f"1️⃣ Открой профиль <b>@{STARS_GIFT_USERNAME}</b> (кнопка ниже).\n"
        f"2️⃣ Нажми «Подарить» / Gift и отправь <b>любой подарок на {stars} ⭐</b>.\n"
        "3️⃣ Вернись сюда и нажми «✅ Я отправил подарок».\n\n"
        "Бот проверит поступление. Если подтвердить автоматически не получится — "
        "заказ уйдёт администратору, тебе придёт уведомление.\n\n"
        "<i>Не отправляй подарок несколько раз по одному заказу.</i>"
    )


def stars_gift_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [InlineKeyboardButton(
            text=f"👤 Открыть @{STARS_GIFT_USERNAME}",
            url=f"https://t.me/{STARS_GIFT_USERNAME}",
        )],
        [_btn("✅ Я отправил подарок", f"pay:gift_sent:{order_id}")],
        [_btn("🛟 Поддержка", "support:continue"), _btn("✖️ Отменить", f"pay:cancel:{order_id}")],
    )


async def _start_stars(cb: CallbackQuery, bot, plan: str):
    uid = cb.from_user.id
    stars = PLANS[plan]["stars"]
    order_id = create_premium_order(uid, plan, "stars", stars, "XTR", stars=stars)
    if order_id is None:
        return await cb.answer("Твой заказ ещё на проверке — дождись решения.", show_alert=True)
    order = get_premium_order(order_id)
    await _show(cb, stars_gift_text(order), stars_gift_keyboard(order_id))
    await cb.answer()


def _parse_payload(payload: str):
    if payload and payload.startswith("order:") and payload[6:].isdigit():
        return get_premium_order(int(payload[6:]))
    return None


async def on_pre_checkout(q: PreCheckoutQuery):
    """Telegram спрашивает «можно ли списывать?» — отвечаем строго за 10 секунд."""
    err = None
    try:
        order = _parse_payload(q.invoice_payload)
        if not order or order["user_id"] != q.from_user.id or order["method"] != "stars":
            err = "Заказ не найден. Создай новый в разделе «💎 Подписка»."
        elif is_blocked(q.from_user.id):
            err = "Доступ ограничен."
        elif order["status"] != "pending":
            err = "Этот заказ уже оплачен или отменён. Создай новый в разделе «💎 Подписка»."
        elif q.currency != "XTR" or q.total_amount != order["amount"]:
            err = "Сумма счёта не совпадает с заказом. Создай новый заказ."
        elif time.time() - order["created"] > STARS_ORDER_TTL:
            err = "Счёт устарел. Создай новый в разделе «💎 Подписка»."
    except Exception:
        log.exception("pre_checkout")
        err = "Временная ошибка. Попробуй ещё раз через минуту."
    await q.answer(ok=err is None, error_message=err)


def plan_gifts(gifts, stars: int, mode: str):
    """Выбор подарков под сумму. gifts — объекты с .id/.star_count/.remaining_count/.is_premium."""
    usable = [
        g for g in gifts
        if g.star_count and g.star_count <= stars
        and not getattr(g, "is_premium", None)
        and (getattr(g, "remaining_count", None) is None or g.remaining_count > 0)
        and (getattr(g, "personal_remaining_count", None) is None or g.personal_remaining_count > 0)
    ]
    usable.sort(key=lambda g: g.star_count, reverse=True)
    if not usable or mode == "off":
        return []
    if mode == "single":
        return [usable[0]]
    chosen, left = [], stars
    while len(chosen) < MAX_GIFTS_PER_ORDER:
        pick = next((g for g in usable if g.star_count <= left), None)
        if not pick:
            break
        chosen.append(pick)
        left -= pick.star_count
    return chosen


async def send_gifts(bot, order, already_spent: int = 0):
    """Отправляет владельцу подарки на сумму оплаты. Возвращает (status, info_dict)."""
    target = STARS_GIFT_TO
    stars = order["amount"]
    info = {"spent": already_spent, "sent": [], "error": ""}
    if STARS_GIFT_MODE == "off" or not target:
        set_gift_result(order["id"], "skipped", json.dumps(info))
        return "skipped", info
    budget = stars - already_spent
    try:
        available = (await bot.get_available_gifts()).gifts
    except TelegramAPIError as e:
        info["error"] = f"getAvailableGifts: {e}"
        set_gift_result(order["id"], "failed", json.dumps(info, ensure_ascii=False))
        return "failed", info
    chosen = plan_gifts(available, budget, STARS_GIFT_MODE)
    if not chosen:
        info["error"] = "нет доступных подарков на эту сумму"
        set_gift_result(order["id"], "failed", json.dumps(info, ensure_ascii=False))
        return "failed", info
    text = f"Заказ #{order['id']} · Premium {plan_title(order['plan'])}"[:128]
    for g in chosen:
        try:
            await bot.send_gift(gift_id=g.id, user_id=target, text=text)
        except TelegramAPIError as e:
            info["error"] = str(e)[:300]
            break
        info["sent"].append(g.star_count)
        info["spent"] += g.star_count
        await asyncio.sleep(0.4)
    if info["error"]:
        status = "partial" if info["sent"] else "failed"
    else:
        status = "sent"
    set_gift_result(order["id"], status, json.dumps(info, ensure_ascii=False))
    return status, info


def _gift_line(status: str, info: dict, stars: int) -> str:
    sent = " + ".join(str(x) for x in info.get("sent", []))
    left = stars - info.get("spent", 0)
    if status == "sent":
        tail = f" Остаток {left} ⭐ — на балансе бота." if left > 0 else ""
        return f"🎁 Подарки отправлены тебе: {sent} ⭐.{tail}"
    if status == "partial":
        return f"🎁 Отправлено частично: {sent} ⭐. Ошибка: <code>{_esc(info.get('error', ''))}</code>"
    if status == "skipped":
        return "🎁 Подарки отключены (STARS_GIFT_MODE=off) — звёзды на балансе бота."
    return f"🎁 Подарок не отправлен: <code>{_esc(info.get('error', 'неизвестная ошибка'))}</code>\nЗвёзды остались на балансе бота."


async def _bot_balance(bot) -> str:
    try:
        return f"{(await bot.get_my_star_balance()).amount} ⭐"
    except Exception:
        return "—"


async def notify_reviewers(bot, text: str, kb=None):
    for rid in PAYMENT_ADMINS:
        try:
            await bot.send_message(rid, text, parse_mode="HTML", reply_markup=kb)
        except TelegramAPIError:
            log.warning("cannot notify %s", rid)


async def on_successful_payment(msg: Message, bot):
    sp = msg.successful_payment
    uid = msg.from_user.id
    if sp.currency != "XTR":
        return
    order = _parse_payload(sp.invoice_payload)
    charge = sp.telegram_payment_charge_id

    async def refund(reason: str):
        try:
            await bot.refund_star_payment(user_id=uid, telegram_payment_charge_id=charge)
            await bot.send_message(uid, f"↩️ Платёж вернули: {reason}\nЗвёзды вернутся на твой баланс.")
            await notify_reviewers(bot, f"↩️ Автовозврат {sp.total_amount} ⭐ от {mention(uid)}: {reason}\n<code>{_esc(charge)}</code>")
        except TelegramAPIError:
            log.exception("refund failed")
            await notify_reviewers(bot, f"🚨 <b>Платёж без заказа!</b> {sp.total_amount} ⭐ от {mention(uid)}\n"
                                        f"Причина: {_esc(reason)}\nCharge: <code>{_esc(charge)}</code>\n"
                                        "Автовозврат не удался — верни вручную.")

    if not order or order["user_id"] != uid or order["amount"] != sp.total_amount:
        return await refund("заказ не найден или сумма не совпала")

    ok, reason, until = mark_paid(order["id"], transaction_id=charge, sender_id=uid, note="telegram stars")
    if not ok:
        if reason == "duplicate_transaction":
            return
        return await refund(f"не удалось активировать заказ ({reason})")

    await msg.answer(
        "✅ <b>Оплата прошла успешно!</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Заказ #{order['id']} · Premium {plan_title(order['plan'])}\n"
        f"💎 Premium {fmt_until(until)}\n\n"
        "Спасибо за поддержку! Открой «📚 Функции» — всё уже доступно.",
        parse_mode="HTML",
    )
    status, info = await send_gifts(bot, order)
    balance = await _bot_balance(bot)
    await notify_reviewers(
        bot,
        "⭐ <b>Оплата Stars получена</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"Заказ #{order['id']} · Premium {plan_title(order['plan'])}\n"
        f"Покупатель: {mention(uid)}\nСумма: <b>{order['amount']} ⭐</b>\n\n"
        f"{_gift_line(status, info, order['amount'])}\n"
        f"Баланс бота: {balance}",
        kb=_kb([_btn("🎁 Повторить отправку подарка", f"pay:gift:{order['id']}")]) if status in ("failed", "partial") else None,
    )


# --------------------------------------------------------------------------- 💳 Карта

def card_text(order) -> str:
    amount = order["amount"]
    bank = f"\n🏦 Банк: <b>{_esc(CARD_BANK)}</b>" if CARD_BANK else ""
    return (
        f"💳 <b>Оплата картой</b> · заказ #{order['id']}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Тариф: <b>Premium · {plan_title(order['plan'])}</b>\n"
        f"К оплате: <b>{amount} ₽</b>\n\n"
        "<b>Реквизиты</b>\n"
        f"💳 Карта: <code>{fmt_card(CARD_NUMBER)}</code>\n"
        f"👤 Получатель: <b>{_esc(CARD_HOLDER)}</b>{bank}\n\n"
        f"1️⃣ Переведи ровно <b>{amount} ₽</b> на эту карту.\n"
        "2️⃣ Нажми «✅ Я оплатил(а)» и отправь чек — скриншот или PDF из банковского приложения.\n"
        "3️⃣ Я проверю платёж и включу Premium. Результат придёт сюда.\n\n"
        "<i>Если банк позволяет, укажи в комментарии номер заказа.</i>"
    )


def card_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [InlineKeyboardButton(text="📋 Скопировать номер карты", copy_text=CopyTextButton(text=CARD_NUMBER))],
        [_btn("✅ Я оплатил(а)", f"pay:paid:{order_id}")],
        [_btn("🛟 Поддержка", "support:continue"), _btn("✖️ Отменить", f"pay:cancel:{order_id}")],
    )


async def _start_card(cb: CallbackQuery, bot, plan: str):
    uid = cb.from_user.id
    order_id = create_premium_order(uid, plan, "card", PRICE_RUB[plan], "RUB")
    if order_id is None:
        return await cb.answer("Твой чек ещё на проверке — дождись решения.", show_alert=True)
    await _show(cb, card_text(get_premium_order(order_id)), card_keyboard(order_id))
    await cb.answer()


RECEIPT_PROMPT = (
    "🧾 <b>Отправь чек</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "Пришли <b>следующим сообщением</b> скриншот (фото) или PDF-файл чека.\n"
    "На нём должны быть видны <b>сумма</b>, <b>дата</b> и <b>получатель</b>."
)


async def _ask_receipt(cb: CallbackQuery, bot, order):
    await bot.send_message(
        cb.from_user.id, RECEIPT_PROMPT, parse_mode="HTML",
        reply_markup=_kb([_btn("✖️ Отменить заказ", f"pay:cancel:{order['id']}")]),
    )


def _extract_receipt(msg: Message):
    """(file_id, kind) или None, если вложение не подходит."""
    if msg.photo:
        return msg.photo[-1].file_id, "photo"
    d = msg.document
    if d and ((d.mime_type or "").startswith("image/") or d.mime_type == "application/pdf"):
        if d.file_size and d.file_size > MAX_RECEIPT_BYTES:
            return None
        return d.file_id, "document"
    return None


async def handle_receipt(msg: Message, bot) -> bool:
    """Вызывается для вложений в личке. True — сообщение обработано как чек (или отклонено с подсказкой)."""
    if not (msg.photo or msg.document):
        return False
    uid = msg.from_user.id
    order = user_order(uid, ("awaiting_receipt",))
    if not order:
        if active_review_order(uid):
            await msg.answer("⏳ Твой чек уже на проверке. Я напишу, как только будет решение.")
            return True
        return False
    got = _extract_receipt(msg)
    if not got:
        await msg.answer("⚠️ Нужен скриншот/фото или PDF (до 10 МБ). Попробуй ещё раз.")
        return True
    file_id, kind = got
    if not attach_receipt(order["id"], file_id, kind):
        await msg.answer("Этот заказ уже обработан.")
        return True
    await msg.answer(
        "✅ <b>Чек получен!</b>\n"
        f"Заказ #{order['id']} отправлен на проверку. Обычно это занимает немного времени — "
        "я напишу тебе сразу после решения.",
        parse_mode="HTML",
    )
    await send_for_review(bot, get_premium_order(order["id"]))
    return True


def review_caption(order, extra: str = "") -> str:
    if order["method"] == "stars":
        stars = order["stars"] or order["amount"]
        return (
            f"⭐ <b>Подарок Stars на проверку · заказ #{order['id']}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"Покупатель: {mention(order['user_id'])}\n"
            f"Тариф: <b>Premium · {plan_title(order['plan'])}</b>\n"
            f"Ожидаемая сумма: <b>{stars} ⭐</b>\n"
            f"Куда: профиль <b>@{STARS_GIFT_USERNAME}</b>\n"
            f"Заявлено: {fmt_dt(order['updated'])}\n"
            "Проверь входящие подарки/звёзды в аккаунте @Homigg и подтверди или отклони."
            + extra
        )
    return (
        f"🧾 <b>Чек на проверку · заказ #{order['id']}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Покупатель: {mention(order['user_id'])}\n"
        f"Тариф: <b>Premium · {plan_title(order['plan'])}</b>\n"
        f"Ожидаемая сумма: <b>{order['amount']} ₽</b>\n"
        f"Карта: <code>{fmt_card(CARD_NUMBER)}</code>\n"
        f"Отправлен: {fmt_dt(order['updated'])} · попытка {order['attempts']}/{MAX_RECEIPT_ATTEMPTS}"
        + extra
    )


def review_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return _kb([_btn("✅ Подтвердить", f"pay:ok:{order_id}"), _btn("❌ Отклонить", f"pay:no:{order_id}")])


async def _send_receipt_to(bot, chat_id: int, order):
    caption, kb = review_caption(order), review_keyboard(order["id"])
    if order["method"] == "stars" or not order.get("receipt_file_id"):
        return await bot.send_message(chat_id, caption, parse_mode="HTML", reply_markup=kb)
    send = bot.send_photo if order["receipt_kind"] == "photo" else bot.send_document
    kwargs = {"photo" if order["receipt_kind"] == "photo" else "document": order["receipt_file_id"]}
    return await send(chat_id, caption=caption, parse_mode="HTML", reply_markup=kb, **kwargs)


async def send_for_review(bot, order):
    delivered = 0
    REVIEW_MSGS[order["id"]] = []
    for rid in PAYMENT_ADMINS:
        try:
            m = await _send_receipt_to(bot, rid, order)
            REVIEW_MSGS[order["id"]].append((rid, m.message_id))
            delivered += 1
        except TelegramAPIError:
            log.exception("cannot deliver receipt to %s", rid)
    if not delivered:
        log.error("receipt of order %s was not delivered to any reviewer", order["id"])


async def _finish_review_messages(bot, order_id: int, verdict: str, order):
    """Убирает кнопки у всех копий чека/уведомления и дописывает вердикт."""
    text = review_caption(order, f"\n\n{verdict}")
    for chat_id, mid in REVIEW_MSGS.pop(order_id, []):
        try:
            if order["method"] == "stars" or not order.get("receipt_file_id"):
                await bot.edit_message_text(
                    chat_id=chat_id, message_id=mid, text=text,
                    parse_mode="HTML", reply_markup=None,
                )
            else:
                await bot.edit_message_caption(
                    chat_id=chat_id, message_id=mid, parse_mode="HTML",
                    caption=text, reply_markup=None,
                )
        except TelegramAPIError:
            pass


async def _approve(cb: CallbackQuery, bot, order_id: int):
    order = get_premium_order(order_id)
    if not order or order["method"] not in ("card", "stars"):
        return await cb.answer("Заказ не найден", show_alert=True)
    note = f"{order['method']}: подтвердил {cb.from_user.id}"
    ok, reason, until = mark_paid(order_id, note=note)
    if not ok:
        await _finish_review_messages(bot, order_id, f"ℹ️ Уже обработан ({STATUS_TITLES.get(order['status'], order['status'])})", order)
        return await cb.answer("Заказ уже обработан", show_alert=True)
    order = get_premium_order(order_id)
    try:
        await bot.send_message(
            order["user_id"],
            "✅ <b>Оплата подтверждена!</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Заказ #{order_id} · Premium {plan_title(order['plan'])}\n"
            f"💎 Premium {fmt_until(until)}\n\nСпасибо! Открой «📚 Функции» — всё уже доступно.",
            parse_mode="HTML",
        )
    except TelegramAPIError:
        log.warning("cannot notify user %s", order["user_id"])
    verdict = f"✅ Подтверждено · {_esc(cb.from_user.full_name)} · {fmt_dt(time.time())}"
    await _finish_review_messages(bot, order_id, verdict, order)
    if isinstance(cb.message, Message):
        try:
            text = review_caption(order, f"\n\n{verdict}")
            if order["method"] == "stars" or not order.get("receipt_file_id"):
                await cb.message.edit_text(text=text, parse_mode="HTML", reply_markup=None)
            else:
                await cb.message.edit_caption(caption=text, parse_mode="HTML", reply_markup=None)
        except TelegramAPIError:
            pass
    await cb.answer("Premium выдан")


async def _reject_menu(cb: CallbackQuery, order_id: int):
    order = get_premium_order(order_id)
    if not order or order["status"] != "review":
        return await cb.answer("Заказ уже обработан", show_alert=True)
    rows = [[_btn(r, f"pay:rr:{order_id}:{i}")] for i, r in enumerate(REJECT_REASONS)]
    rows.append([_btn("✍️ Написать свою причину", f"pay:rr:{order_id}:x")])
    rows.append([_btn("⬅️ Назад", f"pay:back:{order_id}")])
    try:
        await cb.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except TelegramAPIError:
        pass
    await cb.answer("Выбери причину отказа")


async def _do_reject(bot, order_id: int, reason: str, who) -> bool:
    order = get_premium_order(order_id)
    if not order or not reject_order(order_id, reason):
        return False
    order = get_premium_order(order_id)
    left = MAX_RECEIPT_ATTEMPTS - order["attempts"]
    rows = []
    if left > 0:
        rows.append([_btn(f"📎 Отправить чек заново ({left})", f"pay:retry:{order_id}")])
    rows.append([_btn("🛟 Написать в поддержку", "pay:support")])
    rows.append([_btn("✖️ Отменить заказ", f"pay:cancel:{order_id}")])
    try:
        await bot.send_message(
            order["user_id"],
            "❌ <b>Оплата не подтверждена</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Заказ #{order_id} · Premium {plan_title(order['plan'])}\n\n"
            f"<b>Причина:</b> {_esc(reason)}\n\n"
            "Если ты уже оплатил(а) — отправь корректный чек заново или напиши в поддержку.",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
    except TelegramAPIError:
        log.warning("cannot notify user %s", order["user_id"])
    verdict = f"❌ Отклонено · {_esc(who)} · {fmt_dt(time.time())}\nПричина: {_esc(reason)}"
    await _finish_review_messages(bot, order_id, verdict, order)
    return True


async def handle_reject_reason_text(msg: Message, bot, order_id: int):
    """Проверяющий прислал свою причину текстом."""
    reason = (msg.text or "").strip()
    if not reason or len(reason) > 500:
        await msg.answer("Причина — текст до 500 символов. Попробуй ещё раз или /cancel.")
        return False
    if await _do_reject(bot, order_id, reason, msg.from_user.full_name):
        await msg.answer(f"❌ Заказ #{order_id} отклонён. Пользователю отправлена причина.")
    else:
        await msg.answer("Заказ уже обработан.")
    return True


# --------------------------------------------------------------------------- админ-панель

def admin_menu_text() -> str:
    rows, review, gifts = payment_stats()
    return (
        "💳 <b>Оплаты</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"🧾 Чеков на проверке: <b>{review}</b>\n"
        f"🎁 Подарков с ошибкой: <b>{gifts}</b>\n\n"
        f"Реквизиты: <code>{fmt_card(CARD_NUMBER)}</code> · {_esc(CARD_HOLDER)}\n"
        f"Режим подарков за Stars: <b>{_esc(STARS_GIFT_MODE)}</b>"
    )


def admin_menu_kb() -> InlineKeyboardMarkup:
    return _kb(
        [_btn("🧾 Чеки на проверке", "adm:pay:review")],
        [_btn("📜 История", "adm:pay:history"), _btn("📊 Статистика", "adm:pay:stats")],
        [_btn("🎁 Неотправленные подарки", "adm:pay:gifts")],
        [_btn("⬅️ В админ-панель", "adm:pay:back")],
    )


def format_history() -> str:
    rows = premium_orders_history(15)
    if not rows:
        return "История оплат пока пуста."
    lines = ["📜 <b>Последние заказы</b>", ""]
    for r in rows:
        lines.append(
            f"#{r['id']} · {STATUS_TITLES.get(r['status'], r['status'])} · {money(r['amount'], r['currency'])} · "
            f"{plan_title(r['plan'])} · <code>{r['user_id']}</code>"
        )
    return "\n".join(lines)


async def admin_callback(cb: CallbackQuery, bot, parts: list[str]):
    """adm:pay:<action>. Доступ (админ/владелец) уже проверен в callbacks.py."""
    action = parts[2] if len(parts) > 2 else "menu"
    back = _kb([_btn("⬅️ Назад", "adm:pay:menu")])
    if action == "back":
        from bot.keyboards import admin_kb
        await _show(cb, "🛠 <b>Панель администратора</b>", admin_kb())
    elif action == "menu":
        await _show(cb, admin_menu_text(), admin_menu_kb())
    elif action == "review":
        rows = orders_by_status(("review",))
        btns = [[_btn(f"#{r['id']} · {r['amount']} ₽ · {plan_title(r['plan'])} · {r['user_id']}", f"pay:view:{r['id']}")] for r in rows]
        btns.append([_btn("⬅️ Назад", "adm:pay:menu")])
        await _show(cb, "🧾 <b>Чеки на проверке</b>\nНажми на заказ — пришлю чек с кнопками." if rows else "✅ Чеков на проверке нет.",
                    InlineKeyboardMarkup(inline_keyboard=btns))
    elif action == "history":
        await _show(cb, format_history(), back)
    elif action == "stats":
        rows, review, _ = payment_stats()
        lines = ["📊 <b>Статистика оплат</b>", ""]
        for r in rows:
            lines.append(f"{method_title(r['method'])}: {r['n']} шт. на <b>{money(r['s'], r['currency'])}</b>")
        if not rows:
            lines.append("Оплаченных заказов пока нет.")
        lines += ["", f"На проверке: {review}", f"Баланс бота (Stars): <b>{await _bot_balance(bot)}</b>"]
        await _show(cb, "\n".join(lines), back)
    elif action == "gifts":
        rows = [r for r in orders_by_status(("paid",), 200) if r["method"] == "stars" and r["gift_status"] in ("failed", "partial")]
        btns = [[_btn(f"🎁 #{r['id']} · {r['amount']} ⭐ · {r['gift_status']}", f"pay:gift:{r['id']}")] for r in rows[:20]]
        btns.append([_btn("⬅️ Назад", "adm:pay:menu")])
        await _show(cb, "🎁 <b>Нажми, чтобы повторить отправку подарка</b>" if rows else "✅ Все подарки отправлены.",
                    InlineKeyboardMarkup(inline_keyboard=btns))
    return await cb.answer()


# --------------------------------------------------------------------------- роутер callback'ов pay:*

async def handle_callback(cb: CallbackQuery, bot) -> bool:
    data = cb.data or ""
    if not data.startswith("pay:"):
        return False
    uid = cb.from_user.id
    parts = data.split(":")
    act = parts[1] if len(parts) > 1 else ""

    # --- действия проверяющего (владелец) ---
    if act in ("ok", "no", "rr", "back", "view", "gift"):
        if not is_reviewer(uid):
            await cb.answer("Недостаточно прав", show_alert=True)
            return True
        oid = int(parts[2])
        if act == "ok":
            await _approve(cb, bot, oid)
        elif act == "no":
            await _reject_menu(cb, oid)
        elif act == "back":
            try:
                await cb.message.edit_reply_markup(reply_markup=review_keyboard(oid))
            except TelegramAPIError:
                pass
            await cb.answer()
        elif act == "rr":
            choice = parts[3]
            order = get_premium_order(oid)
            if not order or order["status"] != "review":
                await cb.answer("Заказ уже обработан", show_alert=True)
            elif choice == "x":
                from bot.handlers.private import PENDING
                PENDING[uid] = {"kind": "reject_reason", "order": oid}
                await bot.send_message(uid, f"✍️ Напиши причину отказа по заказу #{oid} одним сообщением (до 500 символов). /cancel — отмена.")
                await cb.answer()
            else:
                reason = REJECT_REASONS[int(choice)]
                if await _do_reject(bot, oid, reason, cb.from_user.full_name):
                    await cb.answer("Отклонено, пользователь уведомлён")
                else:
                    await cb.answer("Заказ уже обработан", show_alert=True)
        elif act == "view":
            order = get_premium_order(oid)
            if not order or order["status"] != "review":
                await cb.answer("Заказ уже обработан", show_alert=True)
            else:
                m = await _send_receipt_to(bot, uid, order)
                REVIEW_MSGS.setdefault(oid, []).append((uid, m.message_id))
                await cb.answer()
        elif act == "gift":
            order = get_premium_order(oid)
            if not order or order["method"] != "stars" or order["status"] != "paid":
                await cb.answer("Нечего отправлять", show_alert=True)
                return True
            try:
                spent = json.loads(order["gift_note"] or "{}").get("spent", 0)
            except ValueError:
                spent = 0
            status, info = await send_gifts(bot, order, already_spent=spent)
            await bot.send_message(uid, f"Заказ #{oid}\n{_gift_line(status, info, order['amount'])}", parse_mode="HTML")
            await cb.answer("Готово" if status == "sent" else "Не получилось", show_alert=status != "sent")
        return True

    # --- действия покупателя ---
    if is_blocked(uid) or not is_allowed(uid):
        await cb.answer("Доступ ограничен", show_alert=True)
        return True

    if act == "plans":
        await _show(cb, plans_text(), plans_keyboard())
        await cb.answer()
    elif act == "plan" and parts[2] in PLANS:
        await _show(cb, _method_text(parts[2]), _method_keyboard(parts[2]))
        await cb.answer()
    elif act == "m" and len(parts) > 3 and parts[3] in PLANS:
        if parts[2] == "stars":
            await _start_stars(cb, bot, parts[3])
        elif parts[2] == "card":
            await _start_card(cb, bot, parts[3])
        else:
            await cb.answer("Неизвестный способ", show_alert=True)
    elif act == "gift_sent":
        order = get_premium_order(int(parts[2]))
        if not order or order["user_id"] != uid or order["method"] != "stars":
            await cb.answer("Заказ не найден", show_alert=True)
        elif order["status"] == "review":
            await cb.answer("Уже на проверке — дождись ответа.", show_alert=True)
        elif order["status"] == "paid":
            await cb.answer("Заказ уже оплачен ✅", show_alert=True)
        elif confirm_gift_sent(order["id"], uid):
            order = get_premium_order(order["id"])
            await _show(
                cb,
                "⏳ <b>Подарок заявлен</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"Заказ #{order['id']} · Premium {plan_title(order['plan'])}\n\n"
                "Бот проверяет поступление. Если автоматически подтвердить не удалось — "
                "заказ уйдёт администратору, а ты получишь уведомление.\n"
                "Пожалуйста, подожди. Повторно отправлять подарок не нужно.",
                None,
            )
            await send_for_review(bot, order)
            await cb.answer("Отправлено на проверку")
        else:
            await cb.answer("Заказ недоступен (отменён). Создай новый.", show_alert=True)
    elif act in ("paid", "retry"):
        order = get_premium_order(int(parts[2]))
        if not order or order["user_id"] != uid or order["method"] != "card":
            await cb.answer("Заказ не найден", show_alert=True)
        elif order["status"] == "review":
            await cb.answer("Чек уже на проверке — дождись ответа.", show_alert=True)
        elif order["status"] == "paid":
            await cb.answer("Заказ уже оплачен ✅", show_alert=True)
        elif act == "retry" and order["attempts"] >= MAX_RECEIPT_ATTEMPTS:
            await cb.answer("Лимит попыток исчерпан — напиши в поддержку.", show_alert=True)
        elif begin_receipt(order["id"], uid):
            await _ask_receipt(cb, bot, order)
            await cb.answer("Жду чек")
        else:
            await cb.answer("Заказ недоступен (отменён). Создай новый.", show_alert=True)
    elif act == "cancel":
        oid = int(parts[2])
        if cancel_premium_order(oid, uid):
            try:
                if isinstance(cb.message, Message):
                    await cb.message.delete()
            except TelegramAPIError:
                pass
            await bot.send_message(uid, f"✖️ Заказ #{oid} отменён. Новый можно создать в разделе «💎 Подписка».")
            await cb.answer("Заказ отменён")
        else:
            await cb.answer("Заказ уже оплачен, на проверке или отменён.", show_alert=True)
    elif act == "support":
        from bot.handlers.private import PENDING
        PENDING[uid] = {"kind": "ticket"}
        await bot.send_message(uid, "Опиши проблему одним сообщением — это создаст обращение в поддержку. /cancel — отмена.")
        await cb.answer()
    else:
        await cb.answer()
    return True


def awaiting_receipt_hint(uid: int):
    """Текст-подсказка для пользователя, который должен прислать чек, но пишет текст."""
    o = user_order(uid, ("awaiting_receipt",))
    return RECEIPT_PROMPT if o else None
