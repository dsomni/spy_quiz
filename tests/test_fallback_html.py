"""Резервный HTML в настоящем браузере (дополнение к ТЗ v3, раздел 7).

Паритет очков JS/Python, отсутствие авторов в publicView до RECAP, офлайн-прогон, таймеры на
page.clock, синхронизация двух окон, полная игра по моку без ошибок консоли.
"""

import json
import random
import re
from types import SimpleNamespace

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен (uv sync --dev)")

from app import scoring  # noqa: E402
from app.db import Database  # noqa: E402
from app.fallback_html import Roster, build  # noqa: E402
from app.loader import Question  # noqa: E402
from app.service import EventData, build_rounds, create_mock_event, event_data, rules_text  # noqa: E402  # noqa: E402

AUTHOR_LOGIN = re.compile(r"(?<![A-Za-z0-9_])u[1-4](?![A-Za-z0-9_])")
ID_RE = re.compile(r"(?<![A-Za-z0-9_])u\d+-\d+(?![A-Za-z0-9_])")
DISTINCT_ROSTER = [
    {"login": "p1", "team": 1, "is_captain": True},
    {"login": "p2", "team": 2, "is_captain": True},
    {"login": "p3", "team": 1, "is_captain": False},
    {"login": "p4", "team": 2, "is_captain": False},
]
ALL_PHASES = {
    "TITLE",
    "RULES",
    "TEAMS",
    "ROUND",
    "Q_DISCUSS",
    "Q_ANSWER",
    "MOLE",
    "REVIEW",
    "SCORES",
    "SLIPS",
    "RECAP",
    "TOTALS",
}


@pytest.fixture(scope="module")
def mock(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kit")
    db = Database(tmp / "g.db")
    settings = SimpleNamespace(events_dir=tmp / "events", data_dir=tmp / "data")
    ev = create_mock_event(settings, db)
    data = event_data(tmp / "events", ev)
    return ev, data, rules_text(tmp / "events", "mock"), tmp, db


@pytest.fixture(scope="module")
def kit(mock):
    ev, data, rules, tmp, db = mock
    roster = Roster.from_db(db, "mock", data)  # состав из БД: u1+u3 / u2+u4, капитаны u1, u2
    return build(tmp / "mock_game.html", ev, data, rules, tmp / "events", roster)


def kit_with_roster(tmp, mock, roster):
    ev, data, rules, base, _ = mock
    return build(
        tmp / "game.html", ev, data, rules, base / "events", Roster(roster, {1: "К", 2: "Б"}, [])
    )


@pytest.fixture(scope="module")
def pw():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def browser(pw):
    try:
        b = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"браузеры Playwright не установлены: {e}")
    yield b
    b.close()


def watch(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)
    return errors


def open_page(browser, path, tv=False, **ctx):
    context = browser.new_context(**ctx)
    page = context.new_page()
    errors = watch(page)
    page.goto(path.as_uri() + ("?tv" if tv else ""))
    page.wait_for_function(
        "() => !!window.SpyQuiz && !!document.querySelector('#host button, #tv .stage')"
    )
    return context, page, errors


# ---------- 1. паритет очков ----------
def random_state(rng, data):
    pool = ["u1", "u2", "u3", "u4", "p5", "p6", "p7"]
    rng.shuffle(pool)
    players = [
        {"login": login, "team": rng.choice([1, 2, None, 1, 2]), "captain": rng.random() < 0.3}
        for login in pool[: rng.randint(3, 7)]
    ]
    for t in (1, 2):
        if players and not any(p["team"] == t for p in players):
            players[rng.randrange(len(players))]["team"] = t
    marks = {}
    for q in data.questions:
        if rng.random() < 0.85:
            marks[f"q{q.num}|1"] = rng.random() < 0.6
            if rng.random() < 0.9:
                marks[f"q{q.num}|2"] = rng.random() < 0.6
    slips = {}
    for r in range(1, len(data.rounds) + 1):
        for p in players:
            if rng.random() >= 0.7:
                continue
            if rng.random() < 0.15:
                slips[f"{r}|{p['login']}"] = {"skip": True}
            else:
                q = rng.choice(data.rounds[r - 1])
                slips[f"{r}|{p['login']}"] = {"q": q.num, "suspect": rng.choice(players)["login"]}
    return {
        "v": 1,
        "phase": "TOTALS",
        "round": len(data.rounds),
        "pos": 0,
        "teams": {1: "А", 2: "Б"},
        "players": players,
        "deadline": None,
        "pausedLeft": None,
        "marks": marks,
        "slips": slips,
        "recap": {"step": 0},
        "autoStepAt": None,
        "fired": None,
        "log": [],
    }


def expected_scores(data, state):
    """compute_scores с той же фильтрацией листков, что game.accuse / Scoring.slipIsValid."""
    team_players = [p for p in state["players"] if p["team"] in (1, 2)]
    idx = {p["login"]: i for i, p in enumerate(team_players, start=1)}
    players = [scoring.Player(idx[p["login"]], p["team"]) for p in team_players]
    questions = [scoring.Question(q.id, idx.get(q.author), q.round) for q in data.questions]
    marks = {}
    for key, value in state["marks"].items():
        qnum, team = int(key[1:].split("|")[0]), int(key.split("|")[1])
        marks[(data.by_num(qnum).id, team)] = value
    by_login = {p["login"]: p for p in state["players"]}
    accusations = []
    for key, slip in state["slips"].items():
        r, login = int(key.split("|")[0]), key.split("|")[1]
        if slip.get("skip") or not slip.get("suspect"):
            continue
        accuser, suspect = by_login.get(login), by_login.get(slip["suspect"])
        if (
            not accuser
            or not suspect
            or accuser["team"] not in (1, 2)
            or suspect["team"] not in (1, 2)
        ):
            continue
        if login == slip["suspect"] or accuser["team"] != suspect["team"]:
            continue
        if suspect["login"] not in data.authors:
            continue
        q = data.by_num(slip["q"])
        if q is None or q.round != r:
            continue
        accusations.append(scoring.Accusation(r, q.id, idx[login], idx[slip["suspect"]]))
    return scoring.compute_scores(players, questions, marks, accusations, [1, 2]), idx


def assert_parity(data, state, got):
    want, idx = expected_scores(data, state)
    assert {int(k): v for k, v in got["teamTotal"].items()} == want.team_total
    for login, i in idx.items():
        assert got["personal"][login] == want.personal[i], login
        assert got["accusation"][login] == want.accusation[i], login
        assert got["total"][login] == want.total[i], login
    best = max((want.total[i] for i in idx.values()), default=None)
    assert sorted(got["winners"]) == sorted(k for k, i in idx.items() if want.total[i] == best)
    by_round = {
        int(r): {int(t): int(v) for t, v in pts.items()} for r, pts in got["teamByRound"].items()
    }
    assert by_round == want.team_by_round


