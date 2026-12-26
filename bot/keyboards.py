from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, CopyTextButton,
    ReplyKeyboardMarkup, KeyboardButton,
)



def user_main_kb(is_admin=False):
    rows = [
        [KeyboardButton(text="💎 Подписка")],
        [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="🔗 Подключить")],
        [KeyboardButton(text="📚 Функции"), KeyboardButton(text="🛟 Техподдержка")],
    ]
    if is_admin:
        rows.append([KeyboardButton(text="🛠 Админ-панель")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def connect_inline_kb(username):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Скопировать юзернейм", copy_text=CopyTextButton(text=f"@{username}"))],
        [InlineKeyboardButton(text="⚙️ Открыть настройки Telegram", url="tg://settings")],
    ])

def sponsor_kb(channels):
    rows = [[InlineKeyboardButton(text=f"📢 {title}", url=(f"https://t.me/{ch.lstrip('@')}") if ch.startswith('@') else f"https://t.me/{ch}" )] for ch,title in channels]
    rows.append([InlineKeyboardButton(text="🔄 Проверить подписку", callback_data="sponsor:check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def admin_kb():
    from bot.config import WEBAPP_URL
    from aiogram.types import WebAppInfo
    rows = [
        [InlineKeyboardButton(text="📣 Рассылка",callback_data="adm:broadcast"),InlineKeyboardButton(text="👥 Пользователи",callback_data="adm:users:0")],
        [InlineKeyboardButton(text="💬 Все мои чаты",callback_data="adm:chats:0")],
        [InlineKeyboardButton(text="🔎 Найти пользователя",callback_data="adm:find"),InlineKeyboardButton(text="📨 Тикеты",callback_data="adm:tickets:0")],
        [InlineKeyboardButton(text="📢 Спонсоры",callback_data="adm:sponsors")],
        [InlineKeyboardButton(text="💳 Оплаты",callback_data="adm:pay:menu")],
    ]
    if WEBAPP_URL:
        rows.insert(1, [InlineKeyboardButton(text="🌐 Веб-приложение", web_app=WebAppInfo(url=WEBAPP_URL))])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def main_menu_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📚 Функции"), KeyboardButton(text="⚙️ Настройки")],
            [KeyboardButton(text="📊 Статус"), KeyboardButton(text="🚀 Как подключить")],
        ],
        resize_keyboard=True,
    )


SECTION_EMOJI = {
    "Чат": "💬",
    "Автоответ и ИИ": "🤖",
    "Игры": "🎮",
    "Развлечения": "✨",
    "Полезное": "🛠",
}


def sections_kb():
    from bot.commands_registry import SECTIONS
    rows = []
    row = []
    for s in SECTIONS:
        emoji = SECTION_EMOJI.get(s, "📌")
        row.append(InlineKeyboardButton(text=f"{emoji} {s}", callback_data=f"menu:sec:{s}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="🏠 В меню", callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def commands_in_section_kb(section: str):
    from bot.commands_registry import COMMANDS
    names = [n for n, c in COMMANDS.items() if c["section"] == section]
    rows = []
    row = []
    for n in names:
        title = COMMANDS[n].get("title") or n
        short = title if len(title) <= 18 else title[:16] + "…"
        row.append(InlineKeyboardButton(text=f".{n}", callback_data=f"menu:cmd:{n}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([
        InlineKeyboardButton(text="⬅️ Разделы", callback_data="menu:sections"),
        InlineKeyboardButton(text="🏠 В меню", callback_data="menu:home"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def command_card_kb(name: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К разделу", callback_data=f"menu:backsec:{name}")],
        [InlineKeyboardButton(text="📚 Все разделы", callback_data="menu:sections")],
    ])


def support_intro_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Продолжить", callback_data="support:continue")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="support:cancel")],
    ])


def role_duration_kb(uid: int, role_name: str):
    """Кнопки срока роли после выбора самой роли."""
    prefix = f"usr:roledur:{uid}:{role_name}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="1 день", callback_data=f"{prefix}:1d"),
            InlineKeyboardButton(text="3 дня", callback_data=f"{prefix}:3d"),
            InlineKeyboardButton(text="7 дней", callback_data=f"{prefix}:7d"),
        ],
        [
            InlineKeyboardButton(text="30 дней", callback_data=f"{prefix}:30d"),
            InlineKeyboardButton(text="∞ Бессрочно", callback_data=f"{prefix}:forever"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm:user:{uid}")],
    ])


def mute_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔊 Размутить", callback_data="act:unmute"),
        InlineKeyboardButton(text="⏳ Сколько осталось", callback_data="act:mutetime"),
    ]])


