#!/usr/bin/env python
"""Импорт вопросов из <login>.pptx в events/<event_id>/questions.json (+ assets/) с проверкой.

    uv run python scripts/import_pptx.py <папка_с_pptx> <event_id> [--name "Название"]

Папка — где лежат файлы авторов (alice.pptx, bob.pptx…). Каталоги берутся из переменных
окружения / .env (EVENTS_DIR). Записывает только файлы, без изменения БД: мероприятие
создаётся в админке кнопкой «Импортировать существующую папку».
"""

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # запуск из папки scripts

from app.config import Settings  # noqa: E402
from app.importer import import_folder, validate, write_event  # noqa: E402
from app.service import EVENT_ID_RE  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("folder", help="папка с файлами <login>.pptx")
    ap.add_argument("event_id", help="id мероприятия (папка events/<id>)")
    ap.add_argument("--name", default=None, help="название мероприятия")
    args = ap.parse_args(argv)

    settings = Settings.from_env()
    if not EVENT_ID_RE.match(args.event_id or ""):
        print(f"Ошибка: недопустимый id мероприятия: {args.event_id!r}")
        return 1
    source = settings.events_dir / args.event_id / "source"
    source.mkdir(parents=True, exist_ok=True)
    for path in sorted(Path(args.folder).glob("*.pptx")):
        if path.name.startswith("~$") or path.name.lower() == "template.pptx":
            continue
        shutil.copy2(path, source / path.name)
    result = import_folder(source)
    for w in result.warnings:
        print(f"Предупреждение: {w['id']}: {w['problem']}")
    for e in result.errors:
        print(f"Ошибка: {e['id'] or '-'}: {e['problem']}")
    if not result.ok:
        return 1
    write_event(settings.events_dir, args.event_id, result, name=args.name)
    errors = validate(settings.events_dir, args.event_id)
    for e in errors:
        print(f"Ошибка: {e['id'] or '-'}: {e['problem']}")
    if errors:
        return 1
    print(f"Записано: вопросов: {len(result.questions)}, авторы: {', '.join(result.authors)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