def test_score_parity_random_scenarios(browser, kit, mock):
    _, data, _, _, _ = mock
    rng = random.Random(2027)
    scenarios = [random_state(rng, data) for _ in range(60)]
    # фиксированный сценарий по моку: всё верно, u1 обвинил u3 по вопросу u3 (+3 / −2)
    fixed = random_state(random.Random(1), data)
    fixed["players"] = [
        {"login": f"u{i}", "team": 1 if i % 2 else 2, "captain": i in (1, 2)} for i in range(1, 5)
    ]
    fixed["marks"] = {f"q{q.num}|{t}": True for q in data.questions for t in (1, 2)}
    author_q = next(q for q in data.questions if q.author == "u3")
    fixed["slips"] = {f"{author_q.round}|u1": {"q": author_q.num, "suspect": "u3"}}
    scenarios.append(fixed)
    _, page, errors = open_page(browser, kit)
    try:
        results = page.evaluate(
            "(states) => states.map((s) => Scoring.compute(SpyQuiz.PUB, SpyQuiz.SEC, s))", scenarios
        )
        points = page.evaluate(
            "(states) => states.map((s) => SpyQuiz.PUB.rounds.flat().map((q) =>"
            " Scoring.questionPoints(SpyQuiz.PUB, SpyQuiz.SEC, s, q)))",
            scenarios,
        )
    finally:
        page.context.close()
    assert not errors, errors
    assert len(results) == len(scenarios)
    for got, per_question in zip(results, points, strict=True):
        sums = {}
        for by_login in per_question:
            for login, value in by_login.items():
                sums[login] = sums.get(login, 0) + value
        assert sums == got["total"]
    for state, got in zip(scenarios, results, strict=True):
        assert_parity(data, state, got)
    got = results[-1]
    assert got["accusation"]["u1"] == 3 and got["accusation"]["u3"] == -2
    assert got["personal"]["u3"] == -1 * sum(1 for q in data.questions if q.author == "u3")
    assert {int(k): v for k, v in got["teamTotal"].items()} == {1: 8, 2: 8}  # 8 вопросов, все верно


def test_score_parity_uneven_rounds(browser, tmp_path_factory):
    """Паритет JS/Python на раундах разного размера (5,5,5,3 → 4,4,4,6)."""
    from dataclasses import replace

    counts = {"alice": 5, "bob": 5, "carol": 5, "dave": 3}
    questions = [
        Question(
            id=f"{author}-{i}",
            author=author,
            index=i,
            question_html="<p>вопрос</p>",
            answer_html="<p>ответ</p>",
        )
        for author, n in counts.items()
        for i in range(1, n + 1)
    ]
    rounds = build_rounds([replace(q) for q in questions], seed=5, min_round_size=4)
    assert [len(r) for r in rounds] == [4, 4, 4, 6]
    data = EventData(list(counts), [q for rnd in rounds for q in rnd], rounds, [])
    roster = Roster(
        [
            {"login": "p1", "team": 1, "is_captain": True},
            {"login": "p2", "team": 2, "is_captain": True},
            {"login": "p3", "team": 1, "is_captain": False},
            {"login": "p4", "team": 2, "is_captain": False},
        ],
        {1: "Команда 1", 2: "Команда 2"},
        list(counts),
    )
    path = build(
        tmp_path_factory.mktemp("uneven") / "game.html",
        {"id": "uneven", "name": "Неравные раунды"},
        data,
        "# Правила\n\nТекст.",
        tmp_path_factory.mktemp("uneven-events"),
        roster,
    )
    _, page, errors = open_page(browser, path)
    try:
        rng = random.Random(11)
        scenarios = [random_state(rng, data) for _ in range(30)]
        results = page.evaluate(
            "(states) => states.map((s) => Scoring.compute(SpyQuiz.PUB, SpyQuiz.SEC, s))",
            scenarios,
        )
    finally:
        page.context.close()
    assert not errors, errors
    for state, got in zip(scenarios, results, strict=True):
        assert_parity(data, state, got)


# ---------- 2. утечки ----------
def test_public_view_has_no_authors_before_recap(browser, tmp_path_factory, mock):
    _, data, _, _, _ = mock
    path = kit_with_roster(tmp_path_factory.mktemp("leak"), mock, DISTINCT_ROSTER)
    host_ctx, host, errors = open_page(browser, path)
    tv_ctx, tv, tv_errors = open_page(
        browser, path, tv=True, viewport={"width": 1920, "height": 1080}
    )
    authors_of = {f"q{q.num}": q.author for q in data.questions}
    seen = set()

    def check(label, allow):
        blob = json.dumps(host.evaluate("() => SpyQuiz.view"), ensure_ascii=False)
        assert not ID_RE.search(blob), label
        found = {m.group(0) for m in AUTHOR_LOGIN.finditer(blob)}
        assert found <= allow, (label, found, allow)
        tv_text = tv.inner_text("#tv")
        assert {m.group(0) for m in AUTHOR_LOGIN.finditer(tv_text)} <= allow, label
        phase = host.evaluate("() => SpyQuiz.state.phase")
        seen.add(phase)
        if phase in ("Q_DISCUSS", "REVIEW", "SCORES", "RECAP", "TOTALS"):  # без скролла на ТВ
            bottom = tv.evaluate(
                "() => Math.round(document.querySelector('#tv .stage')"
                ".lastElementChild.getBoundingClientRect().bottom)"
            )
            assert bottom <= 1080, (label, bottom)

    def cmd(name, arg=None):
        host.evaluate("([n, a]) => SpyQuiz.cmd(n, a)", [name, arg or {}])
        host.wait_for_timeout(100)
        tv.wait_for_timeout(100)

    try:
        check("setup", set())
        cmd("start")
        check("title", set())
        cmd("next")
        check("rules", set())
        cmd("next")
        check("teams", set())
        # в ростере нет авторов (иначе тест утечек не был бы строгим) — стартуем поверх проверки
        cmd("next", {"force": 1})
        check("round", set())
        for rnd in range(1, len(data.rounds) + 1):
            if rnd > 1:
                cmd("next")  # SCORES -> ROUND
                check("round", set())
                cmd("next")
            qs = data.rounds[rnd - 1]
            cmd("next")  # ROUND -> Q_DISCUSS (skip сам двигает к следующему вопросу)
            for i in range(len(qs)):
                check(f"discuss r{rnd} q{i}", set())
                cmd("skip")
                check(f"after skip r{rnd} q{i}", set())
            assert host.evaluate("() => SpyQuiz.state.phase") == "MOLE"
            check("mole", set())
            cmd("next")
            check("review", set())
            for _ in qs:
                cmd("mark", {"team": "1"})
                cmd("mark", {"team": "2"})
                cmd("next")
                check("review", set())
            assert host.evaluate("() => SpyQuiz.state.phase") == "SCORES"
            check("scores", set())
        cmd("next")
        check("slips", set())
        slips = {}
        for r in range(1, len(data.rounds) + 1):
            for p in DISTINCT_ROSTER:
                slips[f"{r}|{p['login']}"] = {"q": data.rounds[r - 1][0].num, "suspect": "u1"}
        host.evaluate("(s) => { Object.assign(SpyQuiz.state.slips, s); }", slips)
        cmd("next")
        check("recap0", set())
        total = 2 * len(data.questions) + 1  # последний шаг — сводка
        for step in range(1, total + 1):
            cmd("next")
            allowed = {
                authors_of[f"q{q.num}"] for i, q in enumerate(data.questions) if step - 2 * i >= 2
            }
            check(f"recap{step}", allowed)
        cmd("next")
        check("totals", set())
        assert seen >= ALL_PHASES - {"Q_ANSWER"}, seen  # Q_ANSWER проверяется тестом таймеров
        assert not errors and not tv_errors, (errors, tv_errors)
    finally:
        host_ctx.close()
        tv_ctx.close()


