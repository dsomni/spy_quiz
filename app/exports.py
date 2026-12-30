"""Общие ответы пульта и админки: CSV итогов, резервный HTML и снимок состояния."""

import csv
import io

from fastapi import HTTPException
from fastapi.responses import FileResponse

from .render import _totals_view
from .snapshot import snapshot_path


def totals_csv(g) -> bytes:
    """Итоги таблицей «;» с BOM — одинаково для пульта и админки."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(["Игрок", "Команда", "Командные", "Личные", "Обвинения", "Сумма"])
    for row in _totals_view(g)["rows"]:
        writer.writerow(
            [
                row["login"],
                row["team_name"],
                row["team_points"],
                row["personal"],
                row["accusation"],
                row["total"],
            ]
        )
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def regenerate_fallback(settings, db, event: dict):
    """Пересобирает резервный комплект и возвращает путь к HTML."""
    from .fallback import ensure_fallback

    return ensure_fallback(settings, event, db)


def fallback_response(settings, db, event_id: str) -> FileResponse:
    """Всегда пересобирает комплект перед скачиванием; без questions.json — 409, а не 500."""
    from .fallback import ensure_fallback
    from .service import RuleError

    event = db.get_event(event_id)
    if event is None:
        raise HTTPException(404, "мероприятие не найдено")
    try:
        path = ensure_fallback(settings, event, db)
    except RuleError as e:
        raise HTTPException(409, str(e)) from e
    return FileResponse(path, filename=f"{event_id}_game.html", media_type="text/html")


def state_response(settings, event_id: str) -> FileResponse:
    """Снимок состояния для продолжения в резервном HTML."""
    path = snapshot_path(settings, event_id)
    if not path.is_file():
        raise HTTPException(404, "снимок состояния ещё не создан")
    return FileResponse(path, filename=f"{event_id}_state.json", media_type="application/json")
