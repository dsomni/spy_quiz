"""Утечки в HTML: в каждой фазе и роли нет автора, эталона, чужих обвинений и QR после скрытия."""

import re
from dataclasses import replace

import pytest

from app.config import Settings
from app.db import Database
from app.game import Game, accuse, host_command, skip, submit_answer
from app.render import build_view, templates
from app.sanitize import text_of

T0 = 1_000_000.0
SECRET = ("ANSWER-SECRET", "ACCEPT-SECRET", "COMMENT-SECRET")
FORM_HIDDEN_RE = re.compile(
    r'<form id="answer-form"[^>]*\bhidden'
)  # форма есть у всех, скрыта не-капитанам


class Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self):
        return self.now


def write_event(events, per_author=2, authors=("u1", "u2", "u3")):
    """Мероприятие с маркерами QTEXT-x / ANSWER-SECRET-x / COMMENT-SECRET-x для поиска утечек."""
    import json

    folder = events / "ev"
    (folder / "assets").mkdir(parents=True)
    questions = []
    for n, (a, i) in enumerate(
        ((a, i) for a in authors for i in range(1, per_author + 1)), start=1
    ):
        questions.append(
            {
                "id": f"{a}-{i}",
                "author": a,
                "index": i,
                "question_html": f"<p>QTEXT-{n}</p>",
                "answer_html": f"<p>ANSWER-SECRET-{n}</p>",
                "accepted_html": f"<ul><li>ACCEPT-SECRET-{n}</li></ul>",
                "comment_html": f"<p>COMMENT-SECRET-{n}</p>",
                "time_sec": 60,
            }
        )
    (folder / "questions.json").write_text(
        json.dumps({"event": "ev", "authors": list(authors), "questions": questions}),
        encoding="utf-8",
    )


@pytest.fixture
def world(tmp_path):
    db = Database(tmp_path / "data" / "game.db")
    events = tmp_path / "events"
    write_event(events)  # u4 — игрок без вопросов, но автором не является
    db.create_event("ev", "ev", seed=1, min_round_size=2, managed=True, intake_open=False)
    for i in range(1, 5):
        db.upsert_player("ev", f"u{i}", team=1 if i % 2 else 2, is_captain=(i in (1, 2)))
    db.set_team("ev", 1, "Синие")
    db.set_team("ev", 2, "Красные")
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=events,
        public_url="http://t",
    )
    return db, events, settings


def load(world):
    g = Game.load(world[0], world[1], "ev")
    g.clock = Clock()
    return g


def render(g, settings, role, template, login=None):
    return templates.env.get_template(template).render(v=build_view(g, role, settings, login=login))


def all_html(g, settings, login_draft="u1"):
    """HTML всех экранов: ТВ, пульт, страницы игроков (капитан, игрок, поздний игрок)."""
    return {
        "tv": render(g, settings, "tv", "_app_tv.html"),
        "host": render(g, settings, "host", "_app_host.html"),
        "host_player": render(g, settings, "host", "_app_host.html", login="u1"),  # ведущий-игрок
        "captain": render(g, settings, "player", "player.html", login="u1"),
        "player": render(g, settings, "player", "player.html", login="u3"),
        "late": render(g, settings, "player", "player.html", login="u4"),
    }


