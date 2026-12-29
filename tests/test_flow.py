"""Сквозной HTTP-сценарий в accounts-режиме: вход, команды, раунды, итоги, резервный комплект."""

import re
import time

import pytest
from fastapi.testclient import TestClient

from app import config
from app import game as G
from app.config import Settings
from app.main import app

SECRET_ANSWERS = ("3600", "Меркурий", "Оттава", "Кленовый лист", "нитроген")


def login(client, username="admin", password="secret"):
    page = client.get("/")
    assert page.status_code == 200, page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": username, "password": password, "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def csrf(client):
    page = client.get("/admin")
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


def login_user(client, login_name, password="1234"):
    page = client.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": login_name, "password": password, "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def session_csrf(client, path="/e/mock/host"):
    """CSRF из страницы: по умолчанию пульт (ведущий), для игроков передавайте /e/mock/play."""
    page = client.get(path)
    assert page.status_code == 200, page.text
    return re.findall(r'name="csrf-token" content="([^"]+)"', page.text)[0]


def csrf_header(client, path="/e/mock/host"):
    return {"X-CSRF-Token": session_csrf(client, path)}


def user_client(login_name):
    client = TestClient(app)
    login_user(client, login_name)
    return client


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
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
        assert r.status_code in (200, 303), r.text
        # одна сессия — одна роль: client — только админ (ведущий по умолчанию);
        # игроки — отдельные клиенты
        yield client, app.state.db


PLAY = "/e/mock/play"


def host_cmd(client, cmd, **data):
    r = client.post(f"/e/mock/host/cmd/{cmd}", data=data, headers=csrf_header(client))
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


def expire_timer():
    db = app.state.db
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    row["deadline_ts"] = time.time() - 100
    db.save_game("mock", **row)


def play_question(client):
    r = client.post("/e/mock/play/answer", data={"text": "ответ"}, headers=csrf_header(client))
    assert r.status_code == 200, r.text
    host_cmd(client, "skip_question")
    assert phase_of(client) == "Q_WAIT"


