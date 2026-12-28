"""Серверный рендер (разделы 7–8): в шаблон попадают только данные, разрешённые роли и фазе."""

import hashlib
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.templating import Jinja2Templates

from . import scoring
from .game import ANSWER_WINDOW, Game
from .sanitize import sanitize_html
from .textutil import md_to_html

templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


templates.env.filters["md"] = md_to_html


def format_ts(value) -> str:
    """Метка времени UTC в человекочитаемый вид для шаблонов (срок приёма)."""
    try:
        return datetime.fromtimestamp(float(value), UTC).strftime("%d.%m.%Y %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return "—"


templates.env.filters["dt"] = format_ts


def image_urls(g: Game) -> dict[str, str]:
    """Карта «файл из assets/ -> публичный адрес» (data/public/<id>/map.json).

    Исходные имена файлов содержат логин автора; наружу уходят только адреса со случайным токеном.
    """
    return dict(getattr(g, "public_images", None) or {})


def html_with_images(g: Game, html: str, urls: dict[str, str]) -> str:
    import re

    def repl(m: re.Match) -> str:
        url = urls.get(m.group(1))
        return f'src="{url}"' if url else ""  # отклонённая картинка не показывается вовсе

    return re.sub(r'src="(assets/[^"]+)"', repl, sanitize_html(html))


def slug_tag(slug: str) -> str:
    """Кэш-бастер для QR ведущего: меняется при перевыпуске ссылки, сам slug не раскрывает."""
    return hashlib.sha256(slug.encode()).hexdigest()[:8]


def _timer_view(v: dict, now: float) -> None:
    """Начальное значение таймера считает сервер: в HTML никогда не бывает «--»."""
    if not (v["deadline_ts"] or v["paused"]):
        return
    left = v["paused_left"] if v["paused"] else max(0.0, v["deadline_ts"] - now)
    total = v.get("timer_total") or 10
    v["timer_left"] = int(left + 0.999)  # ceil: «60» видно ровно секунду
    v["timer_pct"] = round(min(1.0, left / total) * 100)


def _question_view(g: Game, q, urls: dict[str, str]) -> dict:
    return {
        "num": q.num,
        "round": q.round,
        "pos": q.pos,
        "title": g.question_title(q),
        "html": html_with_images(g, q.question_html, urls),
        "image": urls.get(q.question_image or ""),
        "time_sec": q.time_sec,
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
    """Разбор по шагам.

    Шаг 1 — вопрос, эталон и результат; шаг 2 — автор и обвинения; затем сводка.
    """
    s = g.scores()
    idx = {p.login: i for i, p in enumerate(g.active_players(), start=1) if p.team is not None}
    items = []
    for i, q in enumerate(g.data.questions):
        level = min(2, max(0, g.step - 2 * i))
        if level < 1:
            continue
        author = g.player(q.author)
        own_team = author.team if author else None
        own = bool(g.marks.get((q.id, own_team))) if own_team in g.teams else False
        other_teams = [t for t in g.teams if t != own_team]
        other = bool(g.marks.get((q.id, other_teams[0]))) if other_teams else False
        item = {
            **_question_view(g, q, urls),
            "level": level,
            "answer_html": html_with_images(g, q.answer_html, urls),
            "accepted_html": html_with_images(g, q.accepted_html, urls),
            "comment_html": html_with_images(g, q.comment_html, urls),
            "answer_image": urls.get(q.answer_image or ""),
            "author_team_correct": own,
            "other_team_correct": other,
            "answers": [
                {"team": t, "name": g.teams[t], "text": g.answers.get((q.id, t), "")}
                for t in sorted(g.teams)
            ],
        }
        if level >= 2:
            item["author"] = {
                "login": q.author,
                "team": own_team,
                "team_name": g.teams.get(own_team, ""),
            }
            item["author_points"] = scoring.author_points(own, other) if own_team in g.teams else 0
            rows = []
            for a in g.accusations:
                if a.question_id != q.id or a.accuser not in idx or a.suspect not in idx:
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
            if p.login not in idx:
                continue
            mine = [a for a in g.accusations if a.accuser == p.login]
            correct = sum(1 for a in mine if g.data.author_of(a.question_id) == a.suspect)
            summary.append(
                {
                    "login": p.login,
                    "correct": correct,
                    "wrong": len(mine) - correct,
                    "points": int(s.accusation.get(idx[p.login], 0)),
                }
            )
    return {
        "step": g.step,
        "total": g.recap_steps_total(),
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
        "teams": [
            {"idx": i, "name": n, "players": [p.login for p in g.team_players(i)]}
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
            if p.team is not None or role == "host"
        ],
        "join_url": settings.join_url(event_id),
        # ?s= меняется вместе с PUBLIC_URL: QR кэшируется 300 с, и после перезапуска с другим
        # адресом ТВ не должен показывать старый код
        "qr_join_src": f"/e/{event_id}/qr/join.svg?s={slug_tag(settings.join_url(event_id))}",
        "qr_host_src": None,
        "host_url": None,
        "error": error,
        "rules_html": g.rules,
    }
    if g.phase == "SETUP" and g.host_qr_visible:
        # ?s= меняется при перевыпуске ссылки: morph обновит src, не пересоздавая <img>
        v["qr_host_src"] = f"/e/{event_id}/qr/host.svg?s={slug_tag(g.event['host_slug'])}"
        v["host_url"] = f"{settings.public_url}/e/{event_id}/h/{g.event['host_slug']}"
    v["base"] = f"/e/{event_id}"
    v["host_base"] = f"/e/{event_id}/h/{g.event['host_slug']}"
    v["frag_url"] = {
        "tv": f"/e/{event_id}/tv/frag",
        "host": f"/e/{event_id}/h/{g.event['host_slug']}/frag",
        "player": f"/e/{event_id}/p/{login}/frag",
    }[role]
    v["cmd_url"] = (
        {
            "host": f"/e/{event_id}/h/{g.event['host_slug']}/cmd",
            "player": f"/e/{event_id}/p/{login}",
        }[role]
        if role != "tv"
        else ""
    )
    if g.phase in ("Q_DISCUSS", "Q_ANSWER", "Q_WAIT"):
        q = g.current_question()
        if q is not None:
            v["question"] = _question_view(g, q, urls)
            v["timer_total"] = q.time_sec if g.phase == "Q_DISCUSS" else ANSWER_WINDOW
    if g.phase == "MOLE":
        ready, total = g.mole_counts()
        me = g.player(login) if role == "player" else None
        mole: dict[str, Any] = {
            "ready": ready,
            "total": total,
            "questions": [
                {"num": q.num, "title": g.question_title(q)} for q in g.round_questions()
            ],
            "suspects": [],
            "token_left": None,
            "done": None,
        }
        if me is not None and me.team is not None:
            mole["suspects"] = [
                p.login
                for p in g.team_players(me.team)
                if p.login != me.login and g.has_questions(p.login)
            ]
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
                **_question_view(g, q, urls),
                "answer_html": html_with_images(g, q.answer_html, urls),
                "accepted_html": html_with_images(g, q.accepted_html, urls),
                "comment_html": html_with_images(g, q.comment_html, urls),
                "answer_image": urls.get(q.answer_image or ""),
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
        in_teams = {p.login for p in g.active_players() if p.team in g.teams}
        v["host"] = {
            "missing_authors": [a for a in g.data.authors if a not in in_teams],
            "pending": [p.login for p in g.pending_players()],
            "without_team": [p.login for p in g.active_players() if p.team is None],
            "warnings": g.data.warnings,
            "is_mock": bool(g.event["is_mock"]),
            "host_url": f"{settings.public_url}/e/{event_id}/h/{g.event['host_slug']}",
            "qr_visible": g.host_qr_visible,
            "fallback_ready": (
                settings.events_dir / event_id / "fallback" / f"{event_id}_game.html"
            ).is_file(),
            "state_ready": (
                settings.events_dir / event_id / "fallback" / f"{event_id}_state.json"
            ).is_file(),
        }
    if role == "player":
        p = g.player(login)
        me = {
            "login": login,
            "team": None,
            "team_name": "",
            "is_captain": False,
            "status": None,
            "draft": "",
            "submitted": False,
        }
        if p is not None:
            me.update(
                team=p.team,
                team_name=g.teams.get(p.team or 0, ""),
                is_captain=p.is_captain,
                status=p.status,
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