def check(html, g, phase, role):
    # авторы: только в разборе на шаге 2 (и позже); id вопросов с логинами авторов не отдаём никогда
    assert not re.search(r"\bu[1-4]-[12]\b", html), (phase, role)
    if phase != "RECAP":
        assert "Шпион" not in html, (phase, role)
    else:  # показан только текущий вопрос; «Шпион» — когда для него наступил шаг 2
        last = max((i for i, q in enumerate(g.data.questions) if g.step - 2 * i >= 1), default=None)
        shown_author = (
            last is not None and g.step - 2 * last >= 2 and g.step < g.recap_steps_total()
        )
        assert ("Шпион" in html) == shown_author, (g.step, role)
    # эталоны: только в REVIEW для текущего вопроса и в RECAP для раскрытых
    if phase == "REVIEW":
        q = g.review_question()
        assert q.answer_html in html or "Эталон" in html, (phase, role)
    elif phase == "RECAP":
        revealed = [q for i, q in enumerate(g.data.questions) if g.step - 2 * i >= 1]
        shown = [] if g.step >= g.recap_steps_total() else revealed[-1:]  # сводка — без вопросов
        for q in g.data.questions:
            marker = re.sub(r"<[^>]+>", "", q.answer_html).strip()
            assert (marker in html) == (q in shown), (phase, role, q.id)
    else:
        for q in g.data.questions:
            marker = re.sub(r"<[^>]+>", "", q.answer_html).strip()
            assert marker not in html, (phase, role, q.id)
    # чужие обвинения: в MOLE только своя отметка; в RECAP — по раскрытым вопросам
    if phase == "MOLE":
        assert "→" not in html, (phase, role)


def test_no_leaks_across_phases(world):
    db, events, settings = world
    g = load(world)
    snapshots = []

    def snap(label):
        for role, html in all_html(g, settings).items():
            check(html, g, g.phase, role)
            snapshots.append((label, g.phase, role, html))

    snap("setup")
    assert "qr/join.svg" in render(g, settings, "tv", "_app_tv.html")
    host_command(db, g, "start_game", {}, T0)
    snap("ready")
    for rnd in (1, 2):
        host_command(db, g, "start_round", {}, T0)
        for i in range(1, len(g.round_questions()) + 1):
            submit_answer(db, g, "u1", f"А {rnd}-{i}", T0 + 1)
            submit_answer(db, g, "u2", f"Б {rnd}-{i}", T0 + 1)
            snap(f"q{rnd}-{i}")
            assert f"А {rnd}-{i}" not in render(g, settings, "tv", "_app_tv.html")
            assert f"А {rnd}-{i}" in render(
                g, settings, "player", "player.html", login="u1"
            )  # свой черновик
            assert f"А {rnd}-{i}" not in render(g, settings, "player", "player.html", login="u3")
            assert f"А {rnd}-{i}" not in render(g, settings, "host", "_app_host.html")
            host_command(db, g, "skip_question", {}, T0)
            snap("wait")
            host_command(db, g, "next", {}, T0)
        snap("mole")
        first = g.round_questions()[0].num
        accuse(db, g, "u1", first, "u3")
        skip(db, g, "u2")
        accuse(db, g, "u3", g.round_questions()[1].num, "u1")
        snap("mole-after")
        captain = render(g, settings, "player", "player.html", login="u1")
        assert "Принято" in captain and "Жетон раунда: 0/1" in captain and "→" not in captain
        host = render(g, settings, "host", "_app_host.html")
        assert "Готово 3/4" in host and "→" not in host
        host_command(db, g, "to_review", {}, T0)
        for i in range(len(g.round_questions())):
            snap(f"review-{i}")
            tv = render(g, settings, "tv", "_app_tv.html")
            assert f"А {rnd}-{i + 1}" in tv and f"Б {rnd}-{i + 1}" in tv
            host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
            host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
            host_command(db, g, "review_next", {}, T0)
        snap("scores")
        host_command(db, g, "next_round", {}, T0)
    assert g.phase == "RECAP"
    snap("recap-0")
    for step in range(1, g.recap_steps_total() + 1):
        host_command(db, g, "recap_next", {}, T0)
        snap(f"recap-{step}")
        tv = render(g, settings, "tv", "_app_tv.html")
        last = max((i for i, q in enumerate(g.data.questions) if step - 2 * i >= 1), default=None)
        assert ("Шпион" in tv) == (
            last is not None and step - 2 * last >= 2 and step < g.recap_steps_total()
        ), step
    tv = render(g, settings, "tv", "_app_tv.html")
    assert "Сводка обвинений" in tv
    host_command(db, g, "recap_next", {}, T0)
    assert g.phase == "TOTALS"
    snap("totals")
    tv = render(g, settings, "tv", "_app_tv.html")
    assert "Победитель" in tv and "Шпион" not in tv
    # сумма очков по шагам разбора == итоговой таблице
    recap = build_view(g, "player", settings, login="u1")  # после TOTALS разбора в слепке нет
    assert "recap" not in recap
    g.phase, g.step = "RECAP", g.recap_steps_total()
    view = build_view(g, "tv", settings)
    g.phase = "TOTALS"
    totals = build_view(g, "tv", settings)["totals"]
    g.phase = "RECAP"
    per: dict[str, int] = {}
    for it in view["recap"]["entries"]:
        per[it["author"]["login"]] = per.get(it["author"]["login"], 0) + it["author_points"]
        for a in it["accusations"]:
            per[a["accuser"]] = per.get(a["accuser"], 0) + a["accuser_points"]
            per[a["suspect"]] = per.get(a["suspect"], 0) + a["author_points"]
    for row in totals["rows"]:
        assert per.get(row["login"], 0) == row["personal"] + row["accusation"], row
    assert any(
        r["accuser_points"] == 3 for it in view["recap"]["entries"] for r in it["accusations"]
    ) or all(not r["correct"] for it in view["recap"]["entries"] for r in it["accusations"])
    g.phase = "TOTALS"
    # QR ведущего скрыт после старта первого раунда — на всех экранах
    for role, html in all_html(g, settings).items():
        assert "qr/host.svg" not in html, role


