import asyncio
import json
import logging
import re
import threading
import time
from collections import defaultdict, deque

from bot.config import DATA_PATH
from bot.userdb import flush_logs

db = {"owners": {}, "reminders": [], "games": {}}
if DATA_PATH.exists():
    try:
        db = json.loads(DATA_PATH.read_text("utf-8"))
        db.setdefault("owners", {})
        db.setdefault("reminders", [])
        db.setdefault("games", {})
    except Exception:
        logging.exception("data.json повреждён, начинаю с чистого листа")

connections: dict = {}
history: dict = defaultdict(lambda: deque(maxlen=200))
tasks: dict = defaultdict(set)
flood: dict = defaultdict(lambda: deque(maxlen=6))
cooldown: dict = {}
active_games: dict = {}  # (owner, chat) -> game state
polls: dict = {}         # poll_id -> state
bot_info = {"username": ""}  # заполняется при старте

FOREVER = -1  # значение cd["mute"] для бессрочного мута


_dirty = False
_write_lock = threading.Lock()


def save():
    """Пометить data.json на сохранение. Пишет flush_loop, не блокируя бота."""
    global _dirty
    _dirty = True


def _take_snapshot():
    global _dirty
    if not _dirty:
        return None
    _dirty = False
    return json.dumps(db, ensure_ascii=False, separators=(",", ":"))


def _write(text):
    with _write_lock:
        tmp = DATA_PATH.with_suffix(".tmp")
        tmp.write_text(text, "utf-8")
        tmp.replace(DATA_PATH)


def flush_data():
    """Синхронная запись — при остановке и перед бэкапом."""
    text = _take_snapshot()
    if text is not None:
        _write(text)


async def flush_loop(interval: float = 2.0):
    global _dirty
    while True:
        await asyncio.sleep(interval)
        try:
            flush_logs()
            text = _take_snapshot()
            if text is not None:
                await asyncio.to_thread(_write, text)
        except Exception:
            _dirty = True
            logging.exception("flush")


def _owner_defaults():
    return {
        "afk": None,
        "sleep": None,
        "auto_text": None,   # .auto текст — отвечать на каждое сообщение, пока владельца нет в сети
        "auto_idle": None,   # сколько секунд молчания = «не в сети» (None → значение из config)
        "last_active": 0,    # когда владелец последний раз что-то писал
        "triggers": {},      # слово -> ответ (.trigger)
        "notes": [],
        "todo": [],
        "trolls": [],
        "ai_on": False,
        "ai_style": "",
        "ai_used_today": 0,
        "ai_day": "",
        "conn_ids": [],
        "chats": {},
    }


def owner_data(owner):
    od = db["owners"].setdefault(str(owner), {})
    for k, v in _owner_defaults().items():
        od.setdefault(k, v)
    # миграция: раньше od["auto"] хранил слова-триггеры
    old = od.pop("auto", None)
    if isinstance(old, dict):
        od["triggers"].update(old)
    return od


def chat_data(owner, chat):
    return owner_data(owner)["chats"].setdefault(str(chat), {})


_last_save = [0.0]


def touch(owner):
    """Владелец что-то сделал в Telegram — считаем, что он в сети."""
    owner_data(owner)["last_active"] = time.time()
    if time.time() - _last_save[0] > 60:
        _last_save[0] = time.time()
        save()


def remember_connection(owner, conn_id, enabled=True):
    ids = owner_data(owner)["conn_ids"]
    if enabled and conn_id not in ids:
        ids.append(conn_id)
    elif not enabled and conn_id in ids:
        ids.remove(conn_id)


# ---------- время ----------

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def duration(s: str, cap: int = 30 * 86400):
    """'30s', '5m', '2h', '1d', '1h30m', '10' (минуты) -> секунды, иначе None."""
    s = (s or "").strip().lower().replace(" ", "")
    if not s:
        return None
    if s.isdecimal():
        s += "m"
    if not re.fullmatch(r"(\d{1,6}[smhdw])+", s):
        return None
    sec = sum(int(n) * _UNITS[u] for n, u in re.findall(r"(\d+)([smhdw])", s))
    return sec if 0 < sec <= cap else None


def fmt_time(sec) -> str:
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parts = []
    if d:
        parts.append(f"{d}д")
    if h:
        parts.append(f"{h}ч")
    if m:
        parts.append(f"{m}м")
    if s or not parts:
        parts.append(f"{s}с")
    return " ".join(parts)


# ---------- мут ----------

def mute_left(cd, now=None):
    """0 — мута нет, float('inf') — навсегда, иначе секунд до конца."""
    v = cd.get("mute")
    if not v:
        return 0
    if v == FOREVER:
        return float("inf")
    left = v - (now or time.time())
    if left <= 0:
        cd.pop("mute", None)
        return 0
    return left


def mute_text(cd) -> str:
    left = mute_left(cd)
    if left == 0:
        return "Мута нет"
    return "бессрочный (до .unmute)" if left == float("inf") else fmt_time(left)
