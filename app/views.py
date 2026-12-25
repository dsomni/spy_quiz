"""Публичное и приватное состояние (раздел 8 ТЗ + дополнения).

Сервер никогда не отправляет «сырое» состояние: только слепок view_for(role, player_id, st).
Вопросы наружу идут под ссылкой «раунд-позиция»; настоящий id и автор — только в разборе финала
и только до текущего шага.
"""

import time

from . import scoring
from .sanitize import sanitize_html, text_of
from .state import (
    FINAL_AUTO_INTERVAL,
    RECAP_SUBSTEPS,
    GameState,
    Phase,
    question_ref,
)

ROLES = ("tv", "host", "player", "captain")
RECAP_PHASES = (Phase.FINAL_RECAP, Phase.FINAL_TOTALS, Phase.FINAL_WINNER)
SCORE_PHASES = (Phase.ROUND_SCORES, Phase.FINAL_TOTALS, Phase.FINAL_WINNER)


def public_teams(st: GameState) -> list[dict]:
    return [{"id": t.id, "name": t.name, "captain_id": t.captain_id} for t in st.teams]


def public_players(st: GameState) -> list[dict]:
    return [
        {
            "id": p.id,
            "login": p.login,
            "team_id": p.team_id,
            "status": p.status,
            "has_questions": p.has_questions,
            "is_captain": st.is_captain(p.id),
        }
        for p in st.players
    ]


def image_url(event_id: str, q, kind: str) -> str | None:
    """Публичный адрес картинки по ссылке «раунд-позиция».

    Имя файла (в нём логин автора) наружу не идёт.
    """
    path = q.question_image if kind == "q" else q.answer_image
    return f"/e/{event_id}/img/{question_ref(q)}/{kind}" if path else None


def public_question(q, event_id: str = "") -> dict:
    """Текст, картинка и таймер вопроса — без ответа, комментария и автора."""
    return {
        "ref": question_ref(q),
        "round": q.round,
        "pos": q.pos,
        "question_html": sanitize_html(q.question_html),
        "question_image": image_url(event_id, q, "q"),
        "time_sec": q.time_sec,
        "label": q.label,
    }


def qr_payload(st: GameState) -> dict:
    """QR игроков — всегда; QR ведущего — только в лобби и пока ведущий его не скрыл."""
    qr = {"join": f"/e/{st.event_id}/qr/join.svg", "host": None, "host_url": None}
    if st.phase is Phase.SETUP and not st.host_qr_hidden and st.host_token:
        qr["host"] = f"/e/{st.event_id}/qr/host.svg?token={st.host_token}"
        public = st.join_url.removesuffix(f"/e/{st.event_id}/join")
        qr["host_url"] = f"{public}/e/{st.event_id}/host/enter?token={st.host_token}"
    return qr


def mole_payload(st: GameState) -> dict:
    ready = st.mole_ready_set()
    eligible = [p.id for p in st.active_players() if p.team_id is not None]
    return {
        "ready": len(ready & set(eligible)),
        "total": len(eligible),
        "questions": [{"ref": question_ref(q), "label": q.label} for q in st.round_questions()],
    }


def review_payload(st: GameState) -> dict:
    """Эталон, комментарий и ответы обеих команд — только для вопроса на review_pos."""
    q = st.review_question()
    if q is None:
        return {}
    teams = []
    for t in st.teams:
        ans = st.answers.get((q.id, t.id))
        mark = st.marks.get((q.id, t.id))
        teams.append(
            {"id": t.id, "name": t.name, "answer": ans.text if ans else "", "correct": mark}
        )
    return {
        **public_question(q, st.event_id),
        "answer_html": sanitize_html(q.answer_html),
        "accepted_html": sanitize_html(q.accepted_html),
        "comment_html": sanitize_html(q.comment_html),
        "answer_image": image_url(st.event_id, q, "a"),
        "teams": teams,
    }


def _scores(st: GameState, rounds_upto: int | None) -> scoring.Scores:
    players, questions, marks, accusations, teams = st.scoring_inputs(rounds_upto)
    return scoring.compute_scores(players, questions, marks, accusations, teams)


def team_scores_payload(st: GameState, rounds_upto: int | None = None) -> dict:
    teams = [t.id for t in st.teams]
    upto = st.scores_locked_upto if rounds_upto is None else rounds_upto
    s = _scores(st, upto)
    by_round = {}
    for rnd in range(1, (upto or 0) + 1):
        row = s.team_by_round.get(rnd, {})
        by_round[str(rnd)] = {str(t): int(row.get(t, 0)) for t in teams}
    return {
        "rounds": list(range(1, (upto or 0) + 1)),
        "by_round": by_round,
        "total": {str(t): int(s.team_total.get(t, 0)) for t in teams},
    }


