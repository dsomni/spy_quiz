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


DOCKER_TARGETS = ("10.255.255.255", "192.168.0.1", "10.0.0.1", "172.16.0.1")  # для UDP-трюка
DOCKER_BRIDGE_PREFIXES = tuple(f"172.{n}." for n in range(16, 32))  # 172.16.0.0/12 — docker/VM-сети


def in_container() -> bool:
    """Docker/Podman: адрес контейнера бесполезен для телефонов — PUBLIC_URL нужно задавать явно."""
    return Path("/.dockerenv").is_file() or bool(os.environ.get("container"))  # noqa: SIM112


def _udp_source_ip(target: str) -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 1))  # ничего не отправляется: ядро выбирает исходный адрес маршрута
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def lan_candidates() -> list[str]:
    """Все IPv4 компьютера без loopback: маршрут по умолчанию, VPN, затем getaddrinfo по имени."""
    found: list[str] = []

    def add(ip: str | None) -> None:
        if ip and not ip.startswith("127.") and ":" not in ip and ip not in found:
            found.append(ip)

    for target in DOCKER_TARGETS:
        add(_udp_source_ip(target))
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(str(info[4][0]))
    except (OSError, UnicodeError):
        pass
    return found


def _lan_ip() -> str:
    """Один адрес по умолчанию — первый кандидат (маршрут по умолчанию); без сети — 127.0.0.1."""
    candidates = lan_candidates()
    return candidates[0] if candidates else "127.0.0.1"


def _host_of(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")


def _port_of(url: str) -> str:
    return url.rsplit(":", 1)[-1] if ":" in url.split("//", 1)[-1] else "8000"


def warn_if_loopback(url: str, out=None, container: bool = False) -> bool:
    """Предупреждение, если по адресу для QR телефоны не откроют ссылку.

    localhost/127.x — всегда; docker-bridge 172.16–172.31 — только внутри контейнера
    (дома может быть обычная сеть 172.x). Возвращает True, если предупреждение выведено.
    """
    host = _host_of(url)
    loopback = host in LOOPBACK or host.startswith("127.")
    bridge = container and host.startswith(DOCKER_BRIDGE_PREFIXES)
    if not loopback and not bridge:
        return False
    if container:
        message = (
            f"ВНИМАНИЕ: приложение в Docker-контейнере, адрес для QR {url} телефонам недоступен. "
            f"Задайте PUBLIC_URL=http://<адрес-хоста-в-сети>:{_port_of(url)}."
        )
    else:
        message = (
            f"ВНИМАНИЕ: адрес для QR {url} доступен только на этом компьютере — телефоны "
            "не откроют ссылку. Задайте PUBLIC_URL=http://<адрес-в-локальной-сети>:<порт>."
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
    admin_username: str | None = None
    admin_password: str | None = None
    secret_key: str | None = None
    trust_proxy: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        port = int(env.get("PORT", "8000"))
        explicit = env.get("PUBLIC_URL")
        if explicit:
            public_url = explicit.rstrip("/")
        else:
            container = in_container()
            # в контейнере автоопределение даст адрес контейнера — предупреждение задать PUBLIC_URL
            ip = "localhost" if container else _lan_ip()
            public_url = f"http://{ip}:{port}"
            warn_if_loopback(public_url, container=container)
        return cls(
            port=port,
            host_key=env.get("HOST_KEY") or None,
            data_dir=Path(env.get("DATA_DIR", "data")),
            events_dir=Path(env.get("EVENTS_DIR", "events")),
            public_url=public_url,
            admin_username=env.get("ADMIN_USERNAME") or None,
            admin_password=env.get("ADMIN_PASSWORD") or None,
            secret_key=env.get("SECRET_KEY") or None,
            trust_proxy=env.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"),
        )

    def host_key_file(self) -> Path:
        return self.data_dir / "host_key"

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
