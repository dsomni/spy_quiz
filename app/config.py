"""Конфигурация из переменных окружения (раздел 3.2 ТЗ) и файла .env в корне репозитория."""

import logging
import os
import secrets
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("spy_quiz")


def load_env(path: Path | None = None) -> bool:
    """Переменные из .env в корне репозитория (файл в .gitignore, образец — .env.example).

    Реальное окружение важнее файла (override=False): Docker и CI задают переменные поверх.
    """
    return load_dotenv(path or ROOT / ".env", override=False)


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _lan_ip() -> str:
    """Адрес в локальной сети (UDP-сокет без отправки данных); при ошибке — 127.0.0.1."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def warn_if_loopback(url: str, out=None) -> bool:
    """QR с localhost/127.0.0.1 на телефонах ведут «на себя» — заметное предупреждение."""
    host = url.split("//", 1)[-1].split(":", 1)[0].rstrip("/")
    if host not in LOOPBACK and not host.startswith("127."):
        return False
    message = (
        f"ВНИМАНИЕ: адрес для QR {url} доступен только на этом компьютере — телефоны не откроют "
        "ссылку. Задайте PUBLIC_URL=http://<адрес-в-локальной-сети>:<порт>."
    )
    if out is None:
        log.warning(message)
    else:
        print(message, file=out, flush=True)
    return True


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
        explicit = env.get("PUBLIC_URL")
        if explicit:
            public_url = explicit.rstrip("/")
        else:
            public_url = (
                f"http://{_lan_ip()}:{port}"  # адрес в локальной сети: телефоны открывают QR
            )
            warn_if_loopback(public_url)
        return cls(
            port=port,
            host_key=env.get("HOST_KEY") or None,
            data_dir=Path(env.get("DATA_DIR", "data")),
            events_dir=Path(env.get("EVENTS_DIR", "events")),
            public_url=public_url,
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

    def join_url(self, event_id: str) -> str:
        return f"{self.public_url}/e/{event_id}/join"


load_env()
settings = Settings.from_env()


def get_settings() -> Settings:
    """Текущие настройки (тесты подменяют app.config.settings)."""
    return settings
