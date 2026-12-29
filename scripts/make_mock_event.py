#!/usr/bin/env python
"""Создаёт моковое мероприятие (по умолчанию 4 игрока по 2 вопроса) и резервный комплект."""

import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # запуск из папки scripts

from app.config import Settings
from app.db import Database
from app.fallback import fallback_dir
from app.mock import MOCK_AUTHORS, MOCK_PER_AUTHOR, MOCK_PLAYERS
from app.service import setup_demo_event


def main(argv=None) -> int:
    base = Settings.from_env()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--id", default="mock", help="id мероприятия (папка events/<id>)")
    ap.add_argument("--players", type=int, default=MOCK_PLAYERS, help="число игроков u1..uN")
    ap.add_argument("--authors", type=int, default=MOCK_AUTHORS, help="сколько из них авторы")
    ap.add_argument("--per-author", type=int, default=MOCK_PER_AUTHOR, help="вопросов на автора")
    ap.add_argument("--events-dir", default=str(base.events_dir))
    ap.add_argument("--data-dir", default=str(base.data_dir))
    args = ap.parse_args(argv)
    settings = replace(base, data_dir=Path(args.data_dir), events_dir=Path(args.events_dir))
    db = Database(settings.data_dir / "game.db")
    ev = setup_demo_event(settings, db, args.id, args.players, args.authors, args.per_author)
    kit = fallback_dir(settings.events_dir, ev["id"]) / f"{ev['id']}_game.html"
    print(
        f"Моковое мероприятие «{args.id}» создано: {settings.events_dir / args.id} "
        f"(игроков: {args.players}, вопросов: {args.authors * args.per_author})"
    )
    print(f"  {kit}")
    print(f"  логины u1..u{args.players}, пароль 1234")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
