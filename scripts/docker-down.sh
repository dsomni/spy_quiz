#!/usr/bin/env bash
# scripts/docker-down.sh — остановить и удалить контейнер (данные в ./data и ./events сохраняются)
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose down
echo "Остановлено"
