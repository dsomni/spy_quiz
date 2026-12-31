"""Резервный комплект: один самодостаточный HTML events/<id>/fallback/<id>_game.html.

Два режима:
- чистовой — из events/<id>/questions.json (после закрытия приёма);
- черновик — пока приём открыт или questions.json ещё не собран: вопросы компилируются из БД
  (невалидные пропускаются), в events/<id>/ пишутся только fallback/<id>_game.html и
  fallback/<id>_draft.json (метаданные); questions.json, assets/ и data/public не трогаются.
"""

import json
import logging
import tempfile
from datetime import datetime
from pathlib import Path

from . import loader
from .db import Database
from .service import (
    EventData,
    RuleError,
    build_rounds,
    compile_questions,
    event_data,
    rules_text,
    write_compiled,
)

log = logging.getLogger("spy_quiz")


def fallback_dir(events_dir: Path, event_id: str) -> Path:
    return Path(events_dir) / event_id / "fallback"


def draft_path(events_dir: Path, event_id: str) -> Path:
    return fallback_dir(events_dir, event_id) / f"{event_id}_draft.json"


def read_draft_info(events_dir: Path, event_id: str) -> dict | None:
    """Метаданные черновика (если комплект собран как черновик), иначе None."""
    path = draft_path(events_dir, event_id)
    if not path.is_file():
        return None
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def is_draft_mode(settings, event: dict) -> bool:
    """Черновик, пока приём открыт или questions.json ещё не собран (в т.ч. устаревший срез
    после возобновления приёма)."""
    if event.get("intake_open"):
        return True
    return not (Path(settings.events_dir) / event["id"] / "questions.json").is_file()


def ensure_fallback(
    settings, event: dict, db: Database | None = None, draft: bool | None = None
) -> Path:
    """Пересобирает комплект: черновик из БД во время сбора, иначе чистовой из questions.json.

    draft=None — режим выбирается автоматически (intake_open или нет questions.json);
    draft=False — принудительно чистовой (после сборки questions.json), draft=True — черновик.
    """
    if draft is None:
        draft = is_draft_mode(settings, event)
    if draft:
        return ensure_fallback_draft(settings, event, db)
    from .fallback_html import Roster
    from .fallback_html import build as build_html

    path = fallback_dir(settings.events_dir, event["id"]) / f"{event['id']}_game.html"
    data: EventData = event_data(settings.events_dir, event)
    rules = rules_text(settings.events_dir, event["id"])
    roster = Roster.from_db(db, event["id"], data)
    build_html(path, event, data, rules, settings.events_dir, roster)
    draft_path(settings.events_dir, event["id"]).unlink(missing_ok=True)  # чистовой режим
    return path


def ensure_fallback_draft(settings, event: dict, db: Database | None) -> Path:
    """Черновик комплекта из частично собранных вопросов (БД), без побочных эффектов для игры.

    Невалидные вопросы пропускаются и перечисляются в предупреждениях (id и причина).
    В events/<id>/ пишутся только fallback/<id>_game.html и fallback/<id>_draft.json.
    """
    from .fallback_html import Roster
    from .fallback_html import build as build_html

    event_id = event["id"]
    if db is None:
        raise RuleError("база данных недоступна")
    compiled = compile_questions(settings, db, event_id, skip_invalid=True)
    if not compiled.ok or not compiled.questions:
        problems = "; ".join(f"{e['id']}: {e['problem']}" for e in compiled.errors[:3])
        raise RuleError(problems or "нет ни одного готового вопроса")
    assert compiled.payload is not None
    with tempfile.TemporaryDirectory(prefix="spyquiz-draft-") as tmp:
        root = Path(tmp) / "events"
        write_compiled(root / event_id, compiled)
        loaded = loader.load_event(root / event_id)
        if not loaded.ok or not loaded.questions:
            raise RuleError("нет ни одного готового вопроса")
        rounds = build_rounds(
            list(loaded.questions),
            int(event["seed"]),
            int(event["min_round_size"]),
        )
        questions = [q for rnd in rounds for q in rnd]
        data = EventData(
            list(loaded.authors),
            questions,
            rounds,
            list(loaded.warnings) + [{"source": "draft", **s} for s in compiled.skipped],
        )
        rules = rules_text(settings.events_dir, event_id)
        roster = Roster.from_db(db, event_id, data)
        generated_at = datetime.now().strftime("%d.%m.%Y %H:%M")
        draft = {
            "questions": len(questions),
            "authors": len(loaded.authors),
            "skipped": compiled.skipped,
            "generated_at": generated_at,
        }
        path = fallback_dir(settings.events_dir, event_id) / f"{event_id}_game.html"
        build_html(path, event, data, rules, root, roster, draft=draft)
        info_path = draft_path(settings.events_dir, event_id)
        info_path.write_text(
            json.dumps({**draft, "skipped": len(compiled.skipped)}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    return path


__all__ = [
    "draft_path",
    "ensure_fallback",
    "ensure_fallback_draft",
    "fallback_dir",
    "is_draft_mode",
    "read_draft_info",
]
