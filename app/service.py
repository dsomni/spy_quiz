"""Мероприятия: создание, импорт вопросов с формированием раундов, сброс, мок."""

import random
import re
import secrets
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import loader
from .db import Database
from .loader import Question as LoadedQuestion
from .models import Question, RuleError
from .sanitize import safe_asset_path

EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULT_MIN_PER_AUTHOR = loader.MIN_PER_AUTHOR
DEFAULT_RULES = (Path(__file__).with_name("default_rules.md")).read_text(encoding="utf-8")


@dataclass
class ImportReport:
    ok: bool
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    rounds: int = 0
    questions: int = 0

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "rounds": self.rounds,
            "questions": self.questions,
        }


def event_dir(events_dir: Path, event_id: str) -> Path:
    """Папка мероприятия; id жёстко проверяется, чтобы не выйти за EVENTS_DIR."""
    if not EVENT_ID_RE.match(event_id or ""):
        raise RuleError("недопустимый id мероприятия")
    root = Path(events_dir).resolve()
    path = (root / event_id).resolve()
    if path.parent != root:
        raise RuleError("недопустимый id мероприятия")
    return path


def asset_path(events_dir: Path, event_id: str, rel: str) -> Path | None:
    """Путь к картинке events/<id>/<rel> или None, если rel не проходит проверку."""
    if not safe_asset_path(rel):
        return None
    base = event_dir(events_dir, event_id)
    path = (base / rel).resolve()
    if not path.is_relative_to(base.resolve() / "assets"):
        return None
    return path


def host_enter_url(public_url: str, event_id: str, token: str) -> str:
    return f"{public_url}/e/{event_id}/host/enter?token={token}"


def create_event(db: Database, events_dir: Path, event_id: str, name: str | None = None) -> str:
    """Регистрирует мероприятие из папки events/<id>/; возвращает токен QR ведущего."""
    if db.get_event(event_id):
        raise RuleError("мероприятие уже существует")
    folder = event_dir(events_dir, event_id)
    if not folder.is_dir():
        raise RuleError("папка мероприятия не найдена")
    ev = db.create_event(event_id, name or event_id)
    return ev.host_token


def regen_host_token(db: Database, event_id: str) -> str:
    """Новый токен QR ведущего: старые ссылки перестают работать, сессии ведущих остаются."""
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    token = secrets.token_urlsafe(32)
    db.update_event(event_id, host_token=token, host_qr_hidden=False)
    return token


def announce_host_link(public_url: str, event_id: str, token: str, out=None) -> str:
    """Печатает ссылку ведущего и её ASCII-QR (segno) в консоль/логи."""
    url = host_enter_url(public_url, event_id, token)
    print(
        f"Мероприятие «{event_id}». Вход ведущего по QR: {url}", file=out or sys.stdout, flush=True
    )
    try:
        import segno

        segno.make(url, error="l").terminal(out=out or sys.stdout, border=1)
    except Exception as e:  # noqa: BLE001 — QR в логах — удобство, не критичная функция
        print(f"(ASCII-QR не построен: {e})", file=out or sys.stdout)
    return url


def form_rounds(
    questions: list[LoadedQuestion], seed: int
) -> tuple[list[tuple[LoadedQuestion, int, int]], list[dict]]:
    """Раунд k = k-е вопросы каждого автора в случайном порядке.

    Возвращает список (q, round, pos) и предупреждения о лишних вопросах.
    """
    by_author: dict[str, list[LoadedQuestion]] = {}
    for q in questions:
        by_author.setdefault(q.author, []).append(q)
    for lst in by_author.values():
        lst.sort(key=lambda q: q.index)
    n = min(len(lst) for lst in by_author.values())
    rng = random.Random(seed)
    ordered: list[tuple[LoadedQuestion, int, int]] = []
    warnings: list[dict] = []
    for author, lst in sorted(by_author.items()):
        for q in lst[n:]:
            warnings.append(
                {"id": q.id, "problem": f"лишний вопрос не используется (автор {author})"}
            )
    for k in range(1, n + 1):
        kth = [lst[k - 1] for lst in by_author.values()]
        rng.shuffle(kth)
        ordered.extend((q, k, pos) for pos, q in enumerate(kth, start=1))
    return ordered, warnings


