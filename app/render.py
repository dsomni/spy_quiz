"""Серверный рендер (разделы 7–8): в шаблон попадают только данные, разрешённые роли и фазе."""

import hashlib
import time
from pathlib import Path
from typing import Any

from fastapi.templating import Jinja2Templates

from . import scoring
from .fallback import read_draft_info
from .game import ANSWER_WINDOW, Game
from .sanitize import text_of
from .service import html_with_images
from .textutil import md_to_html

templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


templates.env.filters["md"] = md_to_html


MOLE_OPTION_TITLE = 30  # символов текста вопроса в подписи <option> формы крота
PHASE_LABELS = {
    "SETUP": "Подготовка",
    "READY": "Готов к раунду",
    "Q_DISCUSS": "Обсуждение",
    "Q_ANSWER": "Ответ",
    "Q_WAIT": "Ожидание",
    "MOLE": "Выбор крота",
    "REVIEW": "Проверка",
    "SCORES": "Счёт",
    "RECAP": "Разбор",
    "TOTALS": "Итоги",
}


def phase_label(value: str) -> str:
    return PHASE_LABELS.get(value, value)


def status_class(status: str) -> str:
    if status in ("Приём закрыт", "Завершено"):
        return "ok"
    if status == "Сбор вопросов":
        return "warn"
    return "info"


templates.env.filters["phase_label"] = phase_label
templates.env.filters["status_class"] = status_class


def image_urls(g: Game) -> dict[str, str]:
    """Карта «файл из assets/ -> публичный адрес» (data/public/<id>/map.json).

    Исходные имена файлов содержат логин автора; наружу уходят только адреса со случайным токеном.
    """
    return dict(g.public_images or {})


def _timer_view(v: dict, now: float) -> None:
    """Начальное значение таймера считает сервер: в HTML никогда не бывает «--»."""
    if not (v["deadline_ts"] or v["paused"]):
        return
    left = v["paused_left"] if v["paused"] else max(0.0, v["deadline_ts"] - now)
    total = v.get("timer_total") or 10
    v["timer_left"] = int(left + 0.999)  # ceil: «60» видно ровно секунду
    v["timer_pct"] = round(min(1.0, left / total) * 100)


def cut_title(text: str, limit: int) -> str:
    """Обрезает текст до limit символов; многоточие — только при обрезке."""
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _question_view(g: Game, q, urls: dict[str, str]) -> dict:
    return {
        "num": q.num,
        "round": q.round,
        "pos": q.pos,
        "title": g.question_title(q),
        "html": html_with_images(q.question_html, urls),
        "image": urls.get(q.question_image or ""),
        "time_sec": q.time_sec,
    }


def _answer_view(g: Game, q, urls: dict[str, str]) -> dict:
    """Вопрос + эталон, зачётные, комментарий и картинка ответа."""
    return {
        **_question_view(g, q, urls),
        "answer_html": html_with_images(q.answer_html, urls),
        "accepted_html": html_with_images(q.accepted_html, urls),
        "comment_html": html_with_images(q.comment_html, urls),
        "answer_image": urls.get(q.answer_image or ""),
    }


def _team_scores(g: Game) -> dict:
    s = g.scores()
    teams = sorted(g.teams)
    rounds = [
        {"round": r, "points": {t: int(s.team_by_round.get(r, {}).get(t, 0)) for t in teams}}
        for r in range(1, (g.round or 0) + 1)
    ]
    return {
        "teams": teams,
        "names": {t: g.teams[t] for t in teams},
        "rounds": rounds,
        "total": {t: int(s.team_total.get(t, 0)) for t in teams},
    }