def test_admin_requires_login_for_browser_and_htmx(world):
    client, db = world
    client.post("/logout", data={"_csrf": csrf(client)}, follow_redirects=False)
    for path in ("/admin", "/admin/events/mock", "/admin/events/mock/fallback/game.html"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/?next={path}", path
    r = client.get("/admin", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["HX-Redirect"] == "/?next=/admin"


def test_admin_post_requires_csrf(world):
    client, db = world
    assert client.post("/admin/mock", data={"id": "x"}).status_code == 403


def test_admin_login_rate_limit(world):
    client, db = world
    client.post("/logout", data={"_csrf": csrf(client)}, follow_redirects=False)
    ip = "203.0.113.9"
    page = client.get("/", headers={"X-Forwarded-For": ip})
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    for _ in range(10):
        r = client.post(
            "/login",
            data={"login": "admin", "password": "wrong", "_csrf": token, "next": "/admin"},
            headers={"X-Forwarded-For": ip},
            follow_redirects=False,
        )
        assert r.status_code == 401
    r = client.post(
        "/login",
        data={"login": "admin", "password": "wrong", "_csrf": token, "next": "/admin"},
        headers={"X-Forwarded-For": ip},
        follow_redirects=False,
    )
    assert r.status_code == 429


def test_admin_settings_and_rules(world):
    client, db = world
    seed_before = db.get_event("mock")["seed"]
    r = client.post(
        "/admin/events/mock/settings",
        data={"name": "Новое название", "min_round_size": "2", "_csrf": csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    ev = db.get_event("mock")
    assert (
        ev["name"] == "Новое название" and ev["min_round_size"] == 2 and ev["seed"] == seed_before
    )
    page = client.get("/admin/events/mock?tab=settings")
    assert "Правила" in page.text


def test_admin_event_shows_round_metadata(world):
    client, db = world
    page = client.get("/admin/events/mock")
    assert page.status_code == 200
    assert "Вопросы" in page.text
    assert "Обзор" in page.text and "Участники" in page.text


def test_admin_preview_is_hidden_until_unlocked(world, monkeypatch):
    client, db = world
    page = client.get("/admin/events/mock/questions-preview")
    assert "Какой город" not in page.text
    r = client.post(
        "/admin/events/mock/preview/unlock", data={"_csrf": csrf(client)}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "Какой город" in client.get("/admin/events/mock/questions-preview").text
    real = time.time
    monkeypatch.setattr("app.main.time.time", lambda: real() + 601)
    assert "Какой город" not in client.get("/admin/events/mock/questions-preview").text
    monkeypatch.undo()
    client.post(
        "/admin/events/mock/preview/hide", data={"_csrf": csrf(client)}, follow_redirects=False
    )
    assert "Какой город" not in client.get("/admin/events/mock/questions-preview").text


def test_admin_disabled_returns_503(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
    )
    monkeypatch.setattr(config, "settings", settings)
    from app.main import create_app

    with TestClient(create_app()) as client:
        r = client.get("/admin", headers={"Accept": "text/html"})
        assert r.status_code == 503 and "ADMIN_USERNAME" in r.text
        r = client.get("/", headers={"Accept": "text/html"})
        assert r.status_code == 200 and "Вход участника" in r.text  # вход работает и без админа


def test_non_ascii_wrong_login_is_safe(world):
    client, db = world
    token = csrf(client)
    r = client.post(
        "/login",
        data={"login": "Админ", "password": "Пароль", "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 401


def test_full_mock_game_over_http(world):
    client, db = world
    u1 = user_client("u1")
    u2 = user_client("u2")
    assert client.get("/e/mock/host").status_code == 200
    tv = client.get("/e/mock/tv")
    assert tv.status_code == 200 and "Игроки" in tv.text
    assert "qr/host.svg" not in tv.text and "qr/join.svg" in tv.text
    assert "idiomorph-ext.min.js" in tv.text and '<script src="http' not in tv.text
    assert_no_secrets(tv.text)
    host_cmd(client, "set_team_name", team=1, name="Синие")
    host_cmd(client, "set_team_name", team=2, name="Красные")
    host_cmd(client, "start_game")
    assert phase_of(client) == "READY"
    host_cmd(client, "start_round")
    assert phase_of(client) == "Q_DISCUSS"
    for c in (u1, u2):
        r = c.post("/e/mock/play/answer", data={"text": "ответ"}, headers=csrf_header(c, PLAY))
        assert r.status_code == 200, r.text
    host_cmd(client, "skip_question")
    assert phase_of(client) == "Q_WAIT"
    host_cmd(client, "next")
    for _ in range(3):
        host_cmd(client, "skip_question")
        host_cmd(client, "next")
    assert phase_of(client) == "MOLE"
    p = u1.get("/e/mock/play").text
    q_m = re.search(r'name="question"[^>]*><option value="(\d+)"', p)
    assert q_m is not None
    r = u1.post(
        "/e/mock/play/accuse",
        data={"question": q_m.group(1), "suspect": "u3"},
        headers=csrf_header(u1, PLAY),
    )
    assert "Принято" in r.text, r.text
    u2.post("/e/mock/play/skip", headers=csrf_header(u2, PLAY))
    host_cmd(client, "to_review")
    assert phase_of(client) == "REVIEW"
    for _ in range(4):
        host_cmd(client, "mark", team=1, correct="1")
        host_cmd(client, "mark", team=2, correct="0")
        host_cmd(client, "review_next")
    assert phase_of(client) == "SCORES"
    host_cmd(client, "next_round")
    assert phase_of(client) == "READY"
    host_cmd(client, "start_round")
    for _ in range(4):
        host_cmd(client, "skip_question")
        host_cmd(client, "next")
    host_cmd(client, "to_review")
    for _ in range(4):
        host_cmd(client, "mark", team=1, correct="1")
        host_cmd(client, "mark", team=2, correct="0")
        host_cmd(client, "review_next")
    host_cmd(client, "next_round")
    assert phase_of(client) == "RECAP"
    for _ in range(30):
        if phase_of(client) == "TOTALS":
            break
        host_cmd(client, "recap_next")
    assert phase_of(client) == "TOTALS"
    assert "Победитель" in client.get("/e/mock/tv").text
    r = client.get("/e/mock/host/totals.csv")
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
    host_cmd(client, "reset")
    assert phase_of(client) == "SETUP"
    r = client.post(
        "/admin/events/mock/delete",
        data={"_csrf": csrf(client), "confirm_id": "mock"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and db.get_event("mock") is None


def test_qr_is_standalone_svg_with_xmlns(world):
    client, db = world
    r = client.get("/e/mock/qr/join.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert 'xmlns="http://www.w3.org/2000/svg"' in r.text


def test_answer_grace_after_deadline_over_http(world):
    client, db = world
    host_cmd(client, "start_game")
    host_cmd(client, "start_round")
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    db.save_game("mock", **{**row, "phase": "Q_ANSWER", "deadline_ts": time.time() - 1.0})
    u1 = user_client("u1")
    r = u1.post(
        "/e/mock/play/answer",
        data={"text": "перед сиреной"},
        headers=csrf_header(u1, PLAY),
    )
    assert r.status_code == 200 and "Сохранено" in r.text, r.text
    assert phase_of(client) == "Q_ANSWER"
    db.save_game("mock", **{**row, "phase": "Q_ANSWER", "deadline_ts": time.time() - 2.5})
    r = u1.post("/e/mock/play/answer", data={"text": "поздно"}, headers=csrf_header(u1, PLAY))
    assert "сейчас нельзя" in r.text and phase_of(client) == "Q_WAIT"


def test_reset_bumps_version_so_pollers_refresh(world):
    client, db = world
    host_cmd(client, "start_game")
    old = db.load_game("mock")["version"]
    host_cmd(client, "reset")
    new = db.load_game("mock")["version"]
    assert new > old
    assert client.get(f"/e/mock/tv/frag?v={old}").status_code == 200
    assert phase_of(client) == "SETUP"
    assert client.get(f"/e/mock/tv/frag?v={new}").status_code == 304


def test_sqlite_is_not_used_from_two_threads_at_once(world):
    import threading

    client, db = world
    token = session_csrf(client, "/e/mock/host")
    failures: list[tuple[str, int]] = []

    def getter():
        for _ in range(60):
            r = client.get("/e/mock/qr/join.svg")
            if r.status_code != 200:
                failures.append(("qr", r.status_code))
                return
        if client.get("/admin").status_code != 200:
            failures.append(("admin", 500))

    def commander():
        for _ in range(60):
            r = client.post("/e/mock/host/cmd/draw_teams", data={}, headers={"X-CSRF-Token": token})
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
    import json

    from app.snapshot import snapshot_path

    client, db = world
    assert client.get("/e/mock/host/fallback/state.json").status_code == 404
    host_cmd(client, "start_game")
    path = snapshot_path(config.settings, "mock")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["phase"] == "READY"
    host_cmd(client, "start_round")
    expire_timer()
    phase_of(client)
    assert json.loads(path.read_text(encoding="utf-8"))["phase"] == "Q_WAIT"
    host_cmd(client, "next")
    for _ in range(2):
        host_cmd(client, "skip_question")
        host_cmd(client, "next")
    host_cmd(client, "skip_question")
    host_cmd(client, "next")
    assert phase_of(client) == "MOLE"
    u1 = user_client("u1")
    r = u1.post(
        "/e/mock/play/accuse",
        data={"question": 1, "suspect": "u3"},
        headers=csrf_header(u1, PLAY),
    )
    assert "Принято" in r.text
    assert json.loads(path.read_text(encoding="utf-8"))["slips"] == {
        "1|u1": {"q": 1, "suspect": "u3"}
    }
    r = client.get("/e/mock/host/fallback/state.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert json.loads(r.text)["event_id"] == "mock"


def test_totals_csv_matches_totals_view(world):
    import csv
    import io

    from app.game import Game
    from app.render import _totals_view

    client, db = world
    host_cmd(client, "start_game")
    row = {k: v for k, v in dict(db.load_game("mock")).items() if k != "event_id"}
    db.save_game("mock", **{**row, "phase": "TOTALS"})
    r = client.get("/e/mock/host/totals.csv")
    assert r.status_code == 200
    text = r.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    g = Game.load(db, config.settings.events_dir, "mock")
    expected = _totals_view(g)["rows"]
    assert len(rows) - 1 == len(expected)
    for got, want in zip(rows[1:], expected, strict=True):
        assert got[0] == want["login"] and got[-1] == str(want["total"])


def test_frag_fast_path_304_without_game_load(world, monkeypatch):
    client, db = world
    host_cmd(client, "start_game")
    version = db.load_game("mock")["version"]
    calls = {"n": 0}
    orig = G.Game.load

    def counting_load(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(G.Game, "load", counting_load)
    assert client.get(f"/e/mock/tv/frag?v={version}").status_code == 304
    assert calls["n"] == 0


def test_frag_slow_path_on_version_change_or_deadline(world):
    client, db = world
    host_cmd(client, "start_game")
    old_version = db.load_game("mock")["version"]
    assert client.get(f"/e/mock/tv/frag?v={old_version + 1}").status_code == 200
    host_cmd(client, "start_round")
    version = db.load_game("mock")["version"]
    assert client.get(f"/e/mock/tv/frag?v={version}").status_code == 304
    expire_timer()
    r = client.get(f"/e/mock/tv/frag?v={version}")
    assert r.status_code == 200 and 'data-phase="Q_WAIT"' in r.text


def test_deleted_old_routes_are_gone(world):
    client, db = world
    assert client.get("/e/mock/h/some-slug").status_code == 404
    assert client.get("/e/mock/p/u1").status_code == 404
    assert client.post("/e/mock/join", data={"login": "u1"}).status_code == 405
    assert client.get("/e/mock/qr/host.svg").status_code == 404
    assert client.post("/admin/events/mock/regen-slug", data={}).status_code == 404


def test_phase_labels():
    from app.render import phase_label

    assert phase_label("SETUP") == "Подготовка"
    assert phase_label("Q_DISCUSS") == "Обсуждение"
    assert phase_label("TOTALS") == "Итоги"


def test_admin_members_page_has_no_nested_forms(world):
    from html.parser import HTMLParser

    client, db = world
    page = client.get("/admin/events/mock?tab=members")
    assert page.status_code == 200

    class Checker(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = 0
            self.nested = False

        def handle_starttag(self, tag, attrs):
            if tag == "form":
                if self.stack:
                    self.nested = True
                self.stack += 1

        def handle_endtag(self, tag):
            if tag == "form" and self.stack:
                self.stack -= 1

    checker = Checker()
    checker.feed(page.text)
    assert not checker.nested


def test_host_who_plays_accuses_from_panel(world):
    """Ведущий-игрок выбирает крота на пульте: статус-фрагмент в блок, жетон списывается."""
    from app.game import Game

    client, db = world
    client.post("/admin/events/mock/members/add-me", data={"_csrf": csrf(client)})
    client.post(
        "/admin/events/mock/members/login-as-me",
        data={"_csrf": csrf(client)},
        follow_redirects=False,
    )
    host_cmd(client, "assign_team", login="admin", team=1)
    host_cmd(client, "start_game")
    host_cmd(client, "start_round")
    for _ in range(4):
        host_cmd(client, "skip_question")
        cmd_html = host_cmd(client, "next")  # ответ команды «К выбору крота» — без перезагрузки
    assert phase_of(client) == "MOLE"
    assert 'id="host-mole"' in cmd_html and 'name="suspect"' in cmd_html
    frag_html = client.get("/e/mock/host/frag?v=-1").text
    assert 'id="host-mole"' in frag_html and 'name="suspect"' in frag_html
    assert "Вы не играете" not in cmd_html and "Вы не играете" not in frag_html
    page = client.get("/e/mock/host").text
    assert "Ваш выбор крота" in page and "Вы не играете" not in page
    form = page.split('id="host-mole"', 1)[1].split("</section>", 1)[0]
    assert 'hx-post="/e/mock/play/accuse"' in form and 'name="status"' in form
    assert 'hx-target="#mole-status"' in form and 'hx-swap="innerHTML"' in form
    suspects = form.split('name="suspect"', 1)[1].split("</select>", 1)[0]
    assert "u3" in suspects and "u2" not in suspects
    before = Game.load(db, config.settings.events_dir, "mock").mole_counts()[0]
    token = session_csrf(client, "/e/mock/host")
    r = client.post(
        "/e/mock/play/accuse",
        data={"question": 1, "suspect": "u3", "status": "1"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200 and "Принято" in r.text, r.text
    assert 'id="app"' not in r.text  # не весь пульт, а маленький фрагмент
    g = Game.load(db, config.settings.events_dir, "mock")
    assert g.mole_counts()[0] == before + 1 and g.token_left("admin") == 0
    frag = client.get("/e/mock/host/frag?v=-1").text
    assert "Принято" in frag and 'name="suspect"' not in frag


def test_host_who_does_not_play_sees_hint(world):
    client, db = world
    host_cmd(client, "start_game")
    host_cmd(client, "start_round")
    for _ in range(4):
        host_cmd(client, "skip_question")
        cmd_html = host_cmd(client, "next")
    assert "Вы не играете" in cmd_html and "Ваш выбор крота" not in cmd_html
    page = client.get("/e/mock/host").text
    assert "Вы не играете" in page and "Ваш выбор крота" not in page
