"""Обязательные каналы (спонсоры): добавление, проверка подписки, меню админки."""
import asyncio
import html
import logging
import re
import time

from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.config import OWNER_ID, SPONSOR_STRICT
from bot.userdb import add_sponsor, role, sponsors

log = logging.getLogger("sponsors")

_SUB_CACHE: dict[int, tuple[bool, float]] = {}
_SUB_CACHE_TTL = 3600     # 1 час после успешной проверки
_SUB_FAIL_TTL = 30        # после отказа: кнопка «Проверить» всё равно обходит кэш
_ALERTED: dict[str, float] = {}

HELP = (
    "Отправь канал или группу одним из способов:\n"
    "• <code>@username</code> или <code>https://t.me/username</code>\n"
    "• перешли сюда любой пост из канала\n"
    "• приватный: <code>-1001234567890 https://t.me/+приглашение</code>\n\n"
    "Можно несколько, каждый с новой строки. Бота сначала нужно сделать "
    "администратором канала. /cancel — отмена."
)

_USERNAME = re.compile(r"(?:(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?|@)?([A-Za-z]\w{3,31})(?:/\d*)?/?(?:\?\S*)?")
_INVITE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)[\w-]+")


def parse_line(line: str):
    """Строка → (chat_ref, invite_url). chat_ref: '@name', int или None."""
    ref, url = None, ""
    for part in line.split():
        if _INVITE.fullmatch(part):
            url = part if part.startswith("http") else "https://" + part
        elif re.fullmatch(r"-100\d{5,}", part):
            ref = int(part)
        elif m := re.fullmatch(r"(?:https?://)?t\.me/c/(\d+)(?:/\d+)*/?", part):
            ref = int("-100" + m[1])
        elif m := _USERNAME.fullmatch(part):
            ref = "@" + m[1]
        else:
            return None, ""
    return ref, url


async def _add_one(bot, ref, url: str) -> str:
    """Проверить канал и сохранить. Возвращает строку результата."""
    name = html.escape(str(ref))
    try:
        chat = await bot.get_chat(ref)
        me = await bot.get_chat_member(chat.id, bot.id)
    except TelegramAPIError as e:
        return f"❌ {name}: бот не видит этот чат. Добавь его администратором. <i>{html.escape(e.message)}</i>"
    if chat.type == "private":
        return f"❌ {name}: это пользователь, а не канал."
    if me.status not in ("administrator", "creator"):
        return f"❌ {name}: бот не администратор. Назначь его и отправь канал ещё раз."

    key = f"@{chat.username}" if chat.username else str(chat.id)
    if chat.username:
        url = f"https://t.me/{chat.username}"
    else:
        url = url or chat.invite_link or ""
        if not url:
            try:
                url = (await bot.create_chat_invite_link(chat.id)).invite_link
            except TelegramAPIError:
                return (f"❌ {name}: приватный чат без ссылки. Дай боту право приглашать "
                        f"или отправь: <code>{chat.id} https://t.me/+приглашение</code>")
    title = (chat.title or key)[:60]
    add_sponsor(key, title, url)
    return f"✅ {html.escape(title)} добавлен."


async def add_from_message(bot, msg) -> tuple[bool, str]:
    """Разобрать ответ админа. Возвращает (всё добавлено, отчёт)."""
    origin = getattr(msg, "forward_origin", None)
    chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
    if chat is not None:
        items = [(chat.id, "")]
    else:
        items = []
        for line in (msg.text or "").replace(",", "\n").splitlines():
            if not line.strip():
                continue
            ref, url = parse_line(line)
            if ref is None:
                items.append((None, line.strip()))
            else:
                items.append((ref, url))
    if not items:
        return False, "Не понял.\n\n" + HELP

    report, ok = [], True
    for ref, extra in items[:20]:
        if ref is None:
            hint = " Для приватного канала перешли из него пост." if _INVITE.search(extra) else ""
            line = f"❌ Не понял: <code>{html.escape(extra[:80])}</code>.{hint}"
        else:
            line = await _add_one(bot, ref, extra)
        ok = ok and line.startswith("✅")
        report.append(line)
    reset_cache()
    return ok, "\n".join(report)


# ---------- проверка подписки ----------

def reset_cache(uid: int | None = None):
    if uid is None:
        _SUB_CACHE.clear()
    else:
        _SUB_CACHE.pop(uid, None)


