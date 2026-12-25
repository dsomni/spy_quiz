"""Резервный комплект (раздел 10): events/<id>/fallback/<id>_game.pptx и <id>_scores.xlsx."""

from pathlib import Path

from .db import Database
from .service import EventData, RuleError, event_data, rules_text


def fallback_dir(events_dir: Path, event_id: str) -> Path:
    return Path(events_dir) / event_id / "fallback"


def kit_paths(settings, event_id: str) -> dict[str, Path]:
    d = fallback_dir(settings.events_dir, event_id)
    return {"game.pptx": d / f"{event_id}_game.pptx", "scores.xlsx": d / f"{event_id}_scores.xlsx"}


def ensure_fallback(settings, event: dict, db: Database | None = None, force: bool = False) -> dict:
    """Создаёт (или пересоздаёт) комплект по тем же раундам и порядку, что и в приложении."""
    from .fallback_pptx import build as build_pptx
    from .fallback_xlsx import build as build_xlsx

    paths = kit_paths(settings, event["id"])
    if not force and all(p.is_file() for p in paths.values()):
        return paths
    data: EventData = event_data(settings.events_dir, event)
    rules = rules_text(settings.events_dir, event["id"])
    if db is not None:
        players = db.list_players(event["id"])
        logins = [p["login"] for p in players] or list(data.authors)
        teams = db.list_teams(event["id"])
    else:
        logins, teams = list(data.authors), {}
    names = (teams.get(1) or "Команда А", teams.get(2) or "Команда Б")
    build_xlsx(paths["scores.xlsx"], event, data, logins, teams, rules)
    build_pptx(
        paths["game.pptx"],
        event,
        data,
        rules,
        settings.events_dir,
        settings.data_dir / "timer_gifs",
        team_names=names,
    )
    return paths


__all__ = ["ensure_fallback", "kit_paths", "fallback_dir", "RuleError"]