def stop_kb(action: str = "stop"):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏹ Стоп", callback_data=f"act:{action}"),
    ]])


def off_kb(action: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Выключить", callback_data=f"act:{action}"),
    ]])


def again_kb(cmd: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔁 Ещё раз", callback_data=f"again:{cmd}"),
    ]])


def rps_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪨 Камень", callback_data="game:rps:камень"),
            InlineKeyboardButton(text="✂️ Ножницы", callback_data="game:rps:ножницы"),
            InlineKeyboardButton(text="📄 Бумага", callback_data="game:rps:бумага"),
        ],
        [InlineKeyboardButton(text="Закончить", callback_data="game:end")],
    ])


def ttt_symbol(cell: str) -> str:
    if cell == "X":
        return "❌"
    if cell == "O":
        return "⭕"
    return "·"


def ttt_kb(board: list, finished: bool = False):
    """board: list of 9 cells '', 'X', 'O'. Pretty ❌/⭕ board."""
    rows = []
    for i in range(3):
        row = []
        for j in range(3):
            idx = i * 3 + j
            cell = board[idx]
            text = ttt_symbol(cell)
            cb = "game:noop" if cell or finished else f"game:ttt:{idx}"
            row.append(InlineKeyboardButton(text=text, callback_data=cb))
        rows.append(row)
    if not finished:
        rows.append([InlineKeyboardButton(text="🏁 Закончить", callback_data="game:end")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ttt_invite_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Принять", callback_data="game:ttt_accept"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data="game:ttt_decline"),
        ],
    ])


def rps_pvp_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🪨 Камень", callback_data="game:rps_pvp:камень"),
            InlineKeyboardButton(text="✂️ Ножницы", callback_data="game:rps_pvp:ножницы"),
            InlineKeyboardButton(text="📄 Бумага", callback_data="game:rps_pvp:бумага"),
        ],
        [InlineKeyboardButton(text="🏁 Закончить", callback_data="game:end")],
    ])


def rps_invite_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Принять", callback_data="game:rps_accept"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data="game:rps_decline"),
        ],
    ])


def game_end_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Закончить", callback_data="game:end"),
    ]])


def blackjack_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Ещё", callback_data="game:bj:hit"),
        InlineKeyboardButton(text="Хватит", callback_data="game:bj:stand"),
        InlineKeyboardButton(text="Закончить", callback_data="game:end"),
    ]])


def poll_kb(poll_id: str, options: list):
    rows = [[InlineKeyboardButton(
        text=opt, callback_data=f"poll:{poll_id}:{i}"
    )] for i, opt in enumerate(options)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def quiz_kb(options: list):
    rows = [[InlineKeyboardButton(
        text=opt, callback_data=f"game:quiz:{i}"
    )] for i, opt in enumerate(options)]
    rows.append([InlineKeyboardButton(text="Закончить", callback_data="game:end")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def hangman_kb(used: set):
    letters = "абвгдежзийклмнопрстуфхцчшщъыьэюя"
    rows = []
    row = []
    for ch in letters:
        if ch in used:
            continue
        row.append(InlineKeyboardButton(text=ch.upper(), callback_data=f"game:hm:{ch}"))
        if len(row) == 7:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="Закончить", callback_data="game:end")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def truth_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Правда", callback_data="game:truth:t"),
            InlineKeyboardButton(text="Действие", callback_data="game:truth:d"),
        ],
        [InlineKeyboardButton(text="Закончить", callback_data="game:end")],
    ])


def either_kb(a: str, b: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=a[:30], callback_data="game:either:0"),
            InlineKeyboardButton(text=b[:30], callback_data="game:either:1"),
        ],
        [InlineKeyboardButton(text="Закончить", callback_data="game:end")],
    ])


def riddle_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Показать ответ", callback_data="game:riddle:show")],
        [
            InlineKeyboardButton(text="Ещё", callback_data="game:riddle:next"),
            InlineKeyboardButton(text="Закончить", callback_data="game:end"),
        ],
    ])


def reaction_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔥 Жми!", callback_data="game:reaction:go"),
    ]])
