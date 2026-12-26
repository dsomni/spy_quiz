"""Резервный комплект: один самодостаточный HTML events/<id>/fallback/<id>_game.html.

pptx и xlsx остаются на один релиз под флагом legacy (scripts/make_fallback.py --legacy).
"""

from pathlib import Path

from .db import Database
from .service import EventData, RuleError, event_data, rules_text

LEGACY_KINDS = ("game.pptx", "scores.xlsx")


def fallback_dir(events_dir: Path, event_id: str) -> Path:
    return Path(events_dir) / event_id / "fallback"


def kit_paths(settings, event_id: str, legacy: bool = False) -> dict[str, Path]:
    d = fallback_dir(settings.events_dir, event_id)
    paths = {"game.html": d / f"{event_id}_game.html"}
    if legacy:
        paths["game.pptx"] = d / f"{event_id}_game.pptx"
        paths["scores.xlsx"] = d / f"{event_id}_scores.xlsx"
    return paths


def ensure_fallback(
    settings, event: dict, db: Database | None = None, force: bool = False, legacy: bool = False
) -> dict[str, Path]:
    """Создаёт (или пересоздаёт) комплект по тем же раундам и порядку, что и в приложении.

    Ростер и названия команд берутся из БД на момент генерации, поэтому при пересоздании
    состав в HTML не вводят заново.
    """
    from .fallback_html import Roster
    from .fallback_html import build as build_html

    paths = kit_paths(settings, event["id"], legacy)
    if not force and all(p.is_file() for p in paths.values()):
        return paths
    data: EventData = event_data(settings.events_dir, event)
    rules = rules_text(settings.events_dir, event["id"])
    roster = Roster.from_db(db, event["id"], data)
    build_html(paths["game.html"], event, data, rules, settings.events_dir, roster)
    if legacy:
        from .fallback_pptx import build as build_pptx
        from .fallback_xlsx import build as build_xlsx

        logins = [p["login"] for p in roster.players] or list(data.authors)
        build_xlsx(paths["scores.xlsx"], event, data, logins, roster.teams, rules)
        build_pptx(
            paths["game.pptx"],
            event,
            data,
            rules,
            settings.events_dir,
            settings.data_dir / "timer_gifs",
            team_names=tuple(roster.names()),
        )
    return paths


__all__ = ["LEGACY_KINDS", "RuleError", "ensure_fallback", "fallback_dir", "kit_paths"]
