"""Бесплатные внешние сервисы с таймаутом и понятными ошибками."""
import asyncio
import io
import logging
from urllib.parse import quote

import aiohttp

TIMEOUT = aiohttp.ClientTimeout(total=12)

_session: aiohttp.ClientSession | None = None


def _http() -> aiohttp.ClientSession:
    """Общая сессия: не тратим время на новое TLS-соединение при каждом запросе."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=TIMEOUT)
    return _session


async def close_http():
    if _session and not _session.closed:
        await _session.close()


async def _get_json(url: str, params=None):
    async with _http().get(url, params=params) as r:
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}")
        return await r.json()


async def weather(city: str) -> str:
    if not city:
        return "Пример: .weather Москва"
    geo = await _get_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        {"name": city, "count": 1, "language": "ru"},
    )
    results = geo.get("results") or []
    if not results:
        return f"Город «{city}» не найден"
    g = results[0]
    lat, lon = g["latitude"], g["longitude"]
    name = g.get("name", city)
    data = await _get_json(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
            "timezone": "auto",
        },
    )
    cur = data.get("current") or {}
    codes = {
        0: "ясно", 1: "преимущественно ясно", 2: "переменная облачность", 3: "пасмурно",
        45: "туман", 48: "изморозь", 51: "морось", 61: "дождь", 63: "дождь", 65: "ливень",
        71: "снег", 73: "снег", 75: "сильный снег", 80: "ливень", 95: "гроза",
    }
    code = cur.get("weather_code", 0)
    desc = codes.get(code, codes.get(code // 10 * 10, "погода"))
    return (
        f"🌤 {name}\n"
        f"Температура: {cur.get('temperature_2m')}°C\n"
        f"Влажность: {cur.get('relative_humidity_2m')}%\n"
        f"Ветер: {cur.get('wind_speed_10m')} км/ч\n"
        f"{desc}"
    )


async def wiki(query: str) -> str:
    if not query:
        return "Пример: .wiki Python"
    url = (
        "https://ru.wikipedia.org/api/rest_v1/page/summary/"
        + quote(query.replace(" ", "_"))
    )
    try:
        data = await _get_json(url)
    except Exception:
        # fallback search
        search = await _get_json(
            "https://ru.wikipedia.org/w/api.php",
            {
                "action": "opensearch",
                "search": query,
                "limit": 1,
                "namespace": 0,
                "format": "json",
            },
        )
        if not search or len(search) < 2 or not search[1]:
            return "Ничего не найдено"
        title = search[1][0]
        data = await _get_json(
            "https://ru.wikipedia.org/api/rest_v1/page/summary/" + quote(title.replace(" ", "_"))
        )
    extract = (data.get("extract") or "")[:800]
    title = data.get("title") or query
    page = data.get("content_urls", {}).get("desktop", {}).get("page", "")
    text = f"📖 {title}\n\n{extract}"
    if page:
        text += f"\n\n{page}"
    return text or "Пусто"


async def rate(code: str) -> str:
    code = (code or "usd").lower().strip()
    data = await _get_json("https://www.cbr-xml-daily.ru/daily_json.js")
    valutes = data.get("Valute") or {}
    # map common
    key = code.upper()
    if key == "RUB":
        return "1 RUB = 1 RUB 😄"
    info = valutes.get(key)
    if not info:
        # try by CharCode
        for v in valutes.values():
            if v.get("CharCode", "").upper() == key:
                info = v
                break
    if not info:
        return f"Валюта {code} не найдена. Пример: .rate usd"
    value = info["Value"] / info.get("Nominal", 1)
    name = info.get("Name", key)
    return f"💱 {name} ({key}): {value:.4f} ₽"


async def translate(lang: str, text: str) -> str:
    if not lang or not text:
        return "Пример: .tr en привет мир"
    # MyMemory free API
    data = await _get_json(
        "https://api.mymemory.translated.net/get",
        {"q": text[:500], "langpair": f"ru|{lang}" if len(lang) <= 5 else lang},
    )
    translated = (data.get("responseData") or {}).get("translatedText")
    if not translated:
        return "Не удалось перевести"
    return f"🔤 {translated}"


class AIError(Exception):
    """ИИ недоступен: нет ключа, ошибка сервиса, пустой ответ."""


def ai_configured() -> bool:
    from bot.config import AI_API_KEY
    return bool(AI_API_KEY.strip())


async def ai_chat(messages: list, system: str = "") -> str:
    from bot.config import AI_API_KEY, AI_BASE_URL, AI_MODEL
    if not AI_API_KEY.strip():
        raise AIError("ИИ не подключён: добавь AI_API_KEY в .env и перезапусти бота")
    headers = {
        "Authorization": f"Bearer {AI_API_KEY}",
        "Content-Type": "application/json",
    }
    body = {
        "model": AI_MODEL,
        "messages": ([{"role": "system", "content": system}] if system else []) + messages,
        "max_tokens": 600,
        "temperature": 0.7,
    }
    async with _http().post(
        f"{AI_BASE_URL.rstrip('/')}/chat/completions",
        headers=headers,
        json=body,
    ) as r:
        if r.status != 200:
            err = await r.text()
            logging.warning("AI error %s: %s", r.status, err[:200])
            raise AIError("Ошибка ИИ-сервиса. Проверь ключ, модель и лимиты.")
        data = await r.json()
    try:
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        raise AIError("Пустой ответ от ИИ")


def make_qr(text: str) -> bytes:
    import qrcode
    img = qrcode.make(text[:500])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
