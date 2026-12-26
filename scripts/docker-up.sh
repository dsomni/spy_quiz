#!/usr/bin/env bash
# scripts/docker-up.sh [PORT] — собрать и запустить в фоне на внешнем порту PORT (по умолчанию 8000)
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-${PORT:-8000}}"; export PORT
# В контейнере адрес в локальной сети определить нельзя — PUBLIC_URL задаём снаружи (адрес хоста).
export PUBLIC_URL="${PUBLIC_URL:-http://localhost:$PORT}"
docker compose up -d --build
echo "Запущено: $PUBLIC_URL"
case "$PUBLIC_URL" in *localhost*|*127.0.0.1*)
  echo "ВНИМАНИЕ: PUBLIC_URL=$PUBLIC_URL — телефоны не откроют QR. Перезапустите с" >&2
  echo "  PUBLIC_URL=http://<адрес-хоста-в-сети>:$PORT scripts/docker-up.sh $PORT" >&2;;
esac
docker compose logs --tail=20 app
