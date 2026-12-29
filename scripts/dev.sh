#!/usr/bin/env bash
# scripts/dev.sh [PORT] — локальный запуск: uv sync + uvicorn с автоперезагрузкой
set -euo pipefail
cd "$(dirname "$0")/.."
# .env в корне (PORT, DATA_DIR, EVENTS_DIR, PUBLIC_URL, LOG_LEVEL); окружение важнее файла
if [[ -f .env ]]; then set -a; source .env; set +a; fi
PORT="${1:-${PORT:-8000}}"; export PORT
# PUBLIC_URL не подставляем: без него приложение берёт http://localhost:$PORT (для телефонов
# задайте адрес сервера в сети явно)
command -v uv >/dev/null || { echo "uv не найден: https://docs.astral.sh/uv/"; exit 1; }
uv sync
if [[ -n "${PUBLIC_URL:-}" ]]; then
  echo "Приложение: $PUBLIC_URL"
else
  echo "Приложение: http://localhost:$PORT — для телефонов задайте PUBLIC_URL=http://<адрес-сервера>:$PORT"
fi
exec uv run uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --reload