def _recap_view(g: Game, urls: dict[str, str]) -> dict:
    """Разбор по шагам: результат вопроса, затем шпион, обвинения и очки за вопрос."""
    s = g.scores()
    players = [
        scoring.Player(i, p.team)
        for i, p in enumerate(g.active_players(), start=1)
        if p.team in (1, 2)
    ]
    by_login = {p.login: i for i, p in enumerate(g.active_players(), start=1) if p.team in (1, 2)}
    questions = [scoring.Question(q.id, by_login.get(q.author), q.round) for q in g.data.questions]
    accusations = [
        scoring.Accusation(a.round, a.question_id, by_login[a.accuser], by_login[a.suspect])
        for a in g.accusations
        if a.accuser in by_login and a.suspect in by_login
    ]
    items = []
    for i, q in enumerate(g.data.questions):
        level = min(2, max(0, g.step - 2 * i))
        if level < 1:
            continue
        item = {
            **_answer_view(g, q, urls),
            "level": level,
            "team_results": [
                {
                    "team": t,
                    "name": g.teams[t],
                    "correct": g.marks.get((q.id, t)) if (q.id, t) in g.marks else None,
                }
                for t in (1, 2)
            ],
        }
        if level >= 2:
            author = g.player(q.author)
            item["author"] = (
                {"login": q.author, "team": author.team, "team_name": g.teams.get(author.team, "")}
                if author and author.team in (1, 2)
                else None
            )
            sq = scoring.Question(q.id, by_login.get(q.author), q.round)
            item["author_points"] = (
                scoring.author_points(
                    bool(g.marks.get((q.id, author.team))),
                    bool(g.marks.get((q.id, 2 if author.team == 1 else 1))),
                )
                if (
                    author
                    and author.team in (1, 2)
                    and (q.id, 1) in g.marks
                    and (q.id, 2) in g.marks
                )
                else 0
            )
            points = scoring.question_points(players, questions, g.marks, accusations, sq)
            item["points"] = sorted(
                (
                    {
                        "login": login,
                        "points": int(points[i]),
                        "team": next(
                            (p.team for p in g.active_players() if p.login == login), None
                        ),
                        "team_name": g.teams.get(
                            next((p.team for p in g.active_players() if p.login == login), 0), ""
                        ),
                    }
                    for login, i in by_login.items()
                    if points.get(i, 0) != 0
                ),
                key=lambda r: (-int(r["points"] or 0), str(r["login"])),
            )
            rows = []
            for a in g.accusations:
                if a.question_id != q.id or a.accuser not in by_login or a.suspect not in by_login:
                    continue
                correct = a.suspect == q.author
                rows.append(
                    {
                        "accuser": a.accuser,
                        "suspect": a.suspect,
                        "correct": correct,
                        "accuser_points": scoring.CORRECT_ACCUSATION_ACCUSER
                        if correct
                        else scoring.WRONG_ACCUSATION_ACCUSER,
                        "author_points": scoring.CORRECT_ACCUSATION_AUTHOR if correct else 0,
                    }
                )
            item["accusations"] = rows
        items.append(item)
    summary = None
    if g.step >= g.recap_steps_total():
        summary = []
        for p in g.active_players():
            if p.login not in by_login:
                continue
            mine = [a for a in g.accusations if a.accuser == p.login]
            correct = sum(1 for a in mine if g.data.author_of(a.question_id) == a.suspect)
            summary.append(
                {
                    "login": p.login,
                    "correct": correct,
                    "wrong": len(mine) - correct,
                    "points": int(s.accusation.get(by_login[p.login], 0)),
                }
            )
    return {
        "step": g.step,
        "total": g.recap_steps_total(),
        "questions": len(g.data.questions),
        "entries": items,
        "summary": summary,
        "auto": g.auto_step_ts is not None,
    }


def _totals_view(g: Game) -> dict:
    s = g.scores()
    idx = {p.login: i for i, p in enumerate(g.active_players(), start=1) if p.team is not None}
    rows: list[dict[str, Any]] = []
    for p in g.active_players():
        if p.login not in idx:
            continue
        i = idx[p.login]
        rows.append(
            {
                "login": p.login,
                "team": p.team,
                "team_name": g.teams.get(p.team, ""),
                "team_points": int(s.team_total.get(p.team, 0)),
                "personal": int(s.personal.get(i, 0)),
                "accusation": int(s.accusation.get(i, 0)),
                "total": int(s.total.get(i, 0)),
            }
        )
    rows.sort(key=lambda r: (-r["total"], r["login"]))
    best = max((r["total"] for r in rows), default=0)
    return {"rows": rows, "winners": [r["login"] for r in rows if r["total"] == best]}