def drop_expired(now: float):
    for uid, (ok, ts) in list(_SUB_CACHE.items()):
        if now - ts >= (_SUB_CACHE_TTL if ok else _SUB_FAIL_TTL):
            del _SUB_CACHE[uid]


def _bot_has_no_access(e: Exception) -> bool:
    """Ошибка из-за настройки канала, а не из-за пользователя."""
    if isinstance(e, TelegramForbiddenError):
        return True
    text = str(e).lower()
    return any(s in text for s in (
        "chat not found", "member list is inaccessible", "chat_admin_required", "not a member of the",
    ))


async def _alert_owner(bot, channel: str, error: Exception):
    now = time.time()
    if not OWNER_ID or now - _ALERTED.get(channel, 0) < 3600:
        return
    _ALERTED[channel] = now
    try:
        await bot.send_message(
            OWNER_ID,
            f"⚠️ Не могу проверить подписку на {channel}: {error}\n"
            "Проверь, что бот администратор канала (/admin → Спонсоры → Проверить).",
        )
    except TelegramAPIError:
        log.warning("cannot alert owner about %s", channel)


async def _member_of(bot, channel: str, uid: int):
    """True/False, или None если проверить не получилось не по вине пользователя."""
    chat = int(channel) if channel.lstrip("-").isdigit() else channel
    try:
        m = await bot.get_chat_member(chat, uid)
    except Exception as e:
        log.warning("Проверка подписки на %s для %s не удалась: %s", channel, uid, e)
        if _bot_has_no_access(e):
            await _alert_owner(bot, channel, e)
            return False if SPONSOR_STRICT else None
        return False
    return not (m.status in ("left", "kicked")
                or m.status == "restricted" and not getattr(m, "is_member", True))


async def is_subscribed(bot, uid: int, force: bool = False) -> bool:
    if role(uid) in ("администратор", "владелец"):
        return True
    channels = sponsors()
    if not channels:
        return True
    now = time.time()
    if not force and uid in _SUB_CACHE:
        ok, ts = _SUB_CACHE[uid]
        if now - ts < (_SUB_CACHE_TTL if ok else _SUB_FAIL_TTL):
            return ok
    # все каналы проверяются одновременно
    results = await asyncio.gather(*(_member_of(bot, r["channel"], uid) for r in channels))
    ok = False not in results
    _SUB_CACHE[uid] = (ok, now)
    return ok


def buttons() -> list[tuple[str, str]]:
    """(название, ссылка) для клавиатуры пользователя."""
    out = []
    for r in sponsors():
        url = r["url"] or (f"https://t.me/{r['channel'][1:]}" if r["channel"].startswith("@") else "")
        if url:
            out.append((r["title"], url))
    return out


# ---------- меню админки ----------

def admin_menu() -> tuple[str, InlineKeyboardMarkup]:
    rows, lines = [], []
    for n, r in enumerate(sponsors(), 1):
        lines.append(f"{n}. {html.escape(r['title'])} — <code>{html.escape(r['channel'])}</code>")
        rows.append([InlineKeyboardButton(text=f"🗑 Удалить {n}. {r['title'][:30]}",
                                          callback_data=f"adm:sponsor_del:{r['id']}")])
    rows.append([InlineKeyboardButton(text="➕ Добавить канал", callback_data="adm:sponsor_add")])
    if lines:
        rows.append([InlineKeyboardButton(text="🔍 Проверить доступ бота", callback_data="adm:sponsor_check")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm:menu")])
    text = "📢 <b>Обязательные каналы</b>\n\n" + ("\n".join(lines) or "Список пуст — подписка не требуется.")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def diagnose(bot) -> str:
    async def one(r):
        channel = r["channel"]
        chat = int(channel) if channel.lstrip("-").isdigit() else channel
        try:
            m = await bot.get_chat_member(chat, bot.id)
            good = m.status in ("administrator", "creator")
            status = "✅ работает" if good else "❌ бот не администратор"
        except TelegramAPIError as e:
            status = "❌ " + e.message
        if not (r["url"] or channel.startswith("@")):
            status += " (нет ссылки — добавь заново)"
        return f"{html.escape(r['title'])}: {html.escape(status)}"

    return "\n".join(await asyncio.gather(*(one(r) for r in sponsors()))) or "Список пуст."
