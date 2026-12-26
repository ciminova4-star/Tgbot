#!/data/data/com.termux/files/usr/bin/bash
# Запуск бота в Termux / proot-distro (Debian/Ubuntu).
# 1) WEBAPP слушает 127.0.0.1:8080
# 2) cloudflared даёт публичный HTTPS
# 3) URL пишется в .env
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ ! -f .env ]; then
  echo "Скопируй .env.example → .env и заполни BOT_TOKEN, OWNER_ID, ADMIN_PASSWORD"
  exit 1
fi

# venv
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -U pip
  .venv/bin/pip install -r requirements.txt
fi
source .venv/bin/activate

# Порт из .env или 8080
PORT=$(grep -E '^WEBAPP_PORT=' .env | cut -d= -f2 | tr -d ' \r' || true)
PORT=${PORT:-8080}
HOST=$(grep -E '^WEBAPP_HOST=' .env | cut -d= -f2 | tr -d ' \r' || true)
HOST=${HOST:-127.0.0.1}

# Если cloudflared есть — поднимем туннель в фоне и запишем URL
if command -v cloudflared >/dev/null 2>&1; then
  echo "Запуск cloudflared tunnel → http://${HOST}:${PORT}"
  cloudflared tunnel --url "http://${HOST}:${PORT}" --no-autoupdate > /tmp/cf_webapp.log 2>&1 &
  CF_PID=$!
  sleep 3
  # вытащить trycloudflare URL из лога
  for i in 1 2 3 4 5 6 7 8 9 10; do
    URL=$(grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' /tmp/cf_webapp.log | head -1 || true)
    if [ -n "$URL" ]; then break; fi
    sleep 1
  done
  if [ -n "$URL" ]; then
    bash "$ROOT/scripts/update_webapp_url.sh" "$URL"
    echo "Публичный URL: $URL"
  else
    echo "Не удалось получить URL cloudflared. Смотри /tmp/cf_webapp.log"
  fi
else
  echo "cloudflared не найден. Установи: pkg install cloudflared  (Termux)"
  echo "или скачай бинарник с https://github.com/cloudflare/cloudflared/releases"
  echo "WEBAPP_URL нужно прописать вручную в .env (HTTPS обязателен для WebApp)."
fi

echo "Запуск бота..."
exec python bot.py
