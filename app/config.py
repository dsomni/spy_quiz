"""Конфигурация из переменных окружения (раздел 3.2 ТЗ) и файла .env в корне репозитория."""

import logging
import os
import secrets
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

# Ограничение попыток входа (ТЗ 4.5): скользящее окно и порог блокировки.
LOGIN_WINDOW_SEC = 60
LOGIN_MAX_FAILS = 10
# Лимиты загрузок (ТЗ 11): архив целиком и распакованный.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_IMPORT_BYTES = 500 * 1024 * 1024
MAX_UNPACKED_BYTES = 200 * 1024 * 1024


def _host_of(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")


def warn_if_loopback(url: str, out=None) -> bool:
    """Предупреждение, если QR ведёт только на этот компьютер. Возвращает True, если выведено."""
    host = _host_of(url)
    if not (host in ("localhost", "::1") or host.startswith("127.")):
        return False
    message = (
        f"ВНИМАНИЕ: адрес для QR {url} доступен только на этом компьютере — телефоны "
        "не откроют ссылку. Задайте PUBLIC_URL=http://<адрес-сервера>:<порт>."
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
    data_dir: Path
    events_dir: Path
    public_url: str
    admin_username: str | None = None
    admin_password: str | None = None
    secret_key: str | None = None
    trust_proxy: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        port = int(env.get("PORT", "8000"))
        explicit = env.get("PUBLIC_URL")
        public_url = explicit.rstrip("/") if explicit else f"http://localhost:{port}"
        settings = cls(
            port=port,
            data_dir=Path(env.get("DATA_DIR", "data")),
            events_dir=Path(env.get("EVENTS_DIR", "events")),
            public_url=public_url,
            admin_username=env.get("ADMIN_USERNAME") or None,
            admin_password=env.get("ADMIN_PASSWORD") or None,
            secret_key=env.get("SECRET_KEY") or None,
            trust_proxy=env.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"),
        )
        return settings

    def secret_key_file(self) -> Path:
        return self.data_dir / "secret_key"

    def resolve_secret_key(self) -> str:
        """Ключ подписи сессий админки: из окружения либо data/secret_key (создаётся при старте)."""
        if self.secret_key:
            return self.secret_key
        path = self.secret_key_file()
        if path.is_file():
            key = path.read_text(encoding="utf-8").strip()
            if key:
                return key
        key = secrets.token_urlsafe(48)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        return key

    @property
    def admin_configured(self) -> bool:
        return bool(self.admin_username and self.admin_password)

    def join_url(self, event_id: str) -> str:
        return f"{self.public_url}/e/{event_id}/join"


load_env()
settings = Settings.from_env()


def get_settings() -> Settings:
    """Текущие настройки (тесты подменяют app.config.settings)."""
    return settings