def test_mole_form(world):
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    form = render(g, settings, "player", "player.html", login="u1")
    assert (
        "Жетон раунда: 1/1" in form
        and "Обвинить" in form
        and "Пропустить, никого не обвиняю" in form
    )
    suspects = form.split("Кто автор?")[1].split("</select>")[0]
    assert "u3" in suspects
    assert "u2" not in suspects  # только своя команда


def test_import_warnings_do_not_leak_text(world):
    db, events, settings = world
    g = load(world)
    html = render(g, settings, "host", "_app_host.html")
    assert "Предупреждения" not in html


def test_answer_form_present_for_every_player_but_hidden(world):
    """Форма ответа есть в DOM у всех игроков (скрыта у не-капитанов): капитана назначают позже."""
    db, events, settings = world
    g = load(world)
    html = render(g, settings, "player", "player.html", login="u3")  # не капитан, фаза SETUP
    assert 'id="answer-form"' in html and 'data-captain="0"' in html
    assert FORM_HIDDEN_RE.search(html), "форма должна быть скрыта"
    captain = render(g, settings, "player", "player.html", login="u1")
    assert 'data-captain="1"' in captain and 'data-question=""' in captain
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    submit_answer(db, g, "u1", "черновик 1", T0 + 1)
    captain = render(g, settings, "player", "player.html", login="u1")
    assert 'data-question="1"' in captain and "черновик 1" in captain  # черновик и для data-draft
    assert 'data-draft="черновик 1"' in captain


def test_host_review_warns_about_incomplete_marks(world):
    """Неполные отметки: предупреждение, подсказка «нет ответа», подтверждение на «Дальше»."""
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    submit_answer(db, g, "u1", "ответ синих", T0 + 1)  # команда 1 ответила, команда 2 — нет
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    host_command(db, g, "to_review", {}, T0)
    assert g.phase == "REVIEW"
    html = render(g, settings, "host", "_app_host.html")
    assert "не засчитываются, пока не отмечены обе команды" in html
    assert 'hx-confirm="Не отмечены обе команды' in html  # «Дальше» требует подтверждения
    assert "нет ответа" in html and "Неверно" in html  # команда без ответа — подсказка
    host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
    html = render(g, settings, "host", "_app_host.html")
    assert "не засчитываются" in html  # всё ещё одна отметка
    host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
    html = render(g, settings, "host", "_app_host.html")
    assert "не засчитываются" not in html and 'hx-confirm="Не отмечены' not in html


def test_join_qr_url_changes_with_public_url(world):
    """QR игроков кэшируется 300 с: адрес должен меняться вместе с PUBLIC_URL, иначе после
    перезапуска с другим адресом ТВ показывает старый QR."""
    db, events, settings = world
    g = load(world)
    first = build_view(g, "tv", settings)["qr_join_src"]
    other = replace(settings, public_url="http://192.168.1.7:8000")
    second = build_view(g, "tv", other)["qr_join_src"]
    assert first.startswith("/e/ev/qr/join.svg?s=") and first != second
    assert build_view(g, "tv", settings)["qr_join_src"] == first  # стабильный для того же адреса


