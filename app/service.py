"""Мероприятия: создание, чтение questions.json с раундами по seed, сброс, мок, ссылки."""

import random
import re
import secrets
import shutil
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import loader
from .db import Database
from .loader import Question
from .sanitize import safe_asset_path

EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULT_RULES = (Path(__file__).with_name("default_rules.md")).read_text(encoding="utf-8")


class RuleError(Exception):
    """Нарушение правил: текст показывается ведущему или игроку."""


@dataclass
class EventData:
    """Вопросы мероприятия (из questions.json) и раунды, собранные по seed."""

    authors: list[str]
    questions: list[Question]  # в порядке показа; у каждого round, pos, num
    rounds: list[list[Question]]
    warnings: list[dict] = field(default_factory=list)

    def author_of(self, question_id: str) -> str | None:
        return next((q.author for q in self.questions if q.id == question_id), None)

    def by_num(self, num: int) -> Question | None:
        return self.questions[num - 1] if 1 <= num <= len(self.questions) else None


def event_dir(events_dir: Path, event_id: str) -> Path:
    if not EVENT_ID_RE.match(event_id or ""):
        raise RuleError("недопустимый id мероприятия")
    root = Path(events_dir).resolve()
    path = (root / event_id).resolve()
    if path.parent != root:
        raise RuleError("недопустимый id мероприятия")
    return path


def asset_path(events_dir: Path, event_id: str, rel: str) -> Path | None:
    if not safe_asset_path(rel):
        return None
    base = event_dir(events_dir, event_id)
    path = (base / rel).resolve()
    if not path.is_relative_to(base / "assets"):
        return None
    return path


def build_rounds(questions: list[Question], seed: int) -> list[list[Question]]:
    """Раунд k = k-е вопросы всех авторов (по index) в случайном порядке; нумерация сквозная."""
    by_author: dict[str, list[Question]] = {}
    for q in questions:
        by_author.setdefault(q.author, []).append(q)
    for lst in by_author.values():
        lst.sort(key=lambda q: q.index)
    n = min((len(lst) for lst in by_author.values()), default=0)
    rng = random.Random(seed)
    rounds: list[list[Question]] = []
    num = 0
    for k in range(1, n + 1):
        kth = [lst[k - 1] for lst in by_author.values() if len(lst) >= k]
        rng.shuffle(kth)
        for pos, q in enumerate(kth, start=1):
            num += 1
            q.round, q.pos, q.num = k, pos, num  # type: ignore[attr-defined]
        rounds.append(kth)
    return rounds


_CACHE: dict[tuple[str, int, int], tuple[list[str], list[Question], list[dict]] | str] = {}


def read_questions(
    events_dir: Path, event_id: str, min_per_author: int
) -> tuple[list[str], list[Question], list[dict]]:
    """Читает и проверяет questions.json (кэш по mtime).

    Ошибки импорта содержат только id и тип проблемы, без текста вопросов.
    """
    path = event_dir(events_dir, event_id) / "questions.json"
    mtime = path.stat().st_mtime_ns if path.is_file() else 0
    key = (str(path), mtime, int(min_per_author))
    cached = _CACHE.get(key)
    if cached is not None:
        if isinstance(cached, str):
            raise RuleError(cached)
        return cached
    res = loader.load_event(path.parent, min_per_author=int(min_per_author))
    if not res.ok:
        message = "questions.json: " + "; ".join(
            f"{e['id'] or '-'}: {e['problem']}" for e in res.errors
        )
        _CACHE[key] = message
        raise RuleError(message)
    data = (list(res.authors), list(res.questions), [dict(w) for w in res.warnings])
    _CACHE[key] = data
    return data


def event_data(events_dir: Path, event: dict) -> EventData:
    """Авторы, вопросы в порядке показа и раунды, собранные по seed мероприятия."""
    authors, questions, warnings = read_questions(
        events_dir, event["id"], int(event["min_per_author"])
    )
    rounds = build_rounds([replace(q) for q in questions], int(event["seed"]))
    used = {q.id for rnd in rounds for q in rnd}
    unused = [
        {"id": q.id, "problem": "лишний вопрос не используется"}
        for q in questions
        if q.id not in used
    ]
    return EventData(authors, [q for rnd in rounds for q in rnd], rounds, warnings + unused)


