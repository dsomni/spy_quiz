"""Конфигурация из переменных окружения (раздел 3.2 ТЗ)."""

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Набор настроек приложения; читается из окружения один раз за старт (или в тесте)."""

    port: int
    host_key: str | None  # None -> берётся из data/host_key или генерируется
    data_dir: Path
    events_dir: Path
    public_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        port = int(env.get("PORT", "8000"))
        public_url = env.get("PUBLIC_URL") or f"http://localhost:{port}"
        return cls(
            port=port,
            host_key=env.get("HOST_KEY") or None,
            data_dir=Path(env.get("DATA_DIR", "data")),
            events_dir=Path(env.get("EVENTS_DIR", "events")),
            public_url=public_url.rstrip("/"),
        )

    def host_key_file(self) -> Path:
        return self.data_dir / "host_key"

    def resolve_host_key(self) -> str:
        """Ключ ведущего: из окружения либо из data/host_key (создаётся при первом старте)."""
        if self.host_key:
            return self.host_key
        path = self.host_key_file()
        if path.is_file():
            key = path.read_text(encoding="utf-8").strip()
            if key:
                return key
        key = secrets.token_urlsafe(24)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        return key

    def event_dir(self, event_id: str) -> Path:
        return self.events_dir / event_id

    def join_url(self, event_id: str) -> str:
        return f"{self.public_url}/e/{event_id}/join"

    def host_url(self, event_id: str) -> str:
        return f"{self.public_url}/e/{event_id}/host"

    def list_url(self) -> str:
        return f"{self.public_url}/"


settings = Settings.from_env()


def get_settings() -> Settings:
    """Текущие настройки (тесты подменяют app.config.settings)."""
    return settings
