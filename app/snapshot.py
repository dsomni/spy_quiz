"""Снимок состояния игры events/<id>/fallback/<id>_state.json — продолжить в резервном HTML.

Пишется после каждой успешной команды ведущего, обвинения/пропуска игрока и tick, изменившего
состояние. Ключи отметок и листков — как в резервном HTML («q<num>|<team>», «<round>|<login>»).
Запись атомарная (временный файл + os.replace); ошибка записи только логируется.
"""

import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path

log = logging.getLogger("spy_quiz")


def snapshot_data(g) -> dict:
    """Слепок состояния в формате резервного HTML (только активные игроки)."""
    nums = {q.id: q.num for q in g.data.questions}
    slips: dict[str, dict] = {}
    for a in g.accusations:
        num = nums.get(a.question_id)
        if num is None:
            continue
        slips[f"{a.round}|{a.accuser}"] = {"q": num, "suspect": a.suspect}
    for rnd, login in g.skips:
        slips[f"{rnd}|{login}"] = {"skip": True}
    marks = {}
    for (qid, team), value in g.marks.items():
        num = nums.get(qid)
        if num is not None and team in (1, 2):
            marks[f"q{num}|{team}"] = bool(value)
    return {
        "event_id": g.event["id"],
        "version": g.version,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "phase": g.phase,
        "round": g.round,
        "pos": g.pos,
        "step": g.step,
        "teams": {str(t): n for t, n in g.teams.items()},
        "players": [
            {"login": p.login, "team": p.team, "captain": bool(p.is_captain)}
            for p in g.active_players()
        ],
        "marks": marks,
        "slips": slips,
    }


def snapshot_path(settings, event_id: str) -> Path:
    return settings.events_dir / event_id / "fallback" / f"{event_id}_state.json"


def write_snapshot(settings, g) -> Path | None:
    """Атомарно пишет снимок; при ошибке логирует и возвращает None (игру не ломает)."""
    path = snapshot_path(settings, g.event["id"])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(snapshot_data(g), ensure_ascii=False, indent=1)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return path
    except OSError as e:  # noqa: PERF203 — любая проблема с диском не должна мешать игре
        log.warning("снимок состояния не записан (%s): %s", path, e)
        return None
