"""Резервный комплект: один самодостаточный HTML events/<id>/fallback/<id>_game.html."""

from pathlib import Path

from .db import Database
from .service import EventData, event_data, rules_text


def fallback_dir(events_dir: Path, event_id: str) -> Path:
    return Path(events_dir) / event_id / "fallback"


def ensure_fallback(settings, event: dict, db: Database | None = None) -> Path:
    """Всегда пересобирает комплект по текущим раундам, составу и правилам."""
    from .fallback_html import Roster
    from .fallback_html import build as build_html

    path = fallback_dir(settings.events_dir, event["id"]) / f"{event['id']}_game.html"
    data: EventData = event_data(settings.events_dir, event)
    rules = rules_text(settings.events_dir, event["id"])
    roster = Roster.from_db(db, event["id"], data)
    build_html(path, event, data, rules, settings.events_dir, roster)
    return path


__all__ = ["ensure_fallback", "fallback_dir"]
