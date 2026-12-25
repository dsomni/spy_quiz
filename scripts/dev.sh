#!/usr/bin/env bash
# scripts/dev.sh [PORT] — локальный запуск: uv sync + uvicorn с автоперезагрузкой
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-${PORT:-8000}}"; export PORT
export PUBLIC_URL="${PUBLIC_URL:-http://localhost:$PORT}"
command -v uv >/dev/null || { echo "uv не найден: https://docs.astral.sh/uv/"; exit 1; }
uv sync
echo "Приложение: $PUBLIC_URL"
exec uv run uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --reload