# ---------- 3. офлайн ----------
def test_offline_full_game_by_buttons(browser, kit):
    context = browser.new_context(viewport={"width": 1366, "height": 900}, offline=True)
    page = context.new_page()
    errors = watch(page)
    blocked = []
    context.route(
        re.compile(r"^https?://"), lambda route: (blocked.append(route.request.url), route.abort())
    )
    page.goto(kit.as_uri())
    page.wait_for_function("() => !!window.SpyQuiz")
    click = lambda name, nth=0: page.get_by_role("button", name=name).nth(nth).click()  # noqa: E731
    try:
        click("Начать показ")
        click("Дальше: правила")
        click("Дальше: команды")
        assert page.get_by_text("Проверки: ОК").count() == 1
        click("Начать игру")
        click("Начать раунд")
        assert page.inner_text(".mini [data-timer-num]").isdigit()
        click("Пауза")
        assert page.inner_text(".mini [data-timer-note]") == "Пауза"
        click("Продолжить")
        q_before = page.inner_text(".mini .qnum")
        click("Пропустить вопрос")  # Q_DISCUSS -> следующий вопрос (таймер заново)
        assert page.inner_text(".mini .qnum") != q_before
        assert page.inner_text(".mini [data-timer-num]").isdigit()
        for _ in range(3):
            click("Пропустить вопрос")
        click("К проверке")
        click("Верно")
        click("Неверно", nth=1)
        for _ in range(4):
            click("Дальше")
        assert "Счёт" in page.inner_text(".mini")
        click("Следующий раунд")
        click("Начать раунд")
        for _ in range(4):
            click("Пропустить вопрос")
        click("К проверке")
        for _ in range(4):
            click("Дальше")
        click("К листкам")
        page.locator(".slip-round").nth(0).locator("summary").click()  # раунд 1 свёрнут
        page.get_by_label("Пропуск u1, раунд 1").check()
        click("К разбору")
        for _ in range(18):  # 2 шага на вопрос + сводка + переход к итогам
            click("Дальше")
        assert page.evaluate("() => SpyQuiz.state.phase") == "TOTALS"
        assert "Победитель" in page.inner_text(".mini").title()  # h2 на пульте — uppercase
        assert not errors, errors
        assert blocked == [], blocked
    finally:
        context.close()


# ---------- 4. таймеры ----------
def test_timers_with_fake_clock(browser, kit):
    context = browser.new_context()
    page = context.new_page()
    errors = watch(page)
    page.clock.install()
    page.goto(kit.as_uri())
    page.wait_for_function("() => !!window.SpyQuiz")
    cmd = lambda name: page.evaluate("(n) => SpyQuiz.cmd(n)", name)  # noqa: E731
    num = lambda: page.inner_text("[data-timer-num]")  # noqa: E731
    phase = lambda: page.evaluate("() => SpyQuiz.state.phase")  # noqa: E731
    try:
        for c in ("start", "next", "next", "next", "next"):
            cmd(c)
        assert phase() == "Q_DISCUSS" and num() == "60"  # цифра сразу, без «--»
        page.clock.fast_forward(1000)
        assert num() == "59"
        cmd("pause")
        assert page.inner_text("[data-timer-note]") == "Пауза"
        page.clock.fast_forward(5000)
        assert num() == "59"  # на паузе не тикает
        cmd("pause")  # продолжить
        assert page.inner_text("[data-timer-note]") == ""
        cmd("plus30")
        assert num() == "89"
        cmd("minus30")
        assert num() == "59"
        page.clock.fast_forward(59_000)
        assert phase() == "Q_ANSWER" and num() == "10"
        page.clock.fast_forward(10_000)
        assert phase() == "Q_DISCUSS" and page.evaluate("() => SpyQuiz.state.pos") == 1
        t2 = page.evaluate("() => SpyQuiz.PUB.rounds[0][1].time_sec")
        assert num() == str(t2)
        # перезагрузка посреди таймера: дедлайн в localStorage, фаза и остаток сохраняются
        page.clock.fast_forward(7_000)
        left = num()
        page.reload()
        page.wait_for_function("() => !!window.SpyQuiz")
        assert phase() == "Q_DISCUSS" and num() == left
        # пока окно было закрыто, дедлайн прошёл — фаза переключается сразу
        page.clock.fast_forward(t2 * 1000)
        page.reload()
        page.wait_for_function("() => !!window.SpyQuiz")
        page.wait_for_timeout(50)
        assert phase() == "Q_ANSWER"
        assert not errors, errors
    finally:
        context.close()


# ---------- 5. синхронизация ----------
def test_two_windows_sync(browser, kit):
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    host, tv = context.new_page(), context.new_page()
    errors = watch(host) + watch(tv)
    host.goto(kit.as_uri())
    tv.goto(kit.as_uri() + "?tv")
    host.wait_for_function("() => !!window.SpyQuiz")
    tv.wait_for_function("() => !!window.SpyQuiz")
    try:
        assert "ожидаем начала" in tv.inner_text("#tv")
        host.evaluate("() => SpyQuiz.cmd('start')")
        tv.wait_for_function("() => document.body.classList.contains('phase-title')", timeout=300)
        host.evaluate("() => SpyQuiz.cmd('next')")
        tv.wait_for_function("() => document.body.classList.contains('phase-rules')", timeout=300)
        assert "Правила" in tv.inner_text("#tv")
        tv.reload()
        tv.wait_for_function("() => document.body.classList.contains('phase-rules')")
        assert "Правила" in tv.inner_text("#tv")
        host.evaluate("() => SpyQuiz.cmd('next')")
        host.evaluate("() => SpyQuiz.cmd('teamName', {idx: 1, name: 'Синие'})")
        tv.wait_for_function(
            "() => document.getElementById('tv').textContent.includes('Синие')", timeout=300
        )
        assert not errors, errors
    finally:
        context.close()