def import_event(db: Database, events_dir: Path, event_id: str) -> ImportReport:
    """Перечитывает questions.json, создаёт игроков-авторов, формирует раунды.

    В случае ошибок возвращает только id вопросов и тип проблемы, без текста.
    """
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    if ev.status in ("live", "finished"):
        raise RuleError("игра уже идёт — сначала сбросьте её")
    min_per_author = int(ev.settings.get("min_per_author", DEFAULT_MIN_PER_AUTHOR))
    res = loader.load_event(event_dir(events_dir, event_id), min_per_author=min_per_author)
    if not res.ok:
        return ImportReport(ok=False, errors=res.errors, warnings=res.warnings)

    existing = {p.login: p for p in db.list_players(event_id)}
    author_ids: dict[str, int] = {}
    for login in res.authors:
        p = existing.get(login)
        if p is None:
            author_ids[login] = db.add_player(event_id, login, has_questions=True, status="active")
        else:
            author_ids[login] = p.id
            if not p.has_questions or p.status != "active":
                db.update_player(p.id, has_questions=True, status="active")

    settings = dict(ev.settings)
    seed = int(settings.get("seed") or random.SystemRandom().randrange(1, 2**31))
    settings["seed"] = seed
    ordered, unused = form_rounds(res.questions, seed)
    db.replace_questions(
        event_id,
        [
            Question(
                id=q.id,
                author_id=author_ids[q.author],
                round=rnd,
                pos=pos,
                idx=q.index,
                question_html=q.question_html,
                answer_html=q.answer_html,
                accepted_html=q.accepted_html,
                comment_html=q.comment_html,
                question_image=q.question_image,
                answer_image=q.answer_image,
                time_sec=q.time_sec,
            )
            for q, rnd, pos in ordered
        ],
    )
    settings["rounds"] = max((rnd for _, rnd, _ in ordered), default=0)
    settings["min_per_author"] = min_per_author
    settings["warnings"] = [*res.warnings, *unused]
    db.update_event(event_id, status="ready", settings=settings)
    return ImportReport(
        ok=True,
        warnings=list(settings["warnings"]),
        rounds=settings["rounds"],
        questions=len(ordered),
    )


def reset_game(db: Database, event_id: str) -> None:
    """Сброс игры: ответы, отметки, обвинения, фаза. Вопросы и игроки остаются."""
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    db.clear_game(event_id)
    db.update_event(event_id, status="ready")


def delete_event(db: Database, events_dir: Path, event_id: str) -> None:
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    db.delete_event(event_id)
    if ev.is_mock:
        shutil.rmtree(event_dir(events_dir, event_id), ignore_errors=True)


def rules_text(events_dir: Path, event_id: str) -> str:
    path = event_dir(events_dir, event_id) / "rules.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return DEFAULT_RULES


def create_mock_event(
    db: Database,
    events_dir: Path,
    event_id: str = "mock",
    players: int = 4,
    authors: int = 4,
    per_author: int = 2,
    seed: int | None = None,
) -> ImportReport:
    """Создаёт (или пересоздаёт) моковое мероприятие и сразу импортирует его."""
    from . import mock

    folder = event_dir(events_dir, event_id)
    mock.build(folder, players=players, authors=authors, per_author=per_author)
    (folder / "rules.md").write_text(DEFAULT_RULES, encoding="utf-8")
    ev = db.get_event(event_id)
    if ev is None:
        db.create_event(event_id, "Моковое мероприятие", is_mock=True)
    else:
        db.clear_game(event_id)
        db.clear_teams(event_id)
    db.update_event(
        event_id,
        name="Моковое мероприятие",
        status="ready",
        is_mock=True,
        settings={"min_per_author": mock.MOCK_MIN_PER_AUTHOR, "seed": seed or mock.MOCK_SEED},
    )
    report = import_event(db, events_dir, event_id)
    if not report.ok:
        return report
    by_login = {p.login: p for p in db.list_players(event_id)}
    for i in range(1, players + 1):
        login = f"u{i}"
        if login not in by_login:
            by_login[login] = type(by_login[next(iter(by_login))])(
                id=db.add_player(event_id, login, has_questions=False, status="active"),
                event_id=event_id,
                login=login,
            )
    logins = [f"u{i}" for i in range(1, players + 1)]
    first, second = (
        db.add_team(event_id, mock.MOCK_TEAM_NAMES[0]),
        db.add_team(event_id, mock.MOCK_TEAM_NAMES[1]),
    )
    db.update_team(first, captain_id=by_login["u1"].id)
    db.update_team(second, captain_id=by_login["u2"].id)
    for i, login in enumerate(logins):
        db.update_player(by_login[login].id, team_id=first if i % 2 == 0 else second)
    return report