def _person(st: GameState, player_id: int | None) -> dict:
    p = st.player(player_id)
    return {"id": p.id, "login": p.login} if p else {"id": None, "login": "?"}


def final_recap_payload(st: GameState) -> dict:
    """Разбор по вопросам: данные отдаются только до текущего шага.

    Шаги на вопрос: 1) вопрос, эталон и ответы команд; 2) автор и его личные очки;
    3) обвинения по вопросу. После всех вопросов — сводка обвинений.
    """

    if st.phase not in RECAP_PHASES:
        return {}
    team_ids = [t.id for t in st.teams]
    accusations_by_q: dict[str, list] = {}
    for a in st.accusations:
        accusations_by_q.setdefault(a.question_id, []).append(a)
    author_of = {q.id: q.author_id for q in st.questions}
    items = []
    for i, q in enumerate(st.questions):
        level = min(RECAP_SUBSTEPS, max(0, st.final_step - RECAP_SUBSTEPS * i))
        if level < 1:
            continue
        author = st.player(q.author_id)
        own_team = author.team_id if author else None
        own_correct = bool(st.marks.get((q.id, own_team))) if own_team in team_ids else False
        other_teams = [t for t in team_ids if t != own_team]
        other_correct = bool(st.marks.get((q.id, other_teams[0]))) if other_teams else False
        title = text_of(q.question_html)
        if len(title) > 90:
            title = title[:90].rstrip() + "…"
        item: dict = {
            "id": question_ref(q),
            "ref": question_ref(q),
            "num": i + 1,
            "round": q.round,
            "pos": q.pos,
            "title": title,
            "question_html": sanitize_html(q.question_html),
            "question_image": image_url(st.event_id, q, "q"),
            "answer_html": sanitize_html(q.answer_html),
            "accepted_html": sanitize_html(q.accepted_html),
            "comment_html": sanitize_html(q.comment_html),
            "answer_image": image_url(st.event_id, q, "a"),
            "author_team_correct": own_correct,
            "other_team_correct": other_correct,
            "level": level,
        }
        if level >= 2:
            item["author"] = {**_person(st, q.author_id), "team_id": own_team}
            item["author_team_name"] = st.team_name(own_team)
            item["author_points"] = scoring.author_points(own_correct, other_correct)
        if level >= 3:
            rows = []
            for a in accusations_by_q.get(q.id, []):
                correct = author_of.get(q.id) == a.suspect_id
                rows.append(
                    {
                        "accuser": _person(st, a.accuser_id),
                        "suspect": _person(st, a.suspect_id),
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
    if st.final_step >= st.recap_steps_total():
        summary = []
        for p in st.active_players():
            mine = [a for a in st.accusations if a.accuser_id == p.id]
            correct = sum(1 for a in mine if author_of.get(a.question_id) == a.suspect_id)
            wrong = len(mine) - correct
            summary.append(
                {
                    "player_id": p.id,
                    "login": p.login,
                    "correct": correct,
                    "wrong": wrong,
                    "points": correct * scoring.CORRECT_ACCUSATION_ACCUSER
                    + wrong * scoring.WRONG_ACCUSATION_ACCUSER,
                }
            )
        summary.sort(key=lambda r: (-r["points"], r["login"]))
    return {
        "step": st.final_step,
        "steps_total": st.recap_steps_total(),
        "auto": st.final_auto,
        "interval": FINAL_AUTO_INTERVAL,
        "items": items,
        "summary": summary,
    }


def totals_rows(st: GameState) -> list[dict]:
    players, questions, marks, accusations, teams = st.scoring_inputs()
    s = scoring.compute_scores(players, questions, marks, accusations, teams)
    rows = []
    for p in players:
        pl = st.player(p.id)
        rows.append(
            {
                "player_id": p.id,
                "login": pl.login if pl else "",
                "team_id": p.team_id,
                "team_name": st.team_name(p.team_id),
                "team_points": int(s.team_total.get(p.team_id, 0)),
                "personal": int(s.personal.get(p.id, 0)),
                "accusation": int(s.accusation.get(p.id, 0)),
                "total": int(s.total.get(p.id, 0)),
            }
        )
    return sorted(rows, key=lambda r: (-r["total"], r["login"]))


def final_totals_payload(st: GameState) -> dict:
    rows = totals_rows(st)
    out: dict = {"rows": rows}
    if st.phase is Phase.FINAL_WINNER:
        best = max((r["total"] for r in rows), default=0)
        out["winners"] = [r["login"] for r in rows if r["total"] == best]
    return out


def host_payload(st: GameState) -> dict:
    """То, что нужно только ведущему: статусы игроков, запросы входа, счётчик готовности."""
    claims = []
    if st.db is not None:
        for c in st.db.list_claims(st.event_id):
            p = st.player(c.player_id)
            claims.append({"id": c.id, "login": p.login if p else "?"})
    return {
        "status": st.status,
        "is_mock": st.is_mock,
        "warnings": list(st.settings.get("warnings", [])),
        "pending": [p.id for p in st.players if p.status == "pending"],
        "connected": sorted(st.connected),
        "claims": claims,
        "review_pos": st.review_pos,
        "scores_locked_upto": st.scores_locked_upto,
        "final_step": st.final_step,
        "final_auto": st.final_auto,
        "host_qr_hidden": st.host_qr_hidden,
        "tokens": {str(p.id): st.tokens_left(p.id) for p in st.active_players()},
    }


def me_payload(st: GameState, player_id: int) -> dict:
    p = st.player(player_id)
    if p is None:
        return {"unknown": True}
    ref_of = {q.id: question_ref(q) for q in st.questions}
    me = {
        "id": p.id,
        "login": p.login,
        "team_id": p.team_id,
        "team_name": st.team_name(p.team_id),
        "is_captain": st.is_captain(p.id),
        "status": p.status,
        "has_questions": p.has_questions,
        "tokens_left": st.tokens_left(p.id),
        "mole_ready": st.is_mole_ready(p.id),
        "accusations": [
            {
                "round": a.round,
                "ref": ref_of.get(a.question_id, ""),
                "question_label": st.question_label(a.question_id),
                "suspect_id": a.suspect_id,
                "suspect_login": _person(st, a.suspect_id)["login"],
            }
            for a in st.accusations
            if a.accuser_id == p.id
        ],
    }
    teammates = [
        x.id
        for x in st.active_players()
        if x.team_id is not None and x.team_id == p.team_id and x.id != p.id and x.has_questions
    ]
    me["can_accuse"] = (
        st.phase is Phase.MOLE_VOTE
        and me["tokens_left"] > 0
        and bool(teammates)
        and not me["mole_ready"]
    )
    if me["is_captain"] and st.phase in (Phase.Q_DISCUSS, Phase.Q_ANSWER):
        q = st.current_question()
        if q is not None and p.team_id is not None:
            ans = st.answers.get((q.id, p.team_id))
            me["draft"] = ans.text if ans else ""
            me["submitted"] = bool(ans and ans.submitted_at is not None)
    return me


def view_for(role: str, player_id: int | None, st: GameState) -> dict:
    """Возвращает JSON-слепок, подходящий роли: 'tv' | 'host' | 'player' | 'captain'."""
    role = "player" if role == "captain" else role
    if role not in ROLES:
        raise ValueError(f"unknown role: {role}")
    base = {
        "version": st.version,
        "phase": st.phase.value,
        "round": st.round,
        "pos": st.pos,
        "rounds_total": st.rounds_total(),
        "pos_total": len(st.round_questions()) if st.round else 0,
        "server_time": time.time(),
        "deadline_ts": st.deadline_ts,
        "paused": st.paused_left is not None,
        "paused_left": st.paused_left,
        "teams": public_teams(st),
        "players": public_players(st),
        "event": {"id": st.event_id, "name": st.event_name},
        "join_url": st.join_url,
        "qr": qr_payload(st),
    }
    if st.phase in (Phase.Q_DISCUSS, Phase.Q_ANSWER, Phase.Q_DONE):
        q = st.current_question()
        if q is not None:
            base["question"] = public_question(q, st.event_id)
            base["timer_total"] = q.time_sec if st.phase is Phase.Q_DISCUSS else st.answer_window
    if st.phase is Phase.MOLE_VOTE:
        base["mole"] = mole_payload(st)
    if st.phase is Phase.REVIEW:
        base["review"] = review_payload(st)
    if st.phase is Phase.FINAL_RECAP:
        base["final"] = final_recap_payload(st)
        base["timer_total"] = FINAL_AUTO_INTERVAL
    if st.phase in (Phase.FINAL_TOTALS, Phase.FINAL_WINNER):
        base["final"] = final_totals_payload(st)
    if st.phase in SCORE_PHASES:
        base["team_scores"] = team_scores_payload(st)
    if role == "host":
        base["host"] = host_payload(st)
    if role == "player" and player_id is not None:
        base["me"] = me_payload(st, player_id)
    return base