# ---------- 6. мок целиком ----------
@pytest.mark.parametrize("browser_name", ["chromium", "firefox"])
def test_mock_full_game_no_console_errors(browser_name, kit, pw):
    try:
        b = getattr(pw, browser_name).launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"{browser_name} не установлен: {e}")
    try:
        context = b.new_context(viewport={"width": 1920, "height": 1080})
        host, tv = context.new_page(), context.new_page()
        errors = watch(host) + watch(tv)
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        host.wait_for_function("() => !!window.SpyQuiz")
        tv.wait_for_function("() => !!window.SpyQuiz")

        def cmd(name, arg=None):
            host.evaluate("([n, a]) => SpyQuiz.cmd(n, a)", [name, arg or {}])

        for c in ("start", "next", "next", "next", "next"):
            cmd(c)
        host.wait_for_timeout(300)
        assert tv.inner_text("[data-timer-num]").isdigit()
        for rnd in (1, 2):
            if rnd == 2:
                cmd("next")  # SCORES -> ROUND
                cmd("next")
            for _ in range(4):
                cmd("skip")
            cmd("next")  # MOLE -> REVIEW
            for _ in range(4):
                cmd("mark", {"team": "1"})
                cmd("mark", {"team": "2"})
                cmd("next")
        cmd("next")  # SLIPS
        host.evaluate(
            "() => { const s = SpyQuiz.state; s.slips['1|u1'] = {q: 1, suspect: 'u3'};"
            " s.slips['2|u2'] = {q: 5, suspect: 'u4'}; }"
        )
        cmd("next")
        for _ in range(18):
            cmd("next")
        host.wait_for_timeout(300)
        assert host.evaluate("() => SpyQuiz.state.phase") == "TOTALS"
        text = tv.inner_text("#tv")
        assert "Победитель" in text and text.count("u1") >= 1
        assert not errors, errors
    finally:
        b.close()


# ---------- 7. пульт через настоящие элементы (select, checkbox, кнопки) ----------
def _to_teams(page):
    page.get_by_role("button", name="Начать показ").click()
    page.get_by_role("button", name="Дальше: правила").click()
    page.get_by_role("button", name="Дальше: команды").click()


def _play_rounds_with_marks(page, data, click):
    """Оба раунда: пропуски, проверка (команда 1 ✓, команда 2 ✗) — реальными кнопками."""
    marks = {}
    click("Начать игру")
    click("Начать раунд")
    for rnd in (1, 2):
        if rnd == 2:
            click("Следующий раунд")
            click("Начать раунд")
        for _ in range(4):
            click("Пропустить вопрос")
        click("К проверке")
        for q in data.rounds[rnd - 1]:
            click("Верно", nth=0)
            click("Неверно", nth=1)
            marks[f"q{q.num}|1"] = True
            marks[f"q{q.num}|2"] = False
            click("Дальше")
    return marks


def test_mark_buttons_set_explicit_values(browser, kit, mock):
    """«✗ Неверно» на неотмеченной команде даёт false, «✓ Верно» — true, повторное снимает."""
    _, data, _, _, _ = mock
    _, page, errors = open_page(browser, kit)
    click = lambda name, nth=0: page.get_by_role("button", name=name).nth(nth).click()  # noqa: E731
    try:
        _to_teams(page)
        click("Начать игру")
        click("Начать раунд")
        for _ in range(4):
            click("Пропустить вопрос")
        click("К проверке")
        first = data.rounds[0][0]
        key = f"q{first.num}"
        click("Неверно", nth=0)
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|1']") is False
        click("Верно", nth=0)
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|1']") is True
        click("Верно", nth=0)
        assert f"{key}|1" not in page.evaluate("() => Object.keys(SpyQuiz.state.marks)")
        click("Неверно", nth=0)
        click("Неверно", nth=0)  # повторное «✗» на активной кнопке снимает отметку
        assert f"{key}|1" not in page.evaluate("() => Object.keys(SpyQuiz.state.marks)")
        click("Неверно", nth=1)
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|2']") is False
        assert not errors, errors
    finally:
        page.context.close()


def test_host_selects_and_checkboxes_change_state(browser, kit, mock):
    """Команда через <select>, листки и «Пропуск» через элементы; итоги = compute_scores."""
    _, data, _, _, _ = mock
    _, page, errors = open_page(browser, kit, viewport={"width": 1400, "height": 1000})
    click = lambda name, nth=0: page.get_by_role("button", name=name).nth(nth).click()  # noqa: E731
    try:
        _to_teams(page)
        page.get_by_label("Команда игрока u4").select_option("1")
        page.get_by_label("Капитан u3").check()
        players = {p["login"]: p for p in page.evaluate("() => SpyQuiz.state.players")}
        assert players["u4"]["team"] == 1 and players["u3"]["captain"] is True, players
        page.get_by_label("Команда игрока u4").select_option("2")  # вернуть как было
        page.get_by_label("Капитан u1").check()  # капитан u3 снимает u1 — вернём
        marks = _play_rounds_with_marks(page, data, click)
        click("К листкам")
        page.locator(".slip-round").nth(0).locator("summary").click()  # раунд 1 свёрнут
        q1 = data.rounds[0][0].num
        page.get_by_label("Вопрос для u1, раунд 1").select_option(str(q1))
        page.get_by_label("Подозреваемый для u1, раунд 1").select_option("u3")
        page.get_by_label("Пропуск u2, раунд 1").check()
        slips = page.evaluate("() => SpyQuiz.state.slips")
        assert slips["1|u1"] == {"q": q1, "suspect": "u3"} and slips["1|u2"] == {"skip": True}, (
            slips
        )
        page.get_by_label("Пропуск u2, раунд 1").uncheck()
        assert "1|u2" not in page.evaluate("() => SpyQuiz.state.slips")
        assert page.evaluate("() => SpyQuiz.state.slips['1|u1']") == {"q": q1, "suspect": "u3"}
        click("К разбору")
        for _ in range(18):  # 2 шага на вопрос + сводка + переход к итогам
            click("Дальше")
        assert page.evaluate("() => SpyQuiz.state.phase") == "TOTALS"
        state = page.evaluate("() => SpyQuiz.state")
        assert state["marks"] == marks and state["slips"] == {"1|u1": {"q": q1, "suspect": "u3"}}
        want, idx = expected_scores(data, state)
        got = page.evaluate("() => SpyQuiz.view.totals")
        assert {r["login"]: r["total"] for r in got["rows"]} == {
            k: want.total[i] for k, i in idx.items()
        }
        best = max(want.total[j] for j in idx.values())
        assert sorted(got["winners"]) == sorted(k for k, i in idx.items() if want.total[i] == best)
        assert not errors, errors
    finally:
        page.context.close()


def test_state_key_depends_on_pub_content(browser, kit, tmp_path_factory, mock):
    """Два файла одного мероприятия с разными данными не делят состояние в localStorage."""
    other = kit_with_roster(tmp_path_factory.mktemp("key2"), mock, DISTINCT_ROSTER)
    context = browser.new_context()  # общий localStorage для file:// в Chromium
    a, b = context.new_page(), context.new_page()
    try:
        a.goto(kit.as_uri())
        b.goto(other.as_uri())
        for pg in (a, b):
            pg.wait_for_function("() => !!window.SpyQuiz")
        a.evaluate("() => SpyQuiz.cmd('start')")
        keys = a.evaluate("() => Object.keys(localStorage)")
        assert len(keys) == 1 and keys[0].startswith("spyquiz:mock:"), keys
        assert a.evaluate("() => SpyQuiz.KEY") != b.evaluate("() => SpyQuiz.KEY")
        b.reload()  # состояние первого файла не должно подтянуться во второй
        b.wait_for_function("() => !!window.SpyQuiz")
        assert b.evaluate("() => SpyQuiz.state.phase") == "SETUP"
        assert a.evaluate("() => SpyQuiz.state.phase") == "TITLE"
    finally:
        context.close()