def _to_recap(db, g):
    host_command(db, g, "start_game", {}, T0)
    for rnd in (1, 2):
        if rnd == 2:
            host_command(db, g, "next_round", {}, T0)  # SCORES -> READY
            host_command(db, g, "start_round", {}, T0)
        else:
            host_command(db, g, "start_round", {}, T0)
        submit_answer(db, g, "u1", f"ответ {rnd}", T0 + 1)
        for _ in g.round_questions():
            host_command(db, g, "skip_question", {}, T0)
            host_command(db, g, "next", {}, T0)
        accuse(db, g, "u1", g.round_questions()[0].num, "u3")
        skip(db, g, "u2")
        host_command(db, g, "to_review", {}, T0)
        for _ in g.round_questions():
            host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
            host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
            host_command(db, g, "review_next", {}, T0)
    host_command(db, g, "next_round", {}, T0)  # SCORES -> RECAP
    assert g.phase == "RECAP"


def test_recap_shows_one_question_per_screen_and_summary_as_own_step(world):
    """Разбор: один вопрос — один экран; сводка обвинений — отдельный последний шаг."""
    db, events, settings = world
    g = load(world)
    _to_recap(db, g)
    total = g.recap_steps_total()
    assert total == 2 * len(g.data.questions) + 1
    q1, q2 = g.data.questions[0], g.data.questions[1]

    def html(role, tpl, login=None):
        return render(g, settings, role, tpl, login=login)

    for role, tpl, login in (("tv", "_app_tv.html", None), ("player", "player.html", "u1")):
        g.step = 0
        page = html(role, tpl, login)
        assert (
            "А сейчас — разбор!" in page
            and page.count('<article class="recap-grid recap-item">') == 0
        )
        g.step = 2  # вопрос 1, уровень 2
        page = html(role, tpl, login)
        assert page.count('<article class="recap-grid recap-item">') == 1 and "Шпион" in page
        assert q1.answer_html in page and q2.answer_html not in page
        assert "Сводка обвинений" not in page
        g.step = 3  # вопрос 2, уровень 1
        page = html(role, tpl, login)
        assert page.count('<article class="recap-grid recap-item">') == 1 and "Шпион" not in page
        assert q2.answer_html in page and q1.answer_html not in page
        g.step = total - 1  # последний вопрос — всё ещё без сводки
        page = html(role, tpl, login)
        assert (
            page.count('<article class="recap-grid recap-item">') == 1
            and "Сводка обвинений" not in page
        )
        g.step = total  # сводка — отдельный экран
        page = html(role, tpl, login)
        assert page.count('<article class="recap-grid recap-item">') == 0 and "Эталон" not in page
        assert "Сводка обвинений" in page and "<th>Игрок</th><th>Верные</th>" in page
        assert "<td>u1</td>" in page and page.count("<tr><td>u") == 4  # по строке на игрока
    g.step = 0


def test_question_hidden_during_answer_entry_and_wait(world):
    """Текст и картинка вопроса — только во время обсуждения; при записи ответов их нет."""
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    q = g.current_question()
    assert q is not None

    def visible(role, tpl, login=None):
        page = render(g, settings, role, tpl, login=login)
        stage = page.split('<section class="stage question"', 1)[1].split("</section>", 1)[0]
        return text_of(q.question_html) in stage, 'class="qimg"' in stage

    assert visible("tv", "_app_tv.html") == (True, False)  # Q_DISCUSS
    assert visible("player", "player.html", login="u1") == (True, False)
    g.tick(T0 + q.time_sec)  # Q_ANSWER
    assert g.phase == "Q_ANSWER"
    assert visible("tv", "_app_tv.html") == (False, False)
    assert visible("player", "player.html", login="u3") == (False, False)
    assert "Запись ответа" in render(g, settings, "tv", "_app_tv.html")
    assert visible("host", "_app_host.html") == (False, False)  # ведущий, как игроки, не видит
    host = render(g, settings, "host", "_app_host.html")
    assert "Капитаны записывают ответ на листок" in host
    g.tick(T0 + q.time_sec + 10 + 2)  # + запас автоотправки
    assert g.phase == "Q_WAIT"
    assert visible("tv", "_app_tv.html") == (False, False)
    assert visible("player", "player.html", login="u1") == (False, False)
    host = render(g, settings, "host", "_app_host.html")
    assert text_of(q.question_html) not in host and "Ответы приняты" in host
    assert "Ответы приняты" in render(g, settings, "tv", "_app_tv.html")


