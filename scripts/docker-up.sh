#!/usr/bin/env bash
# scripts/docker-up.sh [PORT] — собрать и запустить в фоне на внешнем порту PORT (по умолчанию 8000)
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-${PORT:-8000}}"; export PORT
export PUBLIC_URL="${PUBLIC_URL:-http://localhost:$PORT}"
docker compose up -d --build
echo "Запущено: $PUBLIC_URL"
docker compose logs --tail=20 app