def test_added_login_is_normalized_to_lowercase(browser, tmp_path_factory, mock):
    """«U1» при добавлении становится u1 и считается автором (авторы в #sec в нижнем регистре)."""
    path = kit_with_roster(tmp_path_factory.mktemp("login"), mock, DISTINCT_ROSTER)
    _, page, errors = open_page(browser, path)
    try:
        page.get_by_role("button", name="Начать показ").click()
        page.get_by_role("button", name="Дальше: правила").click()
        page.get_by_role("button", name="Дальше: команды").click()
        assert page.get_by_text("Нет игроков с вопросами").count() == 1
        page.get_by_label("Новый игрок").fill(" U1 ")
        page.get_by_role("button", name="Добавить игрока").click()
        assert page.evaluate("() => SpyQuiz.state.players.map((p) => p.login)") == [
            "p1",
            "p2",
            "p3",
            "p4",
            "u1",
        ]
        page.get_by_label("Команда игрока u1").select_option("1")
        assert page.get_by_text("Проверки: ОК").count() == 1  # u1 — автор, обвинения возможны
        assert not errors, errors
    finally:
        page.context.close()


def test_kit_warns_about_authors_not_in_game(browser, kit, tmp_path_factory, mock):
    """Ростер без авторов: предупреждение рядом с «Проверками», старт не блокируется."""
    path = kit_with_roster(tmp_path_factory.mktemp("authors"), mock, DISTINCT_ROSTER)
    _, page, errors = open_page(browser, path)
    try:
        page.get_by_role("button", name="Начать показ").click()
        page.get_by_role("button", name="Дальше: правила").click()
        page.get_by_role("button", name="Дальше: команды").click()
        assert page.get_by_text("Авторы не в игре: u1, u2, u3, u4").count() == 1
        page.get_by_role("button", name="Начать с проблемами…").click()
        page.get_by_role("button", name="Начать всё равно").click()  # предупреждение не блокирует
        assert page.evaluate("() => SpyQuiz.state.phase") == "ROUND"
        assert not errors, errors
    finally:
        page.context.close()
    _, page2, _ = open_page(browser, kit)  # состав из БД: все авторы в командах
    try:
        page2.get_by_role("button", name="Начать показ").click()
        page2.get_by_role("button", name="Дальше: правила").click()
        page2.get_by_role("button", name="Дальше: команды").click()
        assert page2.get_by_text("Авторы не в игре").count() == 0
        assert page2.get_by_text("Проверки: ОК").count() == 1
    finally:
        page2.context.close()


def test_kit_requests_wake_lock_for_tv_and_host(browser, kit):
    """Wake Lock в kit: запрос при загрузке и при возврате вкладки; без API — работает."""
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    context.add_init_script(
        "window.__wake = []; Object.defineProperty(navigator, 'wakeLock', { configurable: true,"
        " value: { request: async (k) => { window.__wake.push(k); return { release() {} }; } } });"
    )
    host, tv = context.new_page(), context.new_page()
    errors = watch(host) + watch(tv)
    try:
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        for pg in (host, tv):
            pg.wait_for_function("() => window.__wake.length >= 1")
            assert pg.evaluate("() => window.__wake[0]") == "screen"
            pg.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
            pg.wait_for_function("() => window.__wake.length >= 2")
        assert not errors, errors
    finally:
        context.close()


# ---------- 8. продолжить с места падения: загрузка снимка состояния из приложения ----------
def _snapshot_from_game(mock, tmp_path):
    """Игра через API приложения до MOLE раунда 2 с отметками и листками -> файл снимка."""
    import json as jsonlib

    from app.config import Settings
    from app.game import Game, accuse, host_command, skip
    from app.snapshot import write_snapshot

    ev, data, rules, base, db = mock
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=base / "events",
        public_url="http://t",
    )
    g = Game.load(db, base / "events", "mock")
    g.reset(db)  # функцию можно вызывать повторно в одном тестовом модуле
    g.save(db)
    t0 = 1_000_000.0
    g.clock = lambda: t0
    host_command(db, g, "start_game", {}, t0)
    host_command(db, g, "start_round", {}, t0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, t0)
        host_command(db, g, "next", {}, t0)
    host_command(db, g, "to_review", {}, t0)
    for _ in g.round_questions():
        host_command(db, g, "mark", {"team": 1, "correct": "1"}, t0)
        host_command(db, g, "mark", {"team": 2, "correct": "0"}, t0)
        host_command(db, g, "review_next", {}, t0)
    host_command(db, g, "next_round", {}, t0)
    host_command(db, g, "start_round", {}, t0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, t0)
        host_command(db, g, "next", {}, t0)
    accuse(db, g, "u1", g.round_questions()[0].num, "u3")
    skip(db, g, "u2")
    db.set_team("mock", 1, "Синие")  # название команды менялось в SETUP, в снимке оно актуальное
    g.teams[1] = "Синие"
    path = write_snapshot(settings, g)
    assert path and g.phase == "MOLE"
    return path, jsonlib.loads(path.read_text(encoding="utf-8"))


def test_kit_loads_state_snapshot_and_matches_scores(browser, kit, mock, tmp_path_factory):
    """После сбоя приложения ведущий загружает файл состояния: команды, отметки, очки те же."""
    _, data, _, _, _ = mock
    path, snap = _snapshot_from_game(mock, tmp_path_factory.mktemp("snap"))
    _, page, errors = open_page(browser, kit)
    try:
        _to_teams(page)
        # повреждённый JSON и чужой event_id отклоняются, состояние не меняется
        broken = path.with_name("broken.json")
        broken.write_text("{not json", encoding="utf-8")
        page.set_input_files("[data-load-state]", str(broken))
        page.wait_for_function(
            "() => document.querySelector('[data-load-status]').textContent"
            ".includes('Не удалось загрузить: файл не является')"
        )
        other = path.with_name("other.json")
        other.write_text(json.dumps({**snap, "event_id": "another"}), encoding="utf-8")
        page.set_input_files("[data-load-state]", str(other))
        page.wait_for_function(
            "() => document.querySelector('[data-load-status]').textContent.includes('«another»')"
        )
        assert page.evaluate(
            "() => [SpyQuiz.state.phase, Object.keys(SpyQuiz.state.marks).length]"
        ) == [
            "TEAMS",
            0,
        ]
        page.set_input_files("[data-load-state]", str(path))  # настоящий снимок
        page.wait_for_function("() => SpyQuiz.state.phase === 'MOLE'")
        state = page.evaluate("() => SpyQuiz.state")
        assert state["round"] == 2 and state["teams"]["1"] == "Синие"
        assert state["marks"] == snap["marks"] and state["slips"] == snap["slips"]
        assert {p["login"]: (p["team"], p["captain"]) for p in state["players"]} == {
            p["login"]: (p["team"], p["captain"]) for p in snap["players"]
        }
        want, idx = expected_scores(data, state)
        got = page.evaluate("() => Scoring.compute(SpyQuiz.PUB, SpyQuiz.SEC, SpyQuiz.state)")
        for login, i in idx.items():
            assert got["total"][login] == want.total[i], login
        best = max(want.total[j] for j in idx.values())
        assert sorted(got["winners"]) == sorted(k for k, i in idx.items() if want.total[i] == best)
        assert "Состояние загружено" in page.inner_text("#host")
        assert not errors, errors
    finally:
        page.context.close()


