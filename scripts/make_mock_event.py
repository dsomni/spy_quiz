#!/usr/bin/env python
"""Создаёт моковое мероприятие (по умолчанию 4 игрока по 2 вопроса) и резервный комплект."""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # запуск из папки scripts

from app.config import Settings
from app.db import Database
from app.fallback import ensure_fallback
from app.mock import MOCK_AUTHORS, MOCK_PER_AUTHOR, MOCK_PLAYERS
from app.service import announce_host_link, create_mock_event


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
        host_key=os.environ.get("HOST_KEY") or "local",
        data_dir=Path(args.data_dir),
        events_dir=Path(args.events_dir),
        public_url=os.environ.get("PUBLIC_URL", "http://localhost:8000"),
    )
    db = Database(settings.data_dir / "game.db")
    ev = create_mock_event(
        db, settings.events_dir, args.id, args.players, args.authors, args.per_author
    )
    kit = ensure_fallback(settings, ev, db, force=True)
    announce_host_link(settings.public_url, args.id, ev["host_slug"])
    print(
        f"Моковое мероприятие «{args.id}» создано: {settings.events_dir / args.id} "
        f"(игроков: {args.players}, вопросов: {args.authors * args.per_author})"
    )
    for kind, path in kit.items():
        print(f"  {kind}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