def test_tv_totals_are_transposed_players_as_columns(world):
    """На ТВ итоги — игроки столбцами (при росте числа игроков таблица не уходит за экран); у пульта
    и на телефоне — по строке на игрока."""
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for rnd in (1, 2):
        if rnd == 2:
            host_command(db, g, "next_round", {}, T0)
            host_command(db, g, "start_round", {}, T0)
        for _ in g.round_questions():
            host_command(db, g, "skip_question", {}, T0)
            host_command(db, g, "next", {}, T0)
        host_command(db, g, "to_review", {}, T0)
        for _ in g.round_questions():
            host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
            host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
            host_command(db, g, "review_next", {}, T0)
    host_command(db, g, "next_round", {}, T0)  # SCORES -> RECAP
    while g.phase != "TOTALS":
        host_command(db, g, "recap_next", {}, T0)
    tv = render(g, settings, "tv", "_app_tv.html")
    head = tv.split("<tr><th>Игрок</th>", 1)[1].split("</tr>", 1)[0]
    logins = re.findall(r'<th>(\w+)<span class="sub">', head)
    assert logins == ["u1", "u2", "u3", "u4"]
    assert (
        'style="--cols:5"' in tv and tv.count("<tr><th>") == 4
    )  # Командные/Личные/Обвинения/Сумма
    assert "Победитель" in tv
    for role, tpl, login in (("host", "_app_host.html", None), ("player", "player.html", "u1")):
        html = render(g, settings, role, tpl, login=login)
        assert "<th>Игрок</th><th>Команда</th>" in html and "--cols" not in html


def test_host_warns_about_authors_without_team(world):
    db, events, settings = world
    g = load(world)
    g.player("u1").team = None
    html = render(g, settings, "host", "_app_host.html")
    assert "Авторы без команды" in html and "<b>u1</b>" in html
    g.player("u1").team = 1
    html = render(g, settings, "host", "_app_host.html")
    assert "Авторы без команды" not in html or "<b>u1</b>" not in html


def test_recap_team_results_use_marks_not_author_team(world):
    db, events, settings = world
    g = load(world)
    _to_recap(db, g)
    g.step = 2
    g.player("u1").team = None
    q = g.data.questions[0]
    g.marks[(q.id, 1)] = True
    g.marks[(q.id, 2)] = False
    html = render(g, settings, "tv", "_app_tv.html")
    assert "Синие" in html and "ответила" in html and "не ответила" in html
    assert "Команда автора" not in html and "Другая команда" not in html


def test_template_keys_do_not_shadow_dict_methods():
    """Ключ вида v.values в Jinja — это dict.values, а не данные формы; такие ключи запрещены."""
    from pathlib import Path

    bad = re.compile(r"\bv\.(values|items|keys|get|pop|update|copy|setdefault|clear)\.")
    for path in sorted((Path(__file__).parents[1] / "app" / "templates").glob("*.html")):
        assert not bad.search(path.read_text(encoding="utf-8")), path.name


def test_default_teams_are_created_on_load_and_commands_work(world):
    """Команды 1 и 2 есть всегда: распределение и отметки работают до сохранения названий."""
    db, events, settings = world
    db.conn.execute("DELETE FROM teams WHERE event_id='ev'")
    db.conn.commit()
    g = load(world)
    assert g.teams == {1: "Команда 1", 2: "Команда 2"}
    assert db.list_teams("ev") == {1: "Команда 1", 2: "Команда 2"}
    host_command(db, g, "assign_team", {"login": "u4", "team": 1}, T0)
    assert g.player("u4").team == 1
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    host_command(db, g, "to_review", {}, T0)
    host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)  # не «нет такой команды»
    assert g.marks[(g.review_question().id, 2)] is False


