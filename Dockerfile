FROM python:3.12-slim
# uv закреплён конкретной версией: сборка воспроизводима, обновление — отдельным коммитом
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILEBYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY scripts ./scripts
# Контейнер работает от root: compose монтирует ./data и ./events с хоста (владелец — любой UID),
# а SQLite нужен доступ на запись в каталог (WAL/журнал). Непривилегированный пользователь с
# фиксированным UID ломал бы существующие выгрузки; при желании — user: "$(id -u):$(id -g)" в compose.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]
CMD ["uv", "run", "--no-dev", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
