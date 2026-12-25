#!/usr/bin/env bash
# scripts/docker-logs.sh — смотреть логи
cd "$(dirname "$0")/.."
exec docker compose logs -f --tail=100 app
