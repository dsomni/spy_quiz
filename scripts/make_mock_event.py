#!/usr/bin/env python
"""Создаёт моковое мероприятие (по умолчанию: 4 игрока, у каждого 2 вопроса) и импортирует его."""

import argparse
import os
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.mock import MOCK_AUTHORS, MOCK_PER_AUTHOR, MOCK_PLAYERS
from app.service import create_mock_event


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--id", default="mock", help="id мероприятия (папка events/<id>)")
    ap.add_argument("--players", type=int, default=MOCK_PLAYERS, help="число игроков u1..uN")
    ap.add_argument("--authors", type=int, default=MOCK_AUTHORS, help="сколько из них авторы")
    ap.add_argument("--per-author", type=int, default=MOCK_PER_AUTHOR, help="вопросов на автора")
    ap.add_argument("--events-dir", default=os.environ.get("EVENTS_DIR", "events"))
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    args = ap.parse_args(argv)
    settings = Settings(
        port=int(os.environ.get("PORT", "8000")),
        host_key=None,
        data_dir=Path(args.data_dir),
        events_dir=Path(args.events_dir),
        public_url=os.environ.get("PUBLIC_URL", "http://localhost:8000"),
    )
    db = Database(settings.data_dir / "chgk.sqlite")
    report = create_mock_event(
        db, settings.events_dir, args.id, args.players, args.authors, args.per_author
    )
    folder = settings.events_dir / args.id
    if not report.ok:
        print(f"Ошибки импорта ({len(report.errors)}):")
        for e in report.errors:
            print(f"  {e['id']}: {e['problem']}")
        return 1
    print(
        f"Моковое мероприятие «{args.id}» создано: {folder} "
        f"(раундов: {report.rounds}, вопросов: {report.questions}, игроков: {args.players})"
    )
    for w in report.warnings:
        print(f"  предупреждение: {w.get('id')}: {w.get('problem')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