def test_lobby_marks_captains_for_tv_and_players(world):
    db, events, settings = world
    g = load(world)
    tv = render(g, settings, "tv", "_app_tv.html")
    assert "u1 · капитан" in tv and "u2 · капитан" in tv
    assert tv.count('<span class="star">★</span>') == 4
    assert tv.count("капитан") == 4  # по команде и в строке «Вошли»
    player = render(g, settings, "player", "player.html", login="u3")
    assert "u1 · капитан" in player and "u3 · капитан" not in player
    host = render(g, settings, "host", "_app_host.html")
    assert "Сделать капитаном" in host and "Капитан ✓" in host


def _to_mole(db, g):
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    assert g.phase == "MOLE"


def test_mole_suspects_without_teammate_authors_show_hint(world):
    """Подозреваемые — только товарищи-авторы; если их нет — подсказка и «Обвинить» выключена."""
    db, events, settings = world
    g = load(world)
    _to_mole(db, g)
    g.player("u2").team = None  # u4 остался в команде 2 без авторов (u4 сам вопросов не писал)
    page = render(g, settings, "player", "player.html", login="u4")
    assert "нет авторов вопросов, кроме вас" in page
    assert "Обвинить" in page and "Пропустить, никого не обвиняю" in page
    assert re.search(r'<select name="suspect"[^>]*disabled', page)
    assert re.search(r'<button type="submit" class="primary" disabled>Обвинить</button>', page)
    assert re.search(r'<select name="suspect"[^>]*>\s*</select>', page)
    # у автора в той же команде, что и другой автор, — список из товарищей
    page = render(g, settings, "player", "player.html", login="u1")
    suspects = page.split('name="suspect"')[1].split("</select>")[0]
    assert re.findall(r'<option value="(\w+)"', suspects) == ["u3"]


def test_mole_question_options_are_compact_with_full_title(world):
    from app.render import MOLE_OPTION_TITLE, cut_title

    db, events, settings = world
    g = load(world)
    _to_mole(db, g)
    page = render(g, settings, "player", "player.html", login="u1")
    options = re.findall(r'<option value="\d+" title="([^"]+)">([^<]+)</option>', page)
    assert options
    for full, label in options:
        assert label.startswith("№") and " · " in label
        body = label.split(" · ", 1)[1]
        assert len(body) <= MOLE_OPTION_TITLE + 1
        assert full.startswith(body.rstrip("…"))
    assert cut_title("abc", 30) == "abc" and cut_title("x" * 31, 30) == "x" * 30 + "…"


