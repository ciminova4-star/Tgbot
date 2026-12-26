#!/data/data/com.termux/files/usr/bin/bash
# Обновить WEBAPP_URL в .env (актуальная ссылка туннеля) и подсказать перезапуск.
# Использование:
#   ./scripts/update_webapp_url.sh https://xxxx.trycloudflare.com
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV="$ROOT/.env"
URL="${1:-}"
if [ -z "$URL" ]; then
  echo "Usage: $0 https://your-public-https-url"
  exit 1
fi
# нормализуем: без хвостового /
URL="${URL%/}"
if [ ! -f "$ENV" ]; then
  echo ".env не найден: $ENV"
  exit 1
fi
if grep -q '^WEBAPP_URL=' "$ENV"; then
  sed -i "s|^WEBAPP_URL=.*|WEBAPP_URL=$URL|" "$ENV"
else
  echo "WEBAPP_URL=$URL" >> "$ENV"
fi
echo "WEBAPP_URL обновлён → $URL"
echo "Перезапусти бота, чтобы кнопка в /admin подхватила новый адрес."
