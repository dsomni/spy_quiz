"""Безопасное превью игры: ТВ, игрок и тестовый резервный комплект без спойлеров.

Источник — таблица questions (compile_questions с load_assets=False): работает во время сбора
вопросов, до первой сборки и после возобновления приёма. Вопросы скремблируются (scramble),
картинки заменяются SVG-плейсхолдерами тех же пропорций, в БД игры и в events/<id>/ ничего
не пишется. Состояние экранов — «сухая» Game (Game.dry) с детерминированными ответами,
отметками и обвинениями; очки считает настоящий scoring.
"""

import random
from dataclasses import dataclass, field
from pathlib import Path

from fastapi.responses import Response

from .db import Database
from .fallback_html import Roster
from .game import Game
from .loader import Question
from .scramble import placeholder_data_uri, placeholder_svg, scramble_html
from .service import EventData, RuleError, build_rounds, compile_questions, rules_text


class PreviewError(RuleError):
    """Превью нельзя построить (нет вопросов)."""


@dataclass
class PreviewData:
    event: dict
    data: EventData
    players: list  # [{'login', 'team', 'is_captain'}]
    teams: dict
    rules: str
    skipped: list[dict]
    fake_players: bool
    image_sizes: dict = field(default_factory=dict)

    @property
    def rounds(self) -> int:
        return len(self.data.rounds)


FAKE_PLAYERS = [
    ("verylonglogin.player01", 1, True),
    ("player02", 1, False),
    ("player03", 1, False),
    ("player04", 2, True),
    ("player05", 2, False),
    ("player06", 2, False),
]


def build_preview_data(settings, db: Database, event: dict) -> PreviewData:
    """Скремблированные вопросы, раунды по seed/min_round_size/round_mode события, состав."""
    compiled = compile_questions(settings, db, event["id"], skip_invalid=True, load_assets=False)
    if not compiled.ok or not compiled.payload or not compiled.questions:
        raise PreviewError("нет ни одного готового вопроса")
    placeholder = f"/admin/events/{event['id']}/preview/placeholder.svg"
    sizes = dict(compiled.image_sizes)

    def placeholder_url(rel):
        w, h = sizes.get(rel, (800, 600))
        return f"{placeholder}?w={w}&h={h}"

    questions: list[Question] = []
    for raw in compiled.payload["questions"]:
        questions.append(
            Question(
                id=raw["id"],
                author=raw["author"],
                index=int(raw["index"]),
                question_html=scramble_html(raw["question_html"]),
                answer_html=scramble_html(raw["answer_html"]),
                accepted_html=scramble_html(raw.get("accepted_html") or ""),
                comment_html=scramble_html(raw.get("comment_html") or ""),
                question_image=placeholder_url(raw["question_image"])
                if raw.get("question_image")
                else None,
                answer_image=placeholder_url(raw["answer_image"])
                if raw.get("answer_image")
                else None,
                time_sec=int(raw.get("time_sec") or 60),
            )
        )
    rounds = build_rounds(
        questions,
        int(event["seed"]),
        int(event["min_round_size"]),
        event.get("round_mode") or "by_order",
    )
    data = EventData(list(compiled.payload["authors"]), [q for r in rounds for q in r], rounds, [])
    rows = db.list_players(event["id"]) if db is not None else []
    rows = [r for r in rows if r["team"] in (1, 2)]  # без команды в игре не участвуют
    if rows:
        players = [
            {"login": p["login"], "team": p["team"], "is_captain": bool(p["is_captain"])}
            for p in rows
        ]
        teams = db.list_teams(event["id"])
        fake = False
    else:
        players = [
            {"login": login, "team": team, "is_captain": captain}
            for login, team, captain in FAKE_PLAYERS
        ]
        teams = {1: "Команда 1", 2: "Команда 2"}
        fake = True
        # авторы становятся условными игроками (сначала капитаны) — чтобы состав был играбельным
        fake_authors = {login: (team, captain) for login, team, captain in FAKE_PLAYERS}
        author_map = dict(zip(list(data.authors), fake_authors, strict=False))
        for q in data.questions:
            if q.author in author_map:
                q.author = author_map[q.author]
        for r in rounds:
            for q in r:
                if q.author in author_map:
                    q.author = author_map[q.author]
        data.authors = list(author_map.values())
        for i, a in enumerate(author_map.values()):
            compiled.payload["authors"][i] = a
    return PreviewData(
        event=event,
        data=data,
        players=players,
        teams=teams,
        rules=rules_text(settings.events_dir, event["id"]),
        skipped=list(compiled.skipped),
        fake_players=fake,
        image_sizes=sizes,
    )


