"""Мок целиком через HTTP (раздел 9): вход, пятый игрок, команды, раунды, обвинения, разбор."""

import re
import time

import pytest
from fastapi.testclient import TestClient

from app import config
from app import game as G
from app.config import Settings
from app.main import app

SECRET_ANSWERS = ("3600", "Меркурий", "Оттава", "Кленовый лист", "нитроген")
FORM_HIDDEN_RE = re.compile(
    r'<form id="answer-form"[^>]*\bhidden'
)  # форма есть у всех, скрыта не-капитанам


def login(client, username="admin", password="secret"):
    page = client.get("/admin/login")
    assert page.status_code == 200, page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/admin/login",
        data={"username": username, "password": password, "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def csrf(client):
    page = client.get("/admin")
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        host_key="TESTKEY",
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://testserver",
        admin_username="admin",
        admin_password="secret",
        trust_proxy=True,
    )
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(app) as client:
        login(client)
        r = client.post(
            "/admin/mock", data={"id": "mock", "_csrf": csrf(client)}, follow_redirects=False
        )
        assert r.status_code == 303, r.text
        slug = app.state.db.get_event("mock")["host_slug"]
        yield client, slug, app.state.db


def host_cmd(client, slug, cmd, **data):
    r = client.post(f"/e/mock/h/{slug}/cmd/{cmd}", data=data)
    assert r.status_code == 200, r.text
    return r.text


def phase_of(client):
    m = re.search(r'data-phase="([A-Z_]+)"', client.get("/e/mock/tv").text)
    assert m is not None, "на странице ТВ нет data-phase"
    return m.group(1)


def assert_no_secrets(html):
    for fragment in SECRET_ANSWERS:
        assert fragment not in html, fragment
    assert not re.search(r"\bu[1-4]-[12]\b", html), "утечка id вопроса с логином автора"
    assert "Шпион" not in html


def play_question(client, slug, answers=("Синие: ответ", "Красные: ответ")):
    """Капитаны отвечают во время обсуждения (разрешено), затем вопрос пропускается -> Q_WAIT."""
    if answers:
        for login, text in zip(("u1", "u2"), answers, strict=True):
            r = client.post(f"/e/mock/p/{login}/answer", data={"text": text})
            assert r.status_code == 200 and "error" not in r.text, r.text
    host_cmd(client, slug, "skip_question")
    assert phase_of(client) == "Q_WAIT"


def expire_timer():
    db = app.state.db
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    row["deadline_ts"] = time.time() - 100
    db.save_game("mock", **row)


def play_round(client, slug, rnd):
    host_cmd(client, slug, "start_round")
    for i in range(1, 5):
        assert phase_of(client) == "Q_DISCUSS"
        play_question(client, slug, answers=(f"А {rnd}-{i}", f"Б {rnd}-{i}") if i == 1 else None)
        host_cmd(client, slug, "next")
    assert phase_of(client) == "MOLE"