def create_event(
    db: Database,
    events_dir: Path,
    event_id: str,
    name: str | None = None,
    is_mock: bool = False,
    min_per_author: int | None = None,
    seed: int | None = None,
) -> dict:
    if db.get_event(event_id):
        raise RuleError("мероприятие уже существует")
    folder = event_dir(events_dir, event_id)
    if not folder.is_dir():
        raise RuleError("папка мероприятия не найдена")
    mpa = int(min_per_author or 5)
    probe = loader.load_event(folder, min_per_author=mpa)
    if not probe.ok:
        raise RuleError(
            "questions.json: "
            + "; ".join(f"{e['id'] or '-'}: {e['problem']}" for e in probe.errors)
        )
    return db.create_event(
        event_id,
        name or event_id,
        host_slug=secrets.token_urlsafe(24),
        seed=int(seed if seed is not None else secrets.randbits(31)),
        min_per_author=mpa,
        is_mock=is_mock,
    )


def regen_host_slug(db: Database, event_id: str) -> str:
    if db.get_event(event_id) is None:
        raise RuleError("мероприятие не найдено")
    slug = secrets.token_urlsafe(24)
    db.update_event(event_id, host_slug=slug)
    return slug


def reset_game(db: Database, event_id: str) -> None:
    if db.get_event(event_id) is None:
        raise RuleError("мероприятие не найдено")
    db.clear_game(event_id)


def delete_event(db: Database, events_dir: Path, event_id: str) -> None:
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    db.delete_event(event_id)
    _CACHE.clear()
    if ev["is_mock"]:
        shutil.rmtree(event_dir(events_dir, event_id), ignore_errors=True)


def rules_text(events_dir: Path, event_id: str) -> str:
    path = event_dir(events_dir, event_id) / "rules.md"
    return path.read_text(encoding="utf-8") if path.is_file() else DEFAULT_RULES


def host_url(public_url: str, event_id: str, slug: str) -> str:
    return f"{public_url}/e/{event_id}/h/{slug}"


def announce_host_link(public_url: str, event_id: str, slug: str, out=None) -> str:
    """Печатает ссылку ведущего и её ASCII-QR (segno) в логи — только адрес, без вопросов."""
    import segno

    url = host_url(public_url, event_id, slug)
    out = out or sys.stdout
    print(f"Мероприятие «{event_id}». Вход ведущего по QR: {url}", file=out, flush=True)
    try:
        segno.make(url, error="l").terminal(out=out, border=1)
    except Exception as e:  # noqa: BLE001 — QR в логах — удобство, не критичная функция
        print(f"(ASCII-QR не построен: {e})", file=out)
    return url


def create_mock_event(
    db: Database,
    events_dir: Path,
    event_id: str = "mock",
    players: int = 4,
    authors: int = 4,
    per_author: int = 2,
    name: str = "Моковое мероприятие",
) -> dict:
    """Создаёт (или пересоздаёт) мок: файлы, мероприятие, игроки и команды — как в разделе 9."""
    from . import mock

    if players < authors:
        raise RuleError("авторов не может быть больше, чем игроков")
    folder = event_dir(events_dir, event_id)
    mock.build(folder, players=players, authors=authors, per_author=per_author)
    (folder / "rules.md").write_text(DEFAULT_RULES, encoding="utf-8")
    if db.get_event(event_id) is None:
        db.create_event(
            event_id,
            name,
            host_slug=secrets.token_urlsafe(24),
            seed=mock.MOCK_SEED,
            min_per_author=mock.MOCK_MIN_PER_AUTHOR,
            is_mock=True,
        )
    else:
        db.clear_game(event_id)
        db.update_event(
            event_id,
            name=name,
            seed=mock.MOCK_SEED,
            is_mock=True,
            min_per_author=mock.MOCK_MIN_PER_AUTHOR,
        )
        db.conn.execute("DELETE FROM teams WHERE event_id=?", (event_id,))
        db.conn.commit()
    _CACHE.clear()
    read_questions(events_dir, event_id, mock.MOCK_MIN_PER_AUTHOR)  # проверка
    for i in range(1, players + 1):
        login = f"u{i}"
        db.upsert_player(event_id, login, team=1 if i % 2 else 2, is_captain=(i in (1, 2)))
    db.set_team(event_id, 1, mock.MOCK_TEAM_NAMES[0])
    db.set_team(event_id, 2, mock.MOCK_TEAM_NAMES[1])
    return db.get_event(event_id)  # type: ignore[return-value]