def steps(pd: PreviewData) -> list[dict]:
    """Шаги настоящей игры: лобби, раунды, вопросы, крот, проверка, счёт, разбор, итоги."""
    out = [
        {
            "phase": "SETUP",
            "round": None,
            "pos": None,
            "step": 0,
            "label": "Лобби",
            "group": "Лобби",
        }
    ]
    for r in range(1, pd.rounds + 1):
        n = len(pd.data.rounds[r - 1])
        out.append(
            {
                "phase": "READY",
                "round": r,
                "pos": None,
                "step": 0,
                "label": f"Раунд {r}",
                "group": f"Раунд {r}",
            }
        )
        for pos in range(1, n + 1):
            for phase, name in (
                ("Q_DISCUSS", "Обсуждение"),
                ("Q_ANSWER", "Запись ответа"),
                ("Q_WAIT", "Ожидание"),
            ):
                out.append(
                    {
                        "phase": phase,
                        "round": r,
                        "pos": pos,
                        "step": 0,
                        "label": f"Вопрос {pos} · {name}",
                        "group": f"Раунд {r}",
                    }
                )
        out.append(
            {
                "phase": "MOLE",
                "round": r,
                "pos": None,
                "step": 0,
                "label": "Выбор крота",
                "group": f"Раунд {r}",
            }
        )
        for i in range(n):
            out.append(
                {
                    "phase": "REVIEW",
                    "round": r,
                    "pos": None,
                    "step": i,
                    "label": f"Проверка · вопрос {i + 1}",
                    "group": f"Раунд {r}",
                }
            )
        out.append(
            {
                "phase": "SCORES",
                "round": r,
                "pos": None,
                "step": 0,
                "label": "Счёт",
                "group": f"Раунд {r}",
            }
        )
    total = 2 * len(pd.data.questions) + 1
    for step in range(0, total + 1):
        label = "Сводка обвинений" if step == total else f"Разбор · шаг {step}"
        out.append(
            {
                "phase": "RECAP",
                "round": pd.rounds,
                "pos": None,
                "step": step,
                "label": label,
                "group": "Разбор",
            }
        )
    out.append(
        {
            "phase": "TOTALS",
            "round": pd.rounds,
            "pos": None,
            "step": 0,
            "label": "Итоги",
            "group": "Итоги",
        }
    )
    for n, item in enumerate(out):
        item["n"] = n
    return out


def dry_game(pd: PreviewData, step: dict) -> Game:
    """Сухая игра для шага: ответы, отметки, жетоны и обвинения детерминированы."""
    from .game import Accusation, Player

    event_id = pd.event["id"]
    rng = random.Random(f"preview:{event_id}")
    g = Game.dry(pd.event, pd.data, pd.rules)
    # адреса картинок (плейсхолдеры) уже готовы: public_images maps «путь → адрес» 1:1
    g.public_images = {
        rel: rel for q in pd.data.questions for rel in (q.question_image, q.answer_image) if rel
    }
    g.teams = dict(pd.teams) or {1: "Команда 1", 2: "Команда 2"}
    g.players = [Player(p["login"], p["team"], p["is_captain"]) for p in pd.players]
    # в превью обе команды должны быть непустыми: подсчёт очков ищет команду противника
    for team in (1, 2):
        if not any(p.team == team for p in g.players):
            g.players.append(Player(f"player0{team}", team, False))
    phase = step["phase"]
    g.phase = phase
    g.round = step["round"]
    g.pos = step["pos"]
    g.step = step["step"]
    if phase in ("Q_DISCUSS", "Q_ANSWER"):
        g.deadline_ts = 1.0
    if phase in ("Q_ANSWER", "Q_WAIT", "MOLE", "REVIEW", "SCORES", "RECAP", "TOTALS"):
        # ответы и отметки уже сыгранных вопросов: прошлые раунды и более ранние вопросы текущего
        in_round = phase in ("Q_DISCUSS", "Q_ANSWER")
        for r in range(1, (g.round or 0) + 1):
            for i, q in enumerate(pd.data.rounds[r - 1]):
                played = r < g.round or not in_round or i < (g.pos or 0) - 1
                if not played:
                    continue
                if rng.random() < 0.8:
                    g.answers[(q.id, 1)] = f"Ответ команды 1 на вопрос {q.num}"
                if rng.random() < 0.8:
                    g.answers[(q.id, 2)] = f"Ответ команды 2 на вопрос {q.num}"
                if rng.random() < 0.85:
                    g.marks[(q.id, 1)] = rng.random() < 0.7
                if rng.random() < 0.85:
                    g.marks[(q.id, 2)] = rng.random() < 0.5
    if phase == "REVIEW":
        # на проверке текущего вопроса отметок ещё нет
        q = pd.data.rounds[g.round - 1][g.step]
        g.marks.pop((q.id, 1), None)
        g.marks.pop((q.id, 2), None)
    if phase in ("SCORES", "RECAP", "TOTALS"):
        for q in pd.data.rounds[g.round - 1]:
            g.marks.setdefault((q.id, 1), True)
            g.marks.setdefault((q.id, 2), False)
    if phase in ("SCORES", "RECAP", "TOTALS"):
        rounds_done = range(1, (g.round or 0) + 1)
    elif phase == "MOLE":
        rounds_done = [g.round]
    else:
        rounds_done = []
    for r in rounds_done:
        qs = pd.data.rounds[r - 1]
        accusers = [p for p in g.players if p.team is not None]
        rng.shuffle(accusers)
        for i, p in enumerate(accusers):
            if i % 5 == 4:
                g.skips.add((r, p.login))
                continue
            if i % 7 == 6:
                continue  # без обвинения
            mates = [
                other
                for other in g.players
                if other.team == p.team
                and other.login != p.login
                and other.login in pd.data.authors
            ]
            if not mates:
                g.skips.add((r, p.login))
                continue
            author = rng.choice(mates)
            q = rng.choice(qs)
            correct = (i % 3 != 0) and author.login == q.author
            suspect = author if correct else rng.choice(mates)
            if suspect.login == q.author and not correct:
                correct = True
            g.accusations.append(Accusation(r, p.login, q.id, suspect.login))
    return g