def test_kit_downloads_csv_and_json_totals(browser, kit, mock, tmp_path_factory):
    path, _ = _snapshot_from_game(mock, tmp_path_factory.mktemp("snap2"))
    snap = json.loads(path.read_text(encoding="utf-8"))
    snap["phase"] = "TOTALS"
    path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    context, page, errors = open_page(browser, kit, accept_downloads=True)
    try:
        _to_teams(page)
        page.set_input_files("[data-load-state]", str(path))
        page.wait_for_function("() => SpyQuiz.state.phase === 'TOTALS'")
        with page.expect_download() as dl:
            page.get_by_role("button", name="Скачать итоги (CSV)").click()
        download = dl.value
        target = tmp_path_factory.mktemp("dl") / download.suggested_filename
        download.save_as(target)
        text = target.read_text(encoding="utf-8")
        assert text.startswith("\ufeff")  # Excel откроет кириллицу
        assert '"Игрок";"Команда";"Командные";"Личные";"Обвинения";"Сумма"' in text
        assert '"u1";"Синие";' in text and "Шпион" not in text
        assert not errors, errors
    finally:
        context.close()


def test_kit_hides_question_during_answer_entry(browser, kit):
    """На ТВ kit во время записи ответа (10 с) нет текста и картинки вопроса — только таймер."""
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    page.clock.install()
    errors = watch(page)
    host, tv = page, context.new_page()
    try:
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        host.wait_for_function("() => !!window.SpyQuiz")
        for c in ("start", "next", "next", "next", "next"):
            host.evaluate("(n) => SpyQuiz.cmd(n)", c)
        tv.wait_for_function("() => document.querySelectorAll('#tv .qtext').length === 1")
        host.clock.fast_forward(60_000)
        tv.wait_for_function("() => document.body.classList.contains('phase-q_answer')")
        assert tv.evaluate("() => document.querySelectorAll('#tv .qtext, #tv .qimg').length") == 0
        assert (
            "Запись ответа" in tv.inner_text("#tv") and tv.inner_text("[data-timer-num]").isdigit()
        )
        assert not errors, errors
    finally:
        context.close()


def test_kit_recap_summary_is_separate_last_step(browser, kit, mock):
    """Разбор kit: один вопрос на экран, сводка обвинений — отдельный последний шаг (2N+1)."""
    _, data, _, _, _ = mock
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    host, tv = context.new_page(), context.new_page()
    errors = watch(host) + watch(tv)
    try:
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        host.wait_for_function("() => !!window.SpyQuiz")
        cmd = lambda name, arg=None: host.evaluate(  # noqa: E731
            "([n, a]) => SpyQuiz.cmd(n, a)", [name, arg or {}]
        )
        for c in ("start", "next", "next", "next", "next"):
            cmd(c)
        for rnd in (1, 2):
            if rnd == 2:
                cmd("next")
                cmd("next")
            for _ in range(4):
                cmd("skip")
            cmd("next")
            for _ in range(4):
                cmd("mark", {"team": "1"})
                cmd("mark", {"team": "2"})
                cmd("next")
        cmd("next")  # SLIPS
        host.evaluate("() => { SpyQuiz.state.slips['1|u1'] = {q: 1, suspect: 'u3'}; }")
        cmd("next")  # RECAP, шаг 0
        total = 2 * len(data.questions) + 1
        assert host.evaluate("() => SpyQuiz.view.recap.total") == total == 17
        for _ in range(1, total):
            cmd("next")
            tv.wait_for_function("() => document.querySelectorAll('#tv .recap-item').length === 1")
            assert "Сводка обвинений" not in tv.inner_text("#tv")
        assert (
            tv.evaluate("() => document.querySelectorAll('#tv .recap-item').length") == 1
        )  # вопрос 8
        cmd("next")  # шаг 17 — сводка
        tv.wait_for_function(
            "() => document.getElementById('tv').textContent.includes('Сводка обвинений')"
        )
        assert tv.evaluate("() => document.querySelectorAll('#tv .recap-item').length") == 0
        assert "Эталон" not in tv.inner_text("#tv") and "u1" in tv.inner_text("#tv")
        view = host.evaluate("() => SpyQuiz.view.recap")
        assert (
            view["step"] == 17 and view["summary"] and all(e["level"] >= 1 for e in view["entries"])
        )
        cmd("next")
        assert host.evaluate("() => SpyQuiz.state.phase") == "TOTALS"
        assert not errors, errors
    finally:
        context.close()


def test_kit_totals_fit_tv_with_many_players(browser, tmp_path_factory, mock):
    """8 игроков: итоги на ТВ (игроки — столбцы) влезают в 1920×1080 без скролла."""
    ev, data, rules, base, _ = mock
    players = [
        {"login": f"p{i}", "team": 1 if i % 2 else 2, "is_captain": i in (1, 2)}
        for i in range(1, 9)
    ]
    path = build(
        tmp_path_factory.mktemp("many") / "game.html",
        ev,
        data,
        rules,
        base / "events",
        Roster(players, {1: "Команда 1", 2: "Команда 2"}, list(data.authors)),
    )
    snap = path.with_name("state.json")
    marks = {f"q{n}|1": True for n in range(1, 9)} | {f"q{n}|2": False for n in range(1, 9)}
    snap.write_text(
        json.dumps(
            {
                "event_id": "mock",
                "version": 1,
                "generated_at": "x",
                "phase": "TOTALS",
                "round": 2,
                "pos": 0,
                "step": 16,
                "teams": {"1": "Команда 1", "2": "Команда 2"},
                "players": players,
                "marks": marks,
                "slips": {},
            }
        ),
        encoding="utf-8",
    )
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    host, tv = context.new_page(), context.new_page()
    errors = watch(host) + watch(tv)
    try:
        host.goto(path.as_uri())
        tv.goto(path.as_uri() + "?tv")
        _to_teams(host)
        host.set_input_files("[data-load-state]", str(snap))
        host.wait_for_function("() => SpyQuiz.state.phase === 'TOTALS'")
        tv.wait_for_function("() => document.body.classList.contains('phase-totals')")
        geo = tv.evaluate(
            """() => {
              const tbl = document.querySelector('#tv table.scores');
              const ths = [...tbl.querySelectorAll('tr:first-child th')];
              const last = ths[ths.length - 1];
              const stage = document.querySelector('#tv .stage');
              return {
                right: Math.round(tbl.getBoundingClientRect().right), width: innerWidth,
                cols: ths.length, lastTh: last.textContent,
                lastRight: Math.round(last.getBoundingClientRect().right),
                stageScroll: stage.scrollHeight, stageClient: stage.clientHeight,
              };
            }"""
        )
        assert geo["cols"] == 9 and geo["lastTh"].startswith("p8"), geo
        assert geo["right"] <= geo["width"] and geo["lastRight"] <= geo["width"], geo
        assert geo["stageScroll"] <= geo["stageClient"], geo  # без вертикального скролла
        rows = tv.evaluate(
            "() => [...document.querySelectorAll('#tv table tr th:first-child')]"
            ".map((e) => e.textContent)"
        )
        assert rows == ["Игрок", "Командные", "Личные", "Обвинения", "Сумма"]
        assert (
            tv.evaluate("() => document.querySelectorAll('#tv td.win').length") >= 8
        )  # победители подсвечены
        assert not errors, errors
    finally:
        context.close()