def _play_round(db, g):
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    host_command(db, g, "to_review", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
        host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
        host_command(db, g, "review_next", {}, T0)
    assert g.phase == "SCORES"


def test_login_team_pairs_use_sub_class(world):
    """Пара «логин / команда» — блок .sub (th и td), результаты команд — колонка с отступом."""
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    _play_round(db, g)
    host_command(db, g, "next_round", {}, T0)
    assert g.phase == "READY"
    _play_round(db, g)
    host_command(db, g, "next_round", {}, T0)
    assert g.phase == "RECAP"
    while g.step < 2:
        host_command(db, g, "recap_next", {}, T0)
    tv = render(g, settings, "tv", "_app_tv.html")
    assert '<td>u1<span class="sub">' in tv and "<small>" not in tv
    player = render(g, settings, "player", "player.html", login="u3")
    assert '<div class="team-result yes"><b>Синие</b><span>ответила</span></div>' in player
    while g.phase != "TOTALS":
        host_command(db, g, "recap_next", {}, T0)
    tv = render(g, settings, "tv", "_app_tv.html")
    assert '<th>u1<span class="sub">Синие</span></th>' in tv


def test_recap_intro_screen_at_step_zero(world):
    """RECAP шаг 0: «А сейчас — разбор!» с числом вопросов — на ТВ и у игроков."""
    db, events, settings = world
    g = load(world)
    host_command(db, g, "start_game", {}, T0)
    _play_round(db, g)
    host_command(db, g, "next_round", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    host_command(db, g, "to_review", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
        host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
        host_command(db, g, "review_next", {}, T0)
    host_command(db, g, "next_round", {}, T0)
    assert g.phase == "RECAP" and g.step == 0
    for role, tpl, login in (
        ("tv", "_app_tv.html", None),
        ("player", "player.html", "u1"),
        ("host", "_app_host.html", None),
    ):
        html = render(g, settings, role, tpl, login=login)
        assert "А сейчас — разбор!" in html and f"Вопросов: {len(g.data.questions)}" in html, role
        assert "recap-item" not in html
    host_command(db, g, "recap_next", {}, T0)
    html = render(g, settings, "tv", "_app_tv.html")
    assert "А сейчас — разбор!" not in html and "recap-item" in html


def test_recap_markup_classes_match_fallback():
    """Классы разбора в приложении (_stage.html) и в резервном комплекте (views_tv.js) совпадают."""
    import re
    from pathlib import Path

    root = Path(__file__).parents[1] / "app"
    stage = (root / "templates" / "_stage.html").read_text(encoding="utf-8")
    tv_js = (root / "fallback_tpl" / "views_tv.js").read_text(encoding="utf-8")
    stage_recap = stage.split("{% elif v.phase == 'RECAP' %}", 1)[1].split(
        "{% elif v.phase == 'TOTALS'", 1
    )[0]
    js_recap = tv_js.split("case 'RECAP': {", 1)[1].split("case 'TOTALS': {", 1)[0]
    vocabulary = {
        "recap", "recap-intro", "recap-intro-sub", "recap-intro-count", "huge", "recap-title",
        "recap-head", "recap-grid", "recap-item", "recap-question", "recap-side", "qtext",
        "answer-box", "answer", "comment", "result-teams", "team-result", "yes", "no", "none",
        "reveal", "accusations", "ok", "bad", "plus", "minus", "points-wrap", "scores", "points",
        "sub", "summary", "muted", "qnum",
    }  # fmt: skip
    for token in vocabulary:
        assert (
            re.search(rf"class=\"[^\"]*\b{token}\b", stage_recap) or f"'{token}'" in stage_recap
        ), f"в приложении нет класса {token}"
        assert re.search(rf"class=\"[^\"]*\b{token}\b", js_recap) or f"'{token}'" in js_recap, (
            f"в fallback нет класса {token}"
        )
    # знаки очков окрашены по знаку в обоих рендерах
    assert "обвинителю <span class=" in stage_recap and "обвинителю <span class=" in js_recap
    assert 'class="yes"' in stage_recap and 'class="yes"' in js_recap


def test_host_lobby_disables_captain_for_effective_host(world):
    """Кнопка капитана для ведущего отключена; без капитана — предупреждение в лобби."""
    db, events, settings = world
    g = load(world)
    g.admin_login = "u1"  # админ по умолчанию — ведущий
    g.player("u1").is_captain = False

    def captain_form(html, login):
        m = re.search(
            r'cmd/set_captain"[^>]*><input type="hidden" name="login" value="'
            + login
            + r'".*?</form>',
            html,
            re.S,
        )
        assert m, login
        return m.group(0)

    html = render(g, settings, "host", "_app_host.html")
    row = captain_form(html, "u1")
    assert "disabled" in row and "Ведущий не может быть капитаном" in row
    assert "У команды 1 нет капитана" in html and "У команды 2 нет капитана" not in html
    g.event["host_login"] = "u3"
    g.player("u3").is_captain = True
    html = render(g, settings, "host", "_app_host.html")
    row = captain_form(html, "u3")
    assert "Капитан ✓" in row and "disabled" not in row  # снять капитанство с себя можно
    assert "disabled" not in captain_form(html, "u1")  # u1 больше не ведущий