def build_view(
    g: Game,
    role: str,
    settings,
    login: str | None = None,
    now: float | None = None,
    error: str | None = None,
    base: str | None = None,
    frag_url: str | None = None,
    cmd_url: str | None = None,
) -> dict:
    """Слепок данных для шаблона. Запрещённые в фазе данные сюда просто не попадают."""
    now = g.clock() if now is None else now
    event_id = g.event["id"]
    urls = image_urls(g)
    v: dict[str, Any] = {
        "role": role,
        "event_id": event_id,
        "event_name": g.event["name"],
        "phase": g.phase,
        "round": g.round,
        "rounds_total": g.rounds_total(),
        "pos": g.pos,
        "pos_total": len(g.round_questions()),
        "step": g.step,
        "version": g.version,
        "server_time": time.time(),
        "deadline_ts": g.deadline_ts,
        "paused_left": g.paused_left,
        "paused": g.paused_left is not None,
        "teams": [  # players: [{login, is_captain}] — капитан отмечен на ТВ, у игроков и в лобби
            {
                "idx": i,
                "name": n,
                "players": [
                    {"login": p.login, "is_captain": bool(p.is_captain)} for p in g.team_players(i)
                ],
            }
            for i, n in sorted(g.teams.items())
        ],
        "players": [
            {
                "login": p.login,
                "team": p.team,
                "team_name": g.teams.get(p.team or 0, ""),
                "is_captain": p.is_captain,
            }
            for p in g.active_players()
            if p.team is not None or role == "host" or g.phase == "SETUP"
        ],  # в лобби «Вошли» показывают и игроков без команды
        "join_url": settings.join_url(event_id),
        # ?s= меняется вместе с PUBLIC_URL: QR кэшируется 300 с, и после перезапуска с другим
        # адресом ТВ не должен показывать старый код
        "qr_join_src": (
            f"/e/{event_id}/qr/join.svg?s="
            f"{hashlib.sha256(settings.join_url(event_id).encode()).hexdigest()[:8]}"
        ),
        "error": error,
        "rules_html": g.rules,
        "host_login": g.effective_host,  # эффективный ведущий: не может быть капитаном
    }
    v["base"] = base or f"/e/{event_id}"
    v["frag_url"] = (
        frag_url
        or {
            "tv": f"/e/{event_id}/tv/frag",
            "host": f"/e/{event_id}/host/frag",
            "player": f"/e/{event_id}/play/frag",
        }[role]
    )
    v["cmd_url"] = cmd_url or (
        "" if role == "tv" else f"/e/{event_id}/{'host/cmd' if role == 'host' else 'play'}"
    )
    if g.phase in ("Q_DISCUSS", "Q_ANSWER", "Q_WAIT"):
        q = g.current_question()
        if q is not None:
            v["question"] = _question_view(g, q, urls)
            v["timer_total"] = q.time_sec if g.phase == "Q_DISCUSS" else ANSWER_WINDOW
    me = g.player(login) if login else None  # игрок сессии: и для игрока, и для ведущего-игрока
    if g.phase == "MOLE":
        ready, total = g.mole_counts()
        mole: dict[str, Any] = {
            "ready": ready,
            "total": total,
            "questions": [
                {
                    "num": q.num,
                    "title": cut_title(g.question_title(q), MOLE_OPTION_TITLE),
                    "title_full": text_of(q.question_html) or f"Вопрос {q.num}",
                }
                for q in g.round_questions()
            ],
            "suspects": [],
            "token_left": None,
            "done": None,
        }
        if me is not None and me.team is not None:
            # подозреваемые — только товарищи по команде, писавшие вопросы (авторы questions.json)
            mole["suspects"] = [
                p.login
                for p in g.team_players(me.team)
                if p.login != me.login and g.has_questions(p.login)
            ]
            mole["no_suspects"] = not mole["suspects"]
            mole["token_left"] = g.token_left(me.login)
            acc = g.accused_this_round(me.login)
            mole["done"] = (
                {"accused": acc.suspect}
                if acc
                else ("skipped" if g.skipped_this_round(me.login) else None)
            )
        v["mole"] = mole
    if g.phase == "REVIEW":
        q = g.review_question()
        if q is not None:
            v["review"] = {
                **_answer_view(g, q, urls),
                "teams": [
                    {
                        "idx": t,
                        "name": g.teams[t],
                        "answer": g.answers.get((q.id, t), ""),
                        "correct": g.marks.get((q.id, t)),
                    }
                    for t in sorted(g.teams)
                ],
            }
    _timer_view(v, now)
    if g.phase in ("SCORES", "RECAP", "TOTALS"):
        v["team_scores"] = _team_scores(g)
    if g.phase == "RECAP":
        v["recap"] = _recap_view(g, urls)
    if g.phase == "TOTALS":
        v["totals"] = _totals_view(g)
    if role == "host":
        v["host"] = {
            "missing_authors": [
                a
                for a in g.data.authors
                if not any(p.login == a and p.team is not None for p in g.players)
            ],
            "without_team": [p.login for p in g.active_players() if p.team is None],
            "warnings": g.data.warnings,
            "is_mock": bool(g.event["is_mock"]),
            "no_captain": [idx for idx in sorted(g.teams) if g.captain_of(idx) is None]
            if g.phase == "SETUP"
            else [],
            "fallback_ready": (
                settings.events_dir / event_id / "fallback" / f"{event_id}_game.html"
            ).is_file(),
            "fallback_draft": (
                read_draft_info(settings.events_dir, event_id)
                if g.event.get("intake_open")
                else None
            ),
            "intake_open": bool(g.event.get("intake_open")),
            "state_ready": (
                settings.events_dir / event_id / "fallback" / f"{event_id}_state.json"
            ).is_file(),
        }
    if role == "player" or login:
        p = g.player(login)
        me = {
            "login": login,
            "team": None,
            "team_name": "",
            "is_captain": False,
            "draft": "",
            "submitted": False,
        }
        if p is not None:
            me.update(
                team=p.team,
                team_name=g.teams.get(p.team or 0, ""),
                is_captain=p.is_captain,
            )
            current = g.current_question()
            if p.team is not None and g.phase in ("Q_DISCUSS", "Q_ANSWER") and current is not None:
                # черновик = сохранённый ответ команды: поле показывается только капитану,
                # но капитаном могут назначить после открытия страницы
                text = g.answers.get((current.id, p.team), "")
                me["draft"] = text
                me["submitted"] = bool(text)
        v["me"] = me
    return v


def render_fragment(template: str, v: dict) -> str:
    return templates.env.get_template(template).render(v=v)
