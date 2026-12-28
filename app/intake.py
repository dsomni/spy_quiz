"""Приём вопросов через форму: картинки, квоты, очистка Markdown (ТЗ 7)."""

import base64
import re
import secrets
from pathlib import Path

from .loader import MAX_TIME, MIN_TIME
from .service import PublishError, clean_image_data

UPLOAD_QUOTA_BYTES = 50 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".gif", ".webp"}
_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_UPLOAD_NAME_RE = re.compile(r"^[a-f0-9]{32}\.(png|jpg|gif|webp)$")


class IntakeError(ValueError):
    """Ошибка формы вопроса: текст показывается участнику."""


def validate_image(filename: str, data: bytes) -> tuple[bytes, str]:
    """Pillow-проверка и очистка метаданных; возвращает (байты, расширение)."""
    if not data:
        raise IntakeError("пустой файл картинки")
    if len(data) > MAX_IMAGE_BYTES:
        raise IntakeError("картинка больше 5 МБ")
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".jpeg":
        suffix = ".jpg"
    if suffix not in ALLOWED_IMAGE_EXTS:
        raise IntakeError("формат картинки: PNG, JPEG, GIF или WebP")
    try:
        cleaned, ext = clean_image_data(data, suffix)
    except PublishError as e:
        raise IntakeError(str(e)) from e
    except Exception as e:  # noqa: BLE001 — битый файл не должен ронять форму
        raise IntakeError("картинка не открывается") from e
    if ext not in ALLOWED_IMAGE_EXTS:
        raise IntakeError("формат картинки: PNG, JPEG, GIF или WebP")
    return cleaned, ext


def uploads_root(settings, event_id: str, author: str) -> Path:
    return Path(settings.data_dir) / "uploads" / event_id / author


def save_upload(settings, event_id: str, author: str, data: bytes, ext: str) -> str:
    """Сохраняет картинку под случайным именем; возвращает относительный путь."""
    token = secrets.token_hex(16)
    rel = f"uploads/{event_id}/{author}/{token}{ext}"
    path = Path(settings.data_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return rel


def delete_upload(settings, rel: str | None) -> None:
    if not rel:
        return
    root = (Path(settings.data_dir) / "uploads").resolve()
    path = (Path(settings.data_dir) / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return  # путь вне каталога загрузок не трогаем
    path.unlink(missing_ok=True)


def quota_used(settings, event_id: str, author: str, exclude=()) -> int:
    root = uploads_root(settings, event_id, author)
    excluded = {str(Path(settings.data_dir) / rel) for rel in exclude}
    total = 0
    if root.is_dir():
        for path in root.iterdir():
            if path.is_file() and str(path) not in excluded:
                total += path.stat().st_size
    return total


def check_quota(settings, event_id: str, author: str, add_bytes: int, replace=()) -> None:
    used = quota_used(settings, event_id, author, exclude=replace)
    if used + add_bytes > UPLOAD_QUOTA_BYTES:
        raise IntakeError("превышена квота 50 МБ картинок на участника")


def parse_time_sec(value: str | None) -> int:
    value = (value or "").strip()
    if not value:
        return 60
    try:
        seconds = int(value)
    except ValueError as e:
        raise IntakeError("время на обсуждение — целое число секунд") from e
    if not MIN_TIME <= seconds <= MAX_TIME:
        raise IntakeError(f"время на обсуждение: {MIN_TIME}–{MAX_TIME} секунд")
    return seconds


def md_field(value: str | None, limit: int, name: str, required: bool = False) -> str:
    value = value or ""
    if len(value) > limit:
        raise IntakeError(f"поле «{name}» длиннее {limit} символов")
    if required and not value.strip():
        raise IntakeError(f"заполните поле «{name}»")
    return value


def upload_url(event_id: str, rel: str | None) -> str:
    if not rel:
        return ""
    path = Path(rel)
    return f"/e/{event_id}/uploads/{path.parent.name}/{path.name}"


def valid_upload_name(name: str) -> bool:
    return bool(_UPLOAD_NAME_RE.match(name or ""))


def data_uri(path: Path) -> str:
    ext = path.suffix.lower()
    mime = _MIME.get(ext)
    if not mime:
        raise IntakeError("неподдерживаемый формат картинки")
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