def test_frag_fast_path_304_without_game_load(world, monkeypatch):
    """Опрос с актуальной версией не грузит игру: 304 по одной строке game."""
    client, slug, db = world
    host_cmd(client, slug, "start_game")  # создаёт строку game с версией
    version = db.load_game("mock")["version"]
    calls = {"n": 0}
    orig = G.Game.load

    def counting_load(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(G.Game, "load", counting_load)
    r = client.get(f"/e/mock/tv/frag?v={version}")
    assert r.status_code == 304
    assert calls["n"] == 0


def test_frag_slow_path_on_version_change_or_deadline(world):
    """Другая версия или наступивший дедлайн — медленный путь и новый фрагмент."""
    client, slug, db = world
    host_cmd(client, slug, "start_game")
    old_version = db.load_game("mock")["version"]
    assert client.get(f"/e/mock/tv/frag?v={old_version + 1}").status_code == 200

    host_cmd(client, slug, "start_round")
    version = db.load_game("mock")["version"]
    assert client.get(f"/e/mock/tv/frag?v={version}").status_code == 304
    expire_timer()
    r = client.get(f"/e/mock/tv/frag?v={version}")
    assert r.status_code == 200 and 'data-phase="Q_WAIT"' in r.text  # дедлайн давно прошёл
    assert db.load_game("mock")["version"] > version
    # игрок проверяется только на медленном пути (с неактуальной версией)
    assert client.get(f"/e/mock/p/nobody/frag?v={version}").status_code == 404


def test_admin_requires_login_for_browser_and_htmx(world):
    client, slug, db = world
    client.post("/admin/logout", data={"_csrf": csrf(client)}, follow_redirects=False)
    for path in ("/admin", "/admin/events/mock", "/admin/events/mock/fallback/game.html"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/admin/login"), path
    r = client.get("/admin", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["HX-Redirect"].startswith("/admin/login")


def test_admin_post_requires_csrf(world):
    client, slug, db = world
    r = client.post("/admin/mock", data={"id": "x"}, follow_redirects=False)
    assert r.status_code == 403


def test_admin_login_rate_limit(world):
    client, slug, db = world
    client.post("/admin/logout", data={"_csrf": csrf(client)}, follow_redirects=False)
    ip = "203.0.113.9"
    page = client.get("/admin/login", headers={"X-Forwarded-For": ip})
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    for _ in range(5):
        r = client.post(
            "/admin/login",
            data={"username": "admin", "password": "wrong", "_csrf": token, "next": "/admin"},
            headers={"X-Forwarded-For": ip},
            follow_redirects=False,
        )
        assert r.status_code == 401
    r = client.post(
        "/admin/login",
        data={"username": "admin", "password": "wrong", "_csrf": token, "next": "/admin"},
        headers={"X-Forwarded-For": ip},
        follow_redirects=False,
    )
    assert r.status_code == 429


def test_admin_settings_and_rules(world):
    from app.service import DEFAULT_RULES, rules_text

    client, slug, db = world
    r = client.post(
        "/admin/events/mock/settings",
        data={"name": "Новое название", "min_round_size": "2", "seed": "42", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    ev = db.get_event("mock")
    assert ev["name"] == "Новое название" and ev["min_round_size"] == 2 and ev["seed"] == 42
    r = client.post(
        "/admin/events/mock/settings",
        data={"name": "Новое название", "min_round_size": "0", "seed": "42", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert (
        r.status_code == 303 and db.get_event("mock")["min_round_size"] == 2
    )  # 3 невалидно для мока
    r = client.post(
        "/admin/events/mock/settings",
        data={
            "name": "Новое название",
            "min_round_size": "2",
            "seed": "42",
            "shuffle": "1",
            "_csrf": csrf(client),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and db.get_event("mock")["seed"] != 42
    r = client.post(
        "/admin/events/mock/rules",
        data={"rules": "Новые правила", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "Новые правила" in rules_text(
        config.settings.events_dir, "mock"
    )
    r = client.post(
        "/admin/events/mock/rules",
        data={"reset": "1", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303 and rules_text(config.settings.events_dir, "mock") == DEFAULT_RULES
    # вне SETUP изменения запрещены
    host_cmd(client, slug, "start_game")
    before = db.get_event("mock")["name"]
    r = client.post(
        "/admin/events/mock/settings",
        data={
            "name": "Не должно сохраниться",
            "min_round_size": "3",
            "seed": "1",
            "_csrf": csrf(client),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and db.get_event("mock")["name"] == before


def test_admin_event_shows_round_metadata(world):
    client, slug, db = world
    page = client.get("/admin/events/mock")
    assert page.status_code == 200
    assert "Раундов: 2" in page.text and "4, 4" in page.text
    settings = client.get("/admin/events/mock?tab=settings")
    assert 'name="min_round_size"' in settings.text
    cards = client.get("/admin")
    assert "Раунды" in cards.text and "4, 4" in cards.text
    new_page = client.get("/admin/new")
    assert 'name="min_round_size"' in new_page.text


def test_admin_preview_is_hidden_until_unlocked(world, monkeypatch):
    client, slug, db = world
    page = client.get("/admin/events/mock/preview")
    assert page.status_code == 200 and "Спойлеры скрыты" in page.text
    assert "Какой город" not in page.text
    r = client.post(
        "/admin/events/mock/preview/unlock",
        data={"_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get("/admin/events/mock/preview")
    assert "Какой город" in page.text
    # без показа авторов фильтр по автору игнорируется и не раскрывает логины
    hidden = client.get("/admin/events/mock/preview?author=u1")
    assert "автор:" not in hidden.text
    assert hidden.text.count('class="preview-card"') == 8
    # остальные вкладки не содержат текстов вопросов
    assert "Какой город" not in client.get("/admin/events/mock?tab=overview").text
    assert "Какой город" not in client.get("/admin/events/mock?tab=presentations").text
    # TTL 10 минут
    real = time.time
    monkeypatch.setattr("app.main.time.time", lambda: real() + 601)
    assert "Какой город" not in client.get("/admin/events/mock/preview").text
    monkeypatch.undo()
    client.post(
        "/admin/events/mock/preview/hide",
        data={"_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert "Какой город" not in client.get("/admin/events/mock/preview").text


def test_admin_disabled_returns_503(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        host_key="K",
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
    )
    monkeypatch.setattr(config, "settings", settings)
    from app.main import create_app

    with TestClient(create_app()) as client:
        r = client.get("/admin/login")
        assert r.status_code == 503 and "ADMIN_USERNAME" in r.text


def test_non_ascii_wrong_login_and_slug_are_safe(world):
    """compare_digest на str падает на кириллице; после кодирования — 401/403, не 500."""
    client, slug, db = world
    token = csrf(client)
    r = client.post(
        "/admin/login",
        data={"username": "Админ", "password": "Пароль", "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 401
    assert client.get(f"/e/mock/h/{slug}НЕВЕРНО").status_code == 403


def test_full_mock_game_over_http(world):
    client, slug, db = world
    assert client.get("/admin").status_code == 200
    assert client.get(f"/e/mock/h/{slug}").status_code == 200
    assert client.get("/e/mock/h/wrong-slug").status_code == 403
    tv = client.get("/e/mock/tv")
    assert tv.status_code == 200 and "Ведущий" in tv.text and "Игроки" in tv.text
    assert "qr/host.svg" in tv.text and "qr/join.svg" in tv.text
    # опрос морфит #app (не пересоздаёт); версия в hx-vals обновляется вместе с фрагментом
    assert 'hx-trigger="every 2s"' in tv.text and 'hx-target="#app"' in tv.text
    assert 'hx-swap="morph:outerHTML"' in tv.text and 'hx-ext="morph"' in tv.text
    assert 'hx-vals=\'{"v": "0"}\'' in tv.text
    assert (
        'data-version="0"' in tv.text and 'class="timer-num">' not in tv.text
    )  # таймера нет в лобби
    assert "idiomorph-ext.min.js" in tv.text and '<script src="http' not in tv.text
    assert client.get("/e/mock/qr/host.svg").status_code == 200
    assert client.get("/e/mock/qr/join.svg").status_code == 200
    assert_no_secrets(tv.text)
    # опрос фрагментов: 304, пока версия не изменилась; версия не растёт от самих опросов
    frag = client.get("/e/mock/tv/frag?v=0")
    assert frag.status_code == 304
    for _ in range(5):
        assert client.get("/e/mock/tv/frag?v=0").status_code == 304
        assert client.get("/e/mock/h/{slug}/frag?v=0".replace("{slug}", slug)).status_code == 304
    assert (db.load_game("mock") or {"version": 0})["version"] == 0
    frag = client.get("/e/mock/tv/frag?v=-1")
    assert frag.status_code == 200 and 'id="app"' in frag.text
    # вход игроков
    assert client.get("/e/mock/join").status_code == 200
    for i in range(1, 5):
        r = client.post("/e/mock/join", data={"login": f"U{i}"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/e/mock/p/u{i}"
        page = client.get(f"/e/mock/p/u{i}")
        assert page.status_code == 200 and f"u{i}" in page.text
    captain = client.get("/e/mock/p/u1").text
    assert 'id="answer-form"' in captain and "капитан" in captain
    assert FORM_HIDDEN_RE.search(client.get("/e/mock/p/u3").text)  # не-капитану форма скрыта
    # ответ капитана до старта: статус отдельным фрагментом (без вложенного #app), ошибка видна
    r = client.post("/e/mock/p/u1/answer", data={"text": "x"})
    assert r.status_code == 200 and 'id="app"' not in r.text and "сейчас нельзя" in r.text
    assert client.get("/e/mock/p/nobody", follow_redirects=False).status_code == 303
    # пятый игрок: неизвестный логин -> pending -> ведущий принимает -> команда
    r = client.post("/e/mock/join", data={"login": "u5"}, follow_redirects=False)
    assert r.status_code == 303
    assert "подтвердит" in client.get("/e/mock/p/u5").text
    host = client.get(f"/e/mock/h/{slug}").text
    assert "Новые игроки" in host and "u5" in host
    r = client.post(f"/e/mock/h/{slug}/cmd/start_game", data={})
    assert "неподтвержд" in r.text and phase_of(client) == "SETUP"
    host_cmd(client, slug, "approve_player", login="u5")
    host_cmd(client, slug, "assign_team", login="u5", team=1)
    assert "Ожидайте распределения" not in client.get("/e/mock/p/u5").text
    host_cmd(client, slug, "set_team_name", team=1, name="Синие")
    host_cmd(client, slug, "set_team_name", team=2, name="Красные")
    assert "Синие" in client.get("/e/mock/tv").text
    # скрытие QR ведущего и старт
    host_cmd(client, slug, "hide_qr")
    tv = client.get("/e/mock/tv")
    assert "qr/host.svg" not in tv.text and "Ведущий" not in tv.text and "qr/join.svg" in tv.text
    host_cmd(client, slug, "start_game")
    assert phase_of(client) == "READY" and "Раунд 1" in client.get("/e/mock/tv").text
    host_cmd(client, slug, "start_round")
    assert phase_of(client) == "Q_DISCUSS"
    tv = client.get("/e/mock/tv").text
    assert "Вопрос №" in tv and "data-deadline" in tv
    assert_no_secrets(tv)
    assert_no_secrets(client.get(f"/e/mock/h/{slug}").text)
    # ответ капитана: только капитан, окно закрывается по времени (ленивый tick)
    r = client.post("/e/mock/p/u3/answer", data={"text": "x"})
    assert "капитан" in r.text
    version_before = db.load_game("mock")["version"]
    r = client.post("/e/mock/p/u1/answer", data={"text": "А 1-1"})
    assert r.status_code == 200
    assert db.load_game("mock")["version"] == version_before  # ответ не меняет версию
    assert "А 1-1" not in client.get("/e/mock/tv").text  # ответы скрыты до проверки
    host_cmd(client, slug, "pause")
    assert "Продолжить" in client.get(f"/e/mock/h/{slug}").text
    host_cmd(client, slug, "resume")
    host_cmd(client, slug, "adjust", delta=30)
    host_cmd(client, slug, "adjust", delta=-30)
    # ленивый tick: дедлайн в прошлом -> обсуждение и окно ответа закрываются при следующем запросе
    expire_timer()
    assert phase_of(client) == "Q_WAIT"
    host_cmd(client, slug, "next")
    assert phase_of(client) == "Q_DISCUSS"
    host_cmd(client, slug, "skip_question")
    host_cmd(client, slug, "next")
    for _ in range(2, 4):  # вопросы 3 и 4
        play_question(client, slug)
        host_cmd(client, slug, "next")
    assert phase_of(client) == "MOLE"
    tv = client.get("/e/mock/tv").text
    assert "Выбор крота" in tv and "Готовы 0/5" in tv
    assert_no_secrets(tv)
    # форма крота у игрока: два списка, две кнопки, жетон раунда
    p = client.get("/e/mock/p/u1").text
    assert "Жетон раунда: 1/1" in p and "Обвинить" in p and "Пропустить, никого не обвиняю" in p
    assert (
        "<select" in p and "u3" in p and "u2" not in p.split("Кто автор?")[1].split("</select>")[0]
    )
    q_m = re.search(r'name="question"[^>]*><option value="(\d+)"', p)
    assert q_m is not None
    q_num = int(q_m.group(1))
    r = client.post("/e/mock/p/u1/accuse", data={"question": q_num, "suspect": "u2"})
    assert "вашей команды" in r.text
    r = client.post("/e/mock/p/u1/accuse", data={"question": q_num, "suspect": "u3"})
    assert "Принято" in r.text and "Жетон раунда: 0/1" in r.text
    r = client.post("/e/mock/p/u1/accuse", data={"question": q_num, "suspect": "u3"})
    assert "уже использован" in r.text
    assert client.post("/e/mock/p/u2/skip").status_code == 200
    assert "Пропуск принят" in client.get("/e/mock/p/u2").text
    r = client.post("/e/mock/p/u2/accuse", data={"question": q_num, "suspect": "u4"})
    assert "уже пропустили" in r.text
    client.post("/e/mock/p/u3/skip")
    host = client.get(f"/e/mock/h/{slug}").text
    assert "Готово 3/5" in host and "u3" not in host.split("Готово")[1].split("</p>")[0]
    host_cmd(client, slug, "to_review")  # u4 и u5 не нажали — пропустили
    assert phase_of(client) == "REVIEW"
    tv = client.get("/e/mock/tv").text
    assert "Эталон" in tv and "А 1-1" in tv, (db.list_answers("mock"), tv[:200])  # эталон и ответы
    assert "Шпион" not in tv
    host = client.get(f"/e/mock/h/{slug}").text
    assert "Верно" in host and "Неверно" in host
    for i in range(4):
        host_cmd(client, slug, "mark", team=1, correct="1")
        host_cmd(client, slug, "mark", team=2, correct="0")
        if "✓" not in client.get("/e/mock/tv").text and i == 0:
            pytest.fail("отметка не показана на ТВ")
        host_cmd(client, slug, "review_next")
    assert phase_of(client) == "SCORES"
    tv = client.get("/e/mock/tv").text
    assert "Итого" in tv and "Синие" in tv and "Шпион" not in tv
    host_cmd(client, slug, "reopen_round")
    assert phase_of(client) == "REVIEW"
    host_cmd(client, slug, "mark", team=1, correct="1")
    for _ in range(4):
        host_cmd(client, slug, "review_next")
    host_cmd(client, slug, "next_round")
    assert phase_of(client) == "READY"
    play_round(client, slug, 2)
    client.post("/e/mock/p/u3/accuse", data={"question": 5, "suspect": "u1"})
    client.post("/e/mock/p/u4/skip")
    host_cmd(client, slug, "to_review")
    for _ in range(4):
        host_cmd(client, slug, "mark", team=2, correct="1")
        host_cmd(client, slug, "mark", team=1, correct="0")
        host_cmd(client, slug, "review_next")
    host_cmd(client, slug, "next_round")
    assert phase_of(client) == "RECAP"
    tv = client.get("/e/mock/tv").text
    assert "Разбор вопросов" in tv and "Шпион" not in tv
    host_cmd(client, slug, "recap_next")
    tv = client.get("/e/mock/tv").text
    assert "Эталон" in tv and "Шпион" not in tv  # шаг 1: вопрос и результат
    host_cmd(client, slug, "recap_next")
    tv = client.get("/e/mock/tv").text
    assert "Шпион" in tv and ("верно" in tv or "неверно" in tv)  # шаг 2: автор и обвинения
    host_cmd(client, slug, "recap_auto", on="1")
    assert "Авто: выкл" in client.get(f"/e/mock/h/{slug}").text
    host_cmd(client, slug, "recap_auto", on="0")
    for _ in range(15):
        host_cmd(client, slug, "recap_next")
    assert "Сводка обвинений" in client.get("/e/mock/tv").text  # последний шаг — сводка
    assert "Эталон" not in client.get("/e/mock/tv").text
    host_cmd(client, slug, "recap_next")
    assert phase_of(client) == "TOTALS"
    tv = client.get("/e/mock/tv").text
    assert "Победитель" in tv and "Итоги" in tv
    # шаги разбора в сумме дают итоговую таблицу (проверяем через БД и scoring)
    from app.game import Game

    g = Game.load(db, config.settings.events_dir, "mock")
    s = g.scores()
    idx = {p.login: i for i, p in enumerate(g.active_players(), start=1) if p.team is not None}
    # на ТВ итоги транспонированы: игроки — столбцы, показатели — строки
    header = tv.split("<tr><th>Игрок</th>", 1)[1].split("</tr>", 1)[0]
    columns = re.findall(r"<th>(\w+)<small>", header)
    assert set(columns) == set(idx), columns

    def metric(label: str) -> list[int]:
        row = tv.split(f"<th>{label}</th>", 1)[1].split("</tr>", 1)[0]  # tr class="total" у «Суммы»
        return [int(x) for x in re.findall(r"<td[^>]*>(?:<b>)?(-?\d+)", row)]

    team_row, personal_row, acc_row, total_row = (
        metric("Командные"),
        metric("Личные"),
        metric("Обвинения"),
        metric("Сумма"),
    )
    for col, login in enumerate(columns):
        i = idx[login]
        player = g.player(login)
        assert player is not None and player.team is not None, login
        assert (team_row[col], personal_row[col], acc_row[col], total_row[col]) == (
            s.team_total[player.team],
            s.personal[i],
            s.accusation[i],
            s.total[i],
        ), login
    # u3 обвинил u1 по вопросу №5: +3, если автор u1, иначе −1
    q5, q_accused = g.data.by_num(5), g.data.by_num(q_num)
    assert q5 is not None and q_accused is not None
    expected = 3 if q5.author == "u1" else -1
    assert s.accusation[idx["u3"]] == expected + (-2 if q_accused.author == "u3" else 0)
    # сброс и удаление
    host_cmd(client, slug, "reset")
    assert phase_of(client) == "SETUP" and "qr/host.svg" in client.get("/e/mock/tv").text
    assert (
        client.post(
            "/admin/events/mock/delete",
            data={"_csrf": csrf(client), "confirm_id": "mock"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert db.get_event("mock") is None


def test_qr_is_standalone_svg_with_xmlns(world):
    """QR отдаётся как SVG-файл с xmlns — иначе <img src=…svg> его не рисует."""
    client, slug, db = world
    for kind in ("join", "host"):
        r = client.get(f"/e/mock/qr/{kind}.svg")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert 'xmlns="http://www.w3.org/2000/svg"' in r.text, kind


def test_regenerate_host_slug_invalidates_old_link(world):
    client, slug, db = world
    html = host_cmd(client, slug, "regen_slug")
    assert html and "Перевыпустить" in html
    assert client.get(f"/e/mock/h/{slug}").status_code == 403
    new_slug = db.get_event("mock")["host_slug"]
    assert client.get(f"/e/mock/h/{new_slug}").status_code == 200
    assert client.post(f"/e/mock/h/{slug}/cmd/start_game").status_code == 403


def test_admin_create_event_from_folder(world):
    client, slug, db = world
    events = config.settings.events_dir
    (events / "ny").mkdir()
    (events / "ny" / "questions.json").write_text("{bad json")
    r = client.post(
        "/admin/create",
        data={"id": "ny", "name": "Новый год", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303 and db.get_event("ny") is None  # битый JSON — ошибка
    page = client.get("/admin").text
    assert "ny" not in page
    r = client.post(
        "/admin/create", data={"id": "nope", "_csrf": csrf(client)}, follow_redirects=False
    )
    assert r.status_code == 303 and db.get_event("nope") is None


def test_answer_grace_after_deadline_over_http(world):
    """Запрос автоотправки приходит после дедлайна: в пределах 2 с ответ принят, позже — нет."""
    client, slug, db = world
    for i in range(1, 5):
        client.post("/e/mock/join", data={"login": f"u{i}"}, follow_redirects=False)
    host_cmd(client, slug, "start_game")
    host_cmd(client, slug, "start_round")
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    db.save_game("mock", **{**row, "phase": "Q_ANSWER", "deadline_ts": time.time() - 1.0})
    r = client.post("/e/mock/p/u1/answer", data={"text": "перед самой сиреной"})
    assert r.status_code == 200 and "Сохранено" in r.text, r.text
    assert phase_of(client) == "Q_ANSWER"  # фаза визуально прежняя, таймер показывает 0
    db.save_game("mock", **{**row, "phase": "Q_ANSWER", "deadline_ts": time.time() - 2.5})
    r = client.post("/e/mock/p/u1/answer", data={"text": "поздно"})
    assert "сейчас нельзя" in r.text and phase_of(client) == "Q_WAIT"


def test_reset_bumps_version_so_pollers_refresh(world):
    """Клиент, опрашивающий со старой версией, после сброса получает новое состояние, а не 304."""
    client, slug, db = world
    host_cmd(client, slug, "start_game")
    old = db.load_game("mock")["version"]
    host_cmd(client, slug, "reset")
    new = db.load_game("mock")["version"]
    assert new > old
    assert client.get(f"/e/mock/tv/frag?v={old}").status_code == 200
    assert phase_of(client) == "SETUP"
    assert client.get(f"/e/mock/tv/frag?v={new}").status_code == 304


def test_sqlite_is_not_used_from_two_threads_at_once(world):
    """Команды идут через threadpool, а QR/админка — в event loop: без общего LOCK sqlite отдаёт
    InterfaceError («bad parameter or other API misuse») — ловилось флейком e2e на /qr/host.svg."""
    import threading

    client, slug, db = world
    failures: list[tuple[str, int]] = []

    def getter():
        for _ in range(60):
            r = client.get("/e/mock/qr/host.svg")
            if r.status_code != 200:
                failures.append(("qr", r.status_code))
                return
        r = client.get("/admin")
        if r.status_code != 200:
            failures.append(("admin", r.status_code))

    def commander():
        for _ in range(60):
            r = client.post(f"/e/mock/h/{slug}/cmd/hide_qr")
            if r.status_code != 200:
                failures.append(("cmd", r.status_code))
                return

    threads = [threading.Thread(target=getter) for _ in range(3)]
    threads += [threading.Thread(target=commander) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not failures, failures


def test_state_snapshot_written_after_commands_and_served(world):
    """Снимок состояния пишется после команд, обвинений и tick; отдаётся под ссылкой ведущего."""
    import json

    client, slug, db = world
    from app.snapshot import snapshot_path

    assert client.get(f"/e/mock/h/{slug}/fallback/state.json").status_code == 404  # ещё нет
    for i in range(1, 5):
        client.post("/e/mock/join", data={"login": f"u{i}"}, follow_redirects=False)
    host_cmd(client, slug, "start_game")
    path = snapshot_path(config.settings, "mock")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["phase"] == "READY" and [p["login"] for p in data["players"]] == [
        "u1",
        "u2",
        "u3",
        "u4",
    ]
    host_cmd(client, slug, "start_round")
    client.post(
        "/e/mock/p/u1/accuse", data={"question": 1, "suspect": "u3"}
    )  # не MOLE — не пишется заново
    expire_timer()
    phase_of(client)  # tick при запросе -> Q_WAIT, снимок обновился
    assert json.loads(path.read_text(encoding="utf-8"))["phase"] == "Q_WAIT"
    host_cmd(client, slug, "next")
    for _ in range(2):
        host_cmd(client, slug, "skip_question")
        host_cmd(client, slug, "next")
    host_cmd(client, slug, "skip_question")
    host_cmd(client, slug, "next")
    assert phase_of(client) == "MOLE"
    r = client.post("/e/mock/p/u1/accuse", data={"question": 1, "suspect": "u3"})
    assert "Принято" in r.text
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["slips"] == {"1|u1": {"q": 1, "suspect": "u3"}}
    client.post("/e/mock/p/u2/skip")
    assert json.loads(path.read_text(encoding="utf-8"))["slips"]["1|u2"] == {"skip": True}
    r = client.get(f"/e/mock/h/{slug}/fallback/state.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert json.loads(r.text)["event_id"] == "mock"
    assert client.get("/e/mock/h/wrong/fallback/state.json").status_code == 403
    host = client.get(f"/e/mock/h/{slug}").text
    assert "Файл состояния (JSON)" in host


def test_totals_csv_matches_totals_view(world):
    """totals.csv: UTF-8 с BOM, «;», колонки как в таблице итогов, без лишних данных."""
    import csv
    import io

    from app.game import Game
    from app.render import _totals_view

    client, slug, db = world
    for i in range(1, 5):
        client.post("/e/mock/join", data={"login": f"u{i}"}, follow_redirects=False)
    host_cmd(client, slug, "start_game")
    host_cmd(client, slug, "start_round")
    client.post("/e/mock/p/u1/answer", data={"text": "А"})
    host_cmd(client, slug, "skip_question")
    host_cmd(client, slug, "next")
    for _ in range(3):
        host_cmd(client, slug, "skip_question")
        host_cmd(client, slug, "next")
    host_cmd(client, slug, "to_review")
    host_cmd(client, slug, "mark", team=1, correct="1")
    host_cmd(client, slug, "mark", team=2, correct="0")
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    db.save_game("mock", **{**row, "phase": "TOTALS"})
    r = client.get(f"/e/mock/h/{slug}/totals.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv") and "utf-8" in r.headers["content-type"]
    assert r.headers["content-disposition"].endswith('.csv"')
    text = r.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert rows[0] == ["Игрок", "Команда", "Командные", "Личные", "Обвинения", "Сумма"]
    g = Game.load(db, config.settings.events_dir, "mock")
    expected = _totals_view(g)["rows"]
    assert len(rows) - 1 == len(expected) == 4
    for got, want in zip(rows[1:], expected, strict=True):
        assert got == [
            want["login"],
            want["team_name"],
            str(want["team_points"]),
            str(want["personal"]),
            str(want["accusation"]),
            str(want["total"]),
        ]
    assert "3600" not in text and "u1-1" not in text  # ни ответов, ни id вопросов
    assert client.get("/e/mock/h/wrong/totals.csv").status_code == 403
    assert "Скачать итоги (CSV)" in client.get(f"/e/mock/h/{slug}").text
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    db.save_game("mock", **{**row, "phase": "READY"})
    assert client.get(f"/e/mock/h/{slug}/totals.csv").status_code == 409
    assert "Скачать итоги (CSV)" not in client.get(f"/e/mock/h/{slug}").text
