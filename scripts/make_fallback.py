#!/usr/bin/env python
"""Резервный комплект events/<id>/fallback/<id>_game.html: ТВ, пульт и очки в одном файле."""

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
    args = ap.parse_args(argv)
    settings = Settings.from_env(data_dir=Path(args.data_dir), events_dir=Path(args.events_dir))
    db = Database(settings.data_dir / "game.db")
    try:
        ev = db.get_event(args.event_id)
        if ev is None:
            raise RuleError("мероприятие не найдено")
        path = ensure_fallback(settings, ev, db)
    except RuleError as e:
        print(f"Ошибка: {e}")
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