def _me(pd: PreviewData, login: str | None, captain: bool, team: int | None):
    return {"login": login, "captain": captain, "team": team}


APP_TEMPLATE = {"tv": "_app_tv.html", "player": "_app_player.html"}


def step_view(
    pd: PreviewData,
    step: dict,
    role: str,
    login: str | None = None,
    captain: bool = False,
    team: int | None = None,
    settings=None,
    nav: dict | None = None,
) -> dict:
    """Данные шага для того же шаблона, что и в реальной игре (_app_player/_app_tv).

    nav — поля шапки (user/csrf/is_admin); в превью is_admin всегда False, чтобы шапка была
    как у обычного игрока (домик, логин, «Выйти»), а CSRF — настоящий, от сессии админа.
    """
    from .render import build_view

    g = dry_game(pd, step)
    if role == "player" and login:
        # игрок, от чьего имени смотрят, в текущем раунде ещё не обвинял и не пропускал:
        # иначе вместо формы крота показывался бы чужой готовый выбор
        rnd = g.round
        g.accusations = [a for a in g.accusations if not (a.round == rnd and a.accuser == login)]
        g.skips = {sk for sk in g.skips if sk != (rnd, login)}
    if role == "player":
        me = g.player(login) if login else None
        if me is None and login:  # капитан от имени игрока без записи — добавляем
            me_player = type(g.players[0])(login, team, captain)
            g.players.append(me_player)
            me = me_player
        view = build_view(g, "player", settings, login=login, base="#", frag_url="#", cmd_url="#")
        if (captain or team) and view.get("me") is not None:
            view["me"]["team"] = team if team else view["me"]["team"]
            view["me"]["team_name"] = pd.teams.get(view["me"]["team"] or 0, "")
            view["me"]["is_captain"] = captain
    else:
        view = build_view(g, "tv", settings)
    view["preview"] = True  # в шаблонах отключает опрос htmx и таймеры
    view["error"] = None
    if view.get("deadline_ts") or view.get("paused"):  # таймер стоит на полном времени
        view["timer_left"] = int(view.get("timer_total") or 10)
        view["timer_pct"] = 100
    view.update({"user": login or "", "csrf": "", "is_admin": False})
    if nav:
        view.update(nav)
        view["is_admin"] = False
    return view


def render_step(
    pd: PreviewData,
    step: dict,
    role: str,
    login: str | None = None,
    captain: bool = False,
    team: int | None = None,
    settings=None,
    nav: dict | None = None,
) -> str:
    """Весь #app шага (шапка игрока + сцена или ТВ) — то, что морфится в превью."""
    from .render import render_fragment

    return render_fragment(
        APP_TEMPLATE[role], step_view(pd, step, role, login, captain, team, settings, nav)
    )


def placeholder_response(width: int, height: int) -> Response:
    w = max(1, min(int(width), 10000))
    h = max(1, min(int(height), 10000))
    return Response(
        placeholder_svg(w, h), media_type="image/svg+xml", headers={"Cache-Control": "no-store"}
    )


def build_test_kit(settings, db: Database, event: dict) -> str:
    """Тестовый резервный комплект из скремблированных данных — HTML строкой, без записи на диск."""
    from .fallback_html import build as build_html

    pd = build_preview_data(settings, db, event)
    roster_rows = pd.players
    roster = Roster(roster_rows, pd.teams, list(pd.data.authors))
    # картинки — data-URI плейсхолдеры (файл самодостаточный)
    for q in pd.data.questions:
        for f in ("question_image", "answer_image"):
            rel = getattr(q, f)
            if rel:
                w, h = (800, 600)
                if "w=" in rel:
                    try:
                        w = int(rel.split("w=")[1].split("&")[0])
                        h = int(rel.split("h=")[1])
                    except (ValueError, IndexError):
                        pass
                setattr(q, f, placeholder_data_uri(w, h))
    import tempfile

    with tempfile.TemporaryDirectory(prefix="spyquiz-preview-kit-") as tmp:
        path = Path(tmp) / f"{event['id']}_preview_game.html"
        build_html(path, event, pd.data, pd.rules, Path(tmp), roster, preview=True)
        return path.read_text(encoding="utf-8")