def test_host_hotkeys_help_and_reset_dialog(browser, kit):
    _, page, errors = open_page(browser, kit)
    try:
        page.get_by_role("button", name="Начать показ").click()
        page.get_by_role("button", name="Дальше: правила").click()
        page.get_by_role("button", name="Дальше: команды").click()
        page.get_by_label("Новый игрок").focus()
        page.keyboard.press("ArrowRight")  # в поле ввода горячие клавиши не работают
        assert page.evaluate("() => SpyQuiz.state.phase") == "TEAMS"
        page.evaluate("() => document.activeElement.blur()")
        page.keyboard.press("?")
        assert page.locator(".keys-help").evaluate("d => d.open") is True
        page.keyboard.press("?")
        assert page.locator(".keys-help").evaluate("d => d.open") is False
        page.locator(".more-menu summary").click()
        page.get_by_role("button", name="Сначала…").click()
        assert page.locator("#reset-dialog").evaluate("d => d.open") is True
        page.get_by_role("button", name="Начать сначала").click()
        assert page.evaluate("() => SpyQuiz.state.phase") == "SETUP"
        assert not errors, errors
    finally:
        page.context.close()


def test_host_review_hotkeys_set_marks(browser, kit, mock):
    _, data, _, _, _ = mock
    _, page, errors = open_page(browser, kit)
    first = data.rounds[0][0]
    key = f"q{first.num}"
    try:
        _to_teams(page)
        page.get_by_role("button", name="Начать игру").click()
        page.get_by_role("button", name="Начать раунд").click()
        for _ in range(4):
            page.get_by_role("button", name="Пропустить вопрос").click()
        page.get_by_role("button", name="К проверке").click()
        page.keyboard.press("1")
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|1']") is True
        page.keyboard.press("2")
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|1']") is False
        page.keyboard.press("3")
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|2']") is True
        page.keyboard.press("4")
        assert page.evaluate(f"() => SpyQuiz.state.marks['{key}|2']") is False
        assert not errors, errors
    finally:
        page.context.close()


def test_long_rules_fit_tv_without_clipping(browser, tmp_path_factory, mock):
    """Десять длинных абзацев правил: ТВ без скролла и без обрезки на 1280×720 и 1920×1080."""
    ev, data, _, base, db = mock
    long_rules = "\n\n".join(
        f"## Раздел {i}\n\n" + ("Очень длинный абзац правил для проверки вёрстки. " * 8)
        for i in range(1, 11)
    )
    path = build(
        tmp_path_factory.mktemp("rules") / "game.html",
        ev,
        data,
        long_rules,
        base / "events",
        Roster.from_db(db, "mock", data),
    )
    for width, height in ((1280, 720), (1920, 1080)):
        context = browser.new_context(viewport={"width": width, "height": height})
        host, tv = context.new_page(), context.new_page()
        errors = watch(host) + watch(tv)
        tv_errors = []
        try:
            host.goto(path.as_uri())
            tv.goto(path.as_uri() + "?tv")
            host.wait_for_function("() => !!window.SpyQuiz")
            tv.wait_for_function("() => !!window.SpyQuiz")
            host.get_by_role("button", name="Начать показ").click()
            host.get_by_role("button", name="Дальше: правила").click()
            tv.wait_for_function("() => document.body.classList.contains('phase-rules')")
            tv.wait_for_timeout(300)
            geo = tv.evaluate(
                """() => {
                  const st = document.querySelector('#tv .stage');
                  const rb = document.querySelector('#tv .rules-body');
                  return {
                    stage: [st.clientWidth, st.clientHeight, st.scrollWidth, st.scrollHeight],
                    rules: [rb.clientWidth, rb.clientHeight, rb.scrollWidth, rb.scrollHeight],
                  };
                }"""
            )
            assert geo["stage"][2] <= geo["stage"][0] and geo["stage"][3] <= geo["stage"][1], geo
            assert geo["rules"][2] <= geo["rules"][0] and geo["rules"][3] <= geo["rules"][1], geo
            assert host.evaluate("() => ViewsTv.rulesPages(SpyQuiz.PUB.rules_html).length") > 1
            assert not errors and not tv_errors, (errors, tv_errors)
        finally:
            context.close()


def test_ellipsize(browser, kit):
    context, page, errors = open_page(browser, kit)
    try:
        assert page.evaluate("ViewsHost.ellipsize('один два три четыре', 10)") == "один два…"
        assert page.evaluate("ViewsHost.ellipsize('короткий', 20)") == "короткий"
        assert page.evaluate("ViewsHost.SLIP_TITLE_CHARS") == 24
        assert not errors, errors
    finally:
        context.close()


def _long_page(page, phase, step=2):
    page.evaluate(
        """([phase, step]) => {
            const q = SpyQuiz.PUB.rounds[0][0];
            const long = 'Очень длинный текст для проверки переполнения. '.repeat(80);
            const canvas = document.createElement('canvas');
            canvas.width = 1600; canvas.height = 900;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#336699'; ctx.fillRect(0, 0, 1600, 900);
            const uri = canvas.toDataURL('image/png');
            q.question_html = '<p>' + long + '</p>';
            q.answer_html = '<p>' + long + '</p>';
            q.comment_html = '<p>' + long + '</p>';
            q.question_image = uri; q.answer_image = uri;
            SpyQuiz.state.round = 1; SpyQuiz.state.pos = 0;
            SpyQuiz.state.phase = phase;
            SpyQuiz.state.recap = { step: step };
            SpyQuiz.state.marks = { [q.key + '|1']: true, [q.key + '|2']: false };
            SpyQuiz.render();
        }""",
        [phase, step],
    )
    page.wait_for_timeout(500)


