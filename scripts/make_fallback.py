#!/usr/bin/env python
"""Создаёт резервный комплект events/<id>/fallback/<id>_game.html (--legacy: ещё pptx и xlsx)."""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # запуск из папки scripts

from app.config import Settings
from app.db import Database
from app.fallback import ensure_fallback
from app.service import RuleError


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("event_id", help="id мероприятия (папка events/<id>)")
    ap.add_argument("--events-dir", default=os.environ.get("EVENTS_DIR", "events"))
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    ap.add_argument("--force", action="store_true", help="пересоздать комплект")
    ap.add_argument(
        "--legacy",
        action="store_true",
        help="дополнительно собрать старые pptx и xlsx (на один релиз; данные Excel пропадут)",
    )
    args = ap.parse_args(argv)
    settings = Settings(
        port=int(os.environ.get("PORT", "8000")),
        host_key=None,
        data_dir=Path(args.data_dir),
        events_dir=Path(args.events_dir),
        public_url=os.environ.get("PUBLIC_URL", "http://localhost:8000"),
    )
    db = Database(settings.data_dir / "game.db")
    try:
        ev = db.get_event(args.event_id)
        if ev is None:
            raise RuleError("мероприятие не найдено")
        paths = ensure_fallback(settings, ev, db, force=args.force, legacy=args.legacy)
    except RuleError as e:
        print(f"Ошибка: {e}")
        return 1
    for kind, path in paths.items():
        print(f"{kind}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
