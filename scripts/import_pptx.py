#!/usr/bin/env python
"""Импорт вопросов из <login>.pptx в events/<event_id>/questions.json (+ assets/) с проверкой.

    uv run python scripts/import_pptx.py <папка_с_pptx> <event_id> [--name "Название"]
        [--min-per-author N] [--create]

Папка — где лежат файлы авторов (alice.pptx, bob.pptx…). Каталоги и настройки берутся из
переменных окружения / .env (EVENTS_DIR, DATA_DIR, PUBLIC_URL). --create после успешной проверки
создаёт мероприятие в БД и печатает ссылку ведущего.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # запуск из папки scripts

from app.config import Settings  # noqa: E402
from app.importer import import_folder, validate, write_event  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("folder", help="папка с файлами <login>.pptx")
    ap.add_argument("event_id", help="id мероприятия (папка events/<id>)")
    ap.add_argument("--name", default=None, help="название мероприятия")
    ap.add_argument("--min-per-author", type=int, default=5, help="минимум вопросов на автора")
    ap.add_argument("--create", action="store_true", help="создать мероприятие после проверки")
    args = ap.parse_args(argv)

    from app import service
    from app.db import Database
    from app.fallback import ensure_fallback

    settings = Settings.from_env()
    if not service.EVENT_ID_RE.match(args.event_id or ""):
        print(f"Ошибка: недопустимый id мероприятия: {args.event_id!r}")
        return 1
    result = import_folder(Path(args.folder))
    for w in result.warnings:
        print(f"Предупреждение: {w['id']}: {w['problem']}")
    for e in result.errors:
        print(f"Ошибка: {e['id']}: {e['problem']}")
    if result.errors:
        return 1
    path = write_event(settings.events_dir, args.event_id, result, name=args.name)
    errors = validate(settings.events_dir, args.event_id, args.min_per_author)
    for e in errors:
        print(f"Ошибка: {e['id'] or '-'}: {e['problem']}")
    if errors:
        return 1
    print(
        f"Записано: {path} — вопросов: {len(result.questions)}, авторы: {', '.join(result.authors)}"
    )
    if args.create:
        db = Database(settings.data_dir / "game.db")
        ev = service.create_event(
            db,
            settings.events_dir,
            args.event_id,
            name=args.name,
            min_per_author=args.min_per_author,
        )
        service.announce_host_link(settings.public_url, ev["id"], ev["host_slug"])
        ensure_fallback(settings, ev, db)
        kit = settings.events_dir / ev["id"] / "fallback" / f"{ev['id']}_game.html"
        print(f"Резервный комплект: {kit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