def _overflow(page, selector):
    return page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const imgs = [...el.querySelectorAll('img')].map((img) => {
                const r = img.getBoundingClientRect();
                return {top: r.top, left: r.left, bottom: r.bottom, right: r.right,
                        w: r.width, h: r.height, vw: innerWidth, vh: innerHeight};
            });
            return {
                sh: el.scrollHeight, ch: el.clientHeight,
                sw: el.scrollWidth, cw: el.clientWidth, imgs
            };
        }""",
        selector,
    )


def test_review_recap_fit_long_content(browser, kit):
    for width, height in ((1920, 1080), (1280, 720)):
        context, page, errors = open_page(
            browser, kit, tv=True, viewport={"width": width, "height": height}
        )
        try:
            _long_page(page, "REVIEW")
            data = _overflow(page, "#tv .stage.review")
            assert data and data["sh"] <= data["ch"] + 1 and data["sw"] <= data["cw"] + 1, data
            for img in data["imgs"]:
                assert img["top"] >= -1 and img["left"] >= -1
                assert img["bottom"] <= img["vh"] + 1 and img["right"] <= img["vw"] + 1, img
            _long_page(page, "RECAP", 2)
            data = _overflow(page, "#tv .stage.recap")
            assert data and data["sh"] <= data["ch"] + 1 and data["sw"] <= data["cw"] + 1, data
            for img in data["imgs"]:
                assert img["bottom"] <= img["vh"] + 1 and img["right"] <= img["vw"] + 1, img
            assert not errors, errors
        finally:
            context.close()


def test_mini_review_fits(browser, kit):
    context, page, errors = open_page(browser, kit, viewport={"width": 1280, "height": 720})
    try:
        _long_page(page, "REVIEW")
        data = _overflow(page, ".mini-inner .stage.review")
        assert data and data["sh"] <= data["ch"] + 1 and data["sw"] <= data["cw"] + 1, data
        assert not errors, errors
    finally:
        context.close()


def test_kit_recap_intro_screen_at_step_zero(browser, kit, mock):
    """Разбор kit, шаг 0: «А сейчас — разбор!» с числом вопросов на ТВ, как в приложении."""
    _, data, _, _, _ = mock
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    host, tv = context.new_page(), context.new_page()
    errors = watch(host) + watch(tv)
    try:
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        host.wait_for_function("() => !!window.SpyQuiz")
        cmd = lambda name, arg=None: host.evaluate(  # noqa: E731
            "([n, a]) => SpyQuiz.cmd(n, a)", [name, arg or {}]
        )
        for c in ("start", "next", "next", "next", "next"):
            cmd(c)
        for rnd in (1, 2):
            if rnd == 2:
                cmd("next")
                cmd("next")
            for _ in range(4):
                cmd("skip")
            cmd("next")
            for _ in range(4):
                cmd("mark", {"team": "1"})
                cmd("mark", {"team": "2"})
                cmd("next")
        cmd("next")  # SLIPS
        cmd("next")  # RECAP, шаг 0
        tv.wait_for_function(
            "() => document.getElementById('tv').textContent.includes('А сейчас — разбор!')"
        )
        text = tv.inner_text("#tv")
        assert f"Вопросов: {len(data.questions)}" in text
        assert tv.evaluate("() => document.querySelectorAll('#tv .recap-item').length") == 0
        assert tv.evaluate("() => document.querySelector('#tv .recap-intro') !== null")
        # экран ведущего на этом шаге не пустой
        assert "Шаг 1 из" in host.inner_text("#host") or "Разбор" in host.inner_text("#host")
        cmd("next")  # шаг 1 — первый вопрос
        tv.wait_for_function("() => document.querySelectorAll('#tv .recap-item').length === 1")
        assert "А сейчас — разбор!" not in tv.inner_text("#tv")
        assert not errors, errors
    finally:
        context.close()


def test_kit_image_text_reserve_tv_and_portrait(browser, kit):
    """Резерв под картинку в комплекте: длинный текст + картинка на ТВ (широкий и портретный)."""
    for width, height in ((1920, 1080), (1366, 768), (1280, 720), (1080, 1920)):
        context, page, errors = open_page(
            browser, kit, tv=True, viewport={"width": width, "height": height}
        )
        try:
            wide = width / height >= 4 / 3
            for phase in ("Q_DISCUSS", "REVIEW", "RECAP"):
                _long_page(page, phase, 2)
                selector = {
                    "Q_DISCUSS": "#tv .stage.question",
                    "REVIEW": "#tv .stage.review",
                    "RECAP": "#tv .stage.recap",
                }[phase]
                data = _overflow(page, selector)
                assert data and data["sh"] <= data["ch"] + 1 and data["sw"] <= data["cw"] + 1, (
                    phase,
                    data,
                )
                boxes = page.evaluate(
                    """(sel) => {
                        const stage = document.querySelector(sel);
                        const sel2 = ['.qbody', '.review-question', '.answer-box',
                            '.recap-question', '.recap-side'];
                        return [...stage.querySelectorAll(sel2.join(','))]
                          .filter((el) => el.scrollHeight > el.clientHeight + 1
                            || el.scrollWidth > el.clientWidth + 1)
                          .map((el) => el.className);
                    }""",
                    selector,
                )
                assert not boxes, (phase, width, height, boxes)
                assert data["imgs"], phase
                for img in data["imgs"]:
                    assert img["top"] >= -1 and img["left"] >= -1
                    assert img["bottom"] <= img["vh"] + 1 and img["right"] <= img["vw"] + 1, (
                        phase,
                        img,
                    )
                    assert img["h"] > 0 and img["w"] > 0, (phase, img)
                if phase == "Q_DISCUSS":
                    img = data["imgs"][0]
                    stage = page.evaluate(
                        "(s) => [document.querySelector(s).clientWidth,"
                        " document.querySelector(s).clientHeight]",
                        selector,
                    )
                    if wide:
                        assert img["w"] >= 0.40 * stage[0] - 2, (width, height, img, stage)
                    else:
                        assert img["h"] >= 0.25 * stage[1] - 2, (width, height, img, stage)
                fs = page.evaluate(
                    "(sel) => parseFloat(getComputedStyle("
                    "document.querySelector(sel + ' .qtext') || document.body).fontSize)",
                    selector,
                )
                assert fs >= 10, (phase, fs)
            assert not errors, errors
        finally:
            context.close()


def test_kit_host_thumbnail_opens_dialog(browser, kit):
    """Пульт комплекта: клик по картинке проверки открывает dialog, Esc закрывает."""
    context, page, errors = open_page(browser, kit, viewport={"width": 1400, "height": 1000})
    try:
        _to_teams(page)
        click = lambda name, nth=0: page.get_by_role("button", name=name).nth(nth).click()  # noqa: E731
        click("Начать игру")
        click("Начать раунд")
        for _ in range(4):
            click("Пропустить")
        click("К проверке")
        for _ in range(4):  # в демо картинки не у каждого вопроса
            if page.locator(".review-data .review-question .qimg").count():
                break
            click("Дальше")
        page.locator(".review-data .review-question .qimg").first.click()
        page.locator("dialog.img-dialog[open]").wait_for()
        page.keyboard.press("Escape")
        assert page.locator("dialog.img-dialog[open]").count() == 0
        assert not errors, errors
    finally:
        context.close()
