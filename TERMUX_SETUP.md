# Запуск на телефоне (Termux + Linux / proot-distro)

Telethon / api_id / api_hash **не нужны**. Только Bot API.

## 1. Termux

```bash
pkg update && pkg upgrade
pkg install python git cloudflared
```

Если используешь **proot-distro** (Debian/Ubuntu внутри Termux):

```bash
pkg install proot-distro
proot-distro install debian
proot-distro login debian
# внутри:
apt update && apt install -y python3 python3-venv python3-pip
```

cloudflared удобнее ставить в Termux (`pkg install cloudflared`) и пробрасывать порт.

## 2. Проект

```bash
cd ~
# распакуй архив бота
cd tgbot_stars_personal
cp .env.example .env
nano .env
```

Обязательно заполни:

- `BOT_TOKEN` — от @BotFather
- `OWNER_ID` — твой Telegram ID
- `ADMIN_PASSWORD` — длинный пароль для веб-панели
- `WEBAPP_HOST=127.0.0.1`
- `WEBAPP_PORT=8080`
- `WEBAPP_URL=` — пока пусто, скрипт подставит после туннеля

## 3. Запуск

```bash
chmod +x scripts/*.sh
./scripts/start_termux.sh
```

Скрипт:

1. Создаст venv и поставит зависимости
2. Поднимет cloudflared → публичный HTTPS
3. Запишет URL в `.env` как `WEBAPP_URL`
4. Запустит бота

После старта бот пришлёт тебе в ЛС кнопку **«Открыть админ-панель»** с актуальным URL.

## 4. Если URL сменился (туннель перезапустили)

```bash
./scripts/update_webapp_url.sh https://НОВЫЙ.trycloudflare.com
# и перезапусти бота
```

Кнопка в `/admin` берёт `WEBAPP_URL` из `.env` при каждом запуске.

## 5. Бэкапы

Лежат в папке `backups/` рядом с ботом:

- `users.db` — база пользователей и чатов
- `data.json` — настройки
- `.env` — токены и пароли

Делаются при старте и каждые 6 часов. В веб-панели → **Система** → «Сделать бэкап сейчас».

Скопируй `backups/` на надёжное место (облако / ПК).

## 6. Без cloudflared

Можно любой HTTPS-туннель (ngrok, localtunnel и т.д.), главное:

1. Локально слушает `WEBAPP_HOST:WEBAPP_PORT`
2. Публичный адрес **HTTPS** прописан в `WEBAPP_URL`
3. Перезапуск бота после смены URL
