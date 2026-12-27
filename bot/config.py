import os
from pathlib import Path
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID") or 0)
# PUBLIC_MODE всегда включён: бот могут подключать любые пользователи (у каждого свои настройки).
# Независимо от местоположения / IP / страны запуска.
PUBLIC_MODE = True
# OWNER_ID — Telegram user ID владельца; для личного чата с ботом он совпадает с chat ID.
TZ_NAME = os.getenv("TZ_NAME") or "Europe/Amsterdam"
TZ = ZoneInfo(TZ_NAME)

DATA_PATH = Path(__file__).resolve().parent.parent / "data.json"

# Прокси для Telegram API (опционально). Позволяет работать из любой страны/сети.
# Примеры: http://user:pass@host:port  или  socks5://host:port
PROXY = (os.getenv("PROXY") or os.getenv("TELEGRAM_PROXY") or "").strip() or None

SPAM_LIMIT = 30
SPAM_PREMIUM_LIMIT = 500
SPAM_DELAY = 0.0001
TROLL_LIMIT = 300
WEBAPP_URL = (os.getenv('WEBAPP_URL') or '').strip()
WEBAPP_HOST = os.getenv('WEBAPP_HOST', '127.0.0.1')
WEBAPP_PORT = int(os.getenv('WEBAPP_PORT') or 8080)
# Пароль отдельного входа в веб-админку (обязательно задайте в .env)
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '').strip()
# 1 — не пускать никого, пока бот не может проверить канал (не админ и т.п.).
# 0 — такой канал временно пропускается, владельцу приходит предупреждение.
SPONSOR_STRICT = (os.getenv("SPONSOR_STRICT") or "0").strip() == "1"

REPLY_COOLDOWN = 600       # пауза между ответами .afk / .sleep в одном чате (сек)
AUTO_IDLE = 120            # сколько секунд владелец молчит, чтобы считаться «не в сети» для .auto
AI_DAILY_LIMIT = 50

AI_API_KEY = os.getenv("AI_API_KEY", "")
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")


def is_allowed(user_id: int) -> bool:
    """Может ли пользователь пользоваться ботом. Всегда разрешено (публичный режим)."""
    return True


# ---------- Оплата ----------
def _int_env(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except ValueError:
        return default


# Реквизиты для оплаты картой (можно переопределить в .env)
CARD_NUMBER = (os.getenv("CARD_NUMBER") or "").replace(" ", "")
CARD_HOLDER = os.getenv("CARD_HOLDER") or ""
CARD_BANK = os.getenv("CARD_BANK") or ""

# Цены в рублях (оплата картой). Цены в Stars — в bot/payments.py (PLANS).
PRICE_RUB = {
    "7d": _int_env("PRICE_RUB_7D", 30),
    "30d": _int_env("PRICE_RUB_30D", 69),
    "forever": _int_env("PRICE_RUB_FOREVER", 159),
}

# Кто проверяет чеки и подтверждает/отклоняет оплату: OWNER_ID + список из .env (через запятую)
PAYMENT_ADMINS = {OWNER_ID} if OWNER_ID else set()
for _x in (os.getenv("PAYMENT_ADMINS") or "").split(","):
    if _x.strip().isdigit():
        PAYMENT_ADMINS.add(int(_x.strip()))

# Что делать со звёздами после оплаты через Telegram Stars:
#   max    — потратить на подарки владельцу почти всю сумму (несколько подарков)
#   single — отправить один самый дорогой подарок, не превышающий сумму
#   off    — ничего не отправлять (звёзды остаются на балансе бота)
STARS_GIFT_MODE = (os.getenv("STARS_GIFT_MODE") or "max").strip().lower()
# Куда отправлять подарки (по умолчанию — владельцу)
STARS_GIFT_TO = _int_env("STARS_GIFT_TO", OWNER_ID)
