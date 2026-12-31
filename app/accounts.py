"""Аккаунты участников: scrypt-хэши, генерация паролей, ограничение попыток входа (ТЗ 4)."""

import base64
import hashlib
import os
import secrets
import threading
import time

from .config import LOGIN_MAX_FAILS, LOGIN_WINDOW_SEC
from .loader import LOGIN_RE

# Параметры scrypt (ТЗ 4.1): вынесены в константы, формат строки хэша
# scrypt$<n>$<r>$<p>$<salt_b64>$<hash_b64>.
DEFAULT_SCRYPT_N = 2**14


def _scrypt_n() -> int:
    """Стоимость scrypt: по умолчанию 2**14; SCRYPT_N_TEST понижает её только в тестах
    (e2e-сервер — отдельный процесс), значение — степень двойки не ниже 2**4."""
    raw = os.environ.get("SCRYPT_N_TEST", "").strip()
    if raw:
        try:
            n = int(raw)
        except ValueError:
            n = 0
        if n >= 2**4 and n & (n - 1) == 0:
            return n
    return DEFAULT_SCRYPT_N


SCRYPT_N = _scrypt_n()
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
_SALT_BYTES = 16

LOGIN_MIN_LEN = 2
LOGIN_MAX_LEN = 32

DIGITS = "0123456789"
# «буквы и цифры» без похожих символов 0O1lI: цифры 2–9, A–Z без I/O, a–z без l.
ALNUM = "23456789ABCDEFGHJKMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
ALPHABETS = {"digits": DIGITS, "alnum": ALNUM}


def normalize_login(login: str | None) -> str:
    return (login or "").strip().lower()


def valid_login(login: str) -> bool:
    return LOGIN_MIN_LEN <= len(login) <= LOGIN_MAX_LEN and bool(LOGIN_RE.match(login))


def generate_password(length: int = 4, alphabet: str = "digits") -> str:
    """Пароль через secrets: длина 4–16, набор «цифры» или «буквы и цифры»."""
    if not 4 <= int(length) <= 16:
        raise ValueError("длина пароля должна быть от 4 до 16")
    chars = ALPHABETS.get(alphabet)
    if chars is None:
        raise ValueError("неизвестный набор символов пароля")
    return "".join(secrets.choice(chars) for _ in range(int(length)))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored: str | None) -> bool:
    """Проверка пароля по строке scrypt$...; сравнение через secrets.compare_digest."""
    if not stored:
        return False
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(actual, expected)


def ensure_admin_user(db, username: str, password: str) -> None:
    """Гарантирует users-запись админа с хэшем пароля из .env (без лишнего scrypt)."""
    login = normalize_login(username)
    if not login:
        return
    stored = db.get_user(login)
    if stored is None:
        db.create_user(login, hash_password(password))
    elif not verify_password(password, stored["password_hash"]):
        db.update_user_password(login, hash_password(password))


class LoginThrottle:
    """Скользящее окно неудач входа по произвольному ключу (ip или (ip, login))."""

    def __init__(self, window: float = LOGIN_WINDOW_SEC, max_fails: int = LOGIN_MAX_FAILS):
        self.window = float(window)
        self.max_fails = int(max_fails)
        self._failed: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._now = time.monotonic
        self._last_cleanup = 0.0
        self._cleanup_interval = 60.0

    def blocked(self, key: str) -> bool:
        now = self._now()
        with self._lock:
            times = [t for t in self._failed.get(key, []) if now - t < self.window]
            if times:
                self._failed[key] = times
            else:
                self._failed.pop(key, None)
            return len(times) >= self.max_fails

    def failed(self, key: str) -> None:
        now = self._now()
        with self._lock:
            self._failed.setdefault(key, []).append(now)
            if now - self._last_cleanup >= self._cleanup_interval:
                self._last_cleanup = now
                for existing in list(self._failed):
                    times = [t for t in self._failed[existing] if now - t < self.window]
                    if times:
                        self._failed[existing] = times
                    else:
                        self._failed.pop(existing, None)

    def ok(self, key: str) -> None:
        with self._lock:
            self._failed.pop(key, None)
