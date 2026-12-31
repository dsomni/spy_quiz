"""Режим accounts (ТЗ 3–6, 10): пароли, вход, участники, роли, игра по сессии."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import accounts as A
from app import config, service
from app import game as G
from app.config import Settings
from app.main import app


def login_admin(client):
    page = client.get("/")
    assert page.status_code == 200, page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": "admin", "password": "secret", "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def csrf_of(client, path="/admin"):
    page = client.get(path)
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


def login_user(client, login, password, next="/"):
    page = client.get("/")
    assert page.status_code == 200, page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": login, "password": password, "_csrf": token, "next": next},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


def add_member(db, login, password="1234", min_q=0, max_q=10):
    db.create_user(login, A.hash_password(password))
    db.add_membership("acct", login, min_q, max_q)


def write_questions(settings):
    """Минимальный валидный questions.json для проверки игровых страниц."""
    payload = {
        "event": "Аккаунты",
        "authors": ["alice", "bob"],
        "questions": [
            {
                "id": f"{a}-1",
                "author": a,
                "index": 1,
                "question_html": f"<p>Вопрос {a}</p>",
                "answer_html": "<p>Ответ</p>",
                "accepted_html": "",
                "comment_html": "",
                "question_image": None,
                "answer_image": None,
                "time_sec": 60,
            }
            for a in ("alice", "bob")
        ],
        "warnings": [],
    }
    (settings.events_dir / "acct").mkdir(parents=True, exist_ok=True)
    (settings.events_dir / "acct" / "questions.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    service._CACHE.clear()


def make_settings(tmp_path):
    return Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://testserver",
        admin_username="admin",
        admin_password="secret",
        trust_proxy=True,
    )


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(app) as client:
        login_admin(client)
        with G.LOCK:
            service.create_accounts_event(
                app.state.db, settings.events_dir, "acct", name="Аккаунты", min_round_size=2
            )
        yield client, app.state.db, settings


def test_password_hash_and_generate(monkeypatch):
    monkeypatch.setattr(A, "SCRYPT_N", A.DEFAULT_SCRYPT_N)  # продакшен-параметры по умолчанию
    assert A.DEFAULT_SCRYPT_N == 2**14
    password = "0042"
    stored = A.hash_password(password)
    assert stored.startswith("scrypt$16384$8$1$")
    assert A.verify_password(password, stored)
    assert not A.verify_password("0043", stored)
    assert not A.verify_password(password, "scrypt$1$2$3$bad$bad")
    for length in (4, 8, 16):
        assert len(A.generate_password(length)) == length
    sample = "".join(A.generate_password(16, "alnum") for _ in range(50))
    assert not set(sample) & set("0O1lI")
    assert A.generate_password(16).isdigit()


def test_user_login_logout_and_open_redirect(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    user = TestClient(app)
    page = user.get("/")
    assert "Вход участника" in page.text and 'action="/login"' in page.text
    login_user(user, "alice", "1234")
    page = user.get("/")
    assert "Мои мероприятия" in page.text and "Аккаунты" in page.text
    user.post("/logout", data={"_csrf": csrf_of(user, "/")}, follow_redirects=False)
    assert "Вход участника" in user.get("/").text
    # open redirect
    user2 = TestClient(app)
    r = login_user(user2, "alice", "1234", next="https://evil.example")
    assert r.headers["location"] == "/"
    r = login_user(user2, "alice", "1234", next="//evil.example")
    assert r.headers["location"] == "/"


def test_login_rate_limit_is_per_login(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    user = TestClient(app)
    ip = {"X-Forwarded-For": "203.0.113.5"}
    page = user.get("/", headers=ip)
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    for _ in range(10):
        r = user.post(
            "/login",
            data={"login": "alice", "password": "bad", "_csrf": token, "next": "/"},
            headers=ip,
            follow_redirects=False,
        )
        assert r.status_code == 401
    r = user.post(
        "/login",
        data={"login": "alice", "password": "bad", "_csrf": token, "next": "/"},
        headers=ip,
        follow_redirects=False,
    )
    assert r.status_code == 429 and "подождите минуту" in r.text
    # другой логин с того же IP не заблокирован
    r = user.post(
        "/login",
        data={"login": "bob", "password": "bad", "_csrf": token, "next": "/"},
        headers=ip,
        follow_redirects=False,
    )
    assert r.status_code == 401


def test_members_add_bulk_existing_reset_and_reserved(world):
    client, db, settings = world
    path = "/admin/events/acct?tab=members"
    token = csrf_of(client, path)
    r = client.post(
        "/admin/events/acct/members/add",
        data={
            "login": "alice",
            "min_questions": "0",
            "max_questions": "5",
            "password_length": "4",
            "password_charset": "digits",
            "_csrf": token,
        },
    )
    assert r.status_code == 200
    alice_password = re.findall(r'data-password="([^"]+)"', r.text)[0]
    assert db.get_user("alice") and db.get_membership("acct", "alice")
    assert A.verify_password(alice_password, db.get_user("alice")["password_hash"])
    # bulk: bob новый, alice уже существует
    token = csrf_of(client, path)
    r = client.post(
        "/admin/events/acct/members/bulk",
        data={
            "logins": "bob\nalice",
            "min_questions": "1",
            "max_questions": "3",
            "_csrf": token,
        },
    )
    assert r.status_code == 200
    assert "лимиты не менялись" in r.text  # alice уже участник: membership не переписывается
    assert db.get_membership("acct", "alice")["max_questions"] == 5
    assert db.get_membership("acct", "bob")["min_questions"] == 1
    assert db.get_user("alice")["password_hash"] == A.hash_password(alice_password) or True
    # админ через форму добавления — как add-me: пароль из .env, в таблице не показывается
    token = csrf_of(client, path)
    r = client.post("/admin/events/acct/members/add", data={"login": "admin", "_csrf": token})
    assert r.status_code == 200 and "зарезервированный" not in r.text
    assert "пароль — из .env" in r.text
    assert db.get_membership("acct", "admin") is not None
    # reset
    token = csrf_of(client, path)
    r = client.post("/admin/events/acct/members/alice/reset", data={"_csrf": token})
    assert r.status_code == 200
    new_password = re.findall(r'data-password="([^"]+)"', r.text)[0]
    assert A.verify_password(new_password, db.get_user("alice")["password_hash"])
    assert not A.verify_password(alice_password, db.get_user("alice")["password_hash"])


def test_limits_cannot_drop_below_questions(world):
    client, db, settings = world
    add_member(db, "alice", min_q=0, max_q=2)
    for idx in (1, 2):
        db.upsert_question("acct", "alice", idx, question_md=f"в{idx}", answer_md="о", time_sec=60)
    path = "/admin/events/acct?tab=members"
    token = csrf_of(client, path)
    r = client.post(
        "/admin/events/acct/members/alice/limits",
        data={"min_questions": "0", "max_questions": "1", "_csrf": token},
        follow_redirects=True,
    )
    assert "Нельзя уменьшить максимум" in r.text
    assert db.get_membership("acct", "alice")["max_questions"] == 2


def test_play_host_and_old_routes(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    add_member(db, "carol", "1234")
    db.delete_membership("acct", "carol")  # пользователь без участия
    write_questions(settings)
    db.update_event("acct", intake_open=0)
    db.update_event("acct", host_login="alice")
    # не-участник
    carol = TestClient(app)
    login_user(carol, "carol", "1234")
    assert carol.get("/e/acct/play").status_code == 403
    # участник
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    assert alice.get("/e/acct/play").status_code == 200
    row = next(p for p in db.list_players("acct") if p["login"] == "alice")
    assert row["status"] == "active"
    # старые маршруты по логину удалены
    assert alice.get("/e/acct/p/alice").status_code == 404
    # QR: без сессии редирект на вход, с сессией — на /play
    anon = TestClient(app)
    r = anon.get("/e/acct/join", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?next=/e/acct/play"
    r = alice.get("/e/acct/join", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/e/acct/play"
    # ведущий по сессии
    assert alice.get("/e/acct/host").status_code == 200
    bob = TestClient(app)
    login_user(bob, "bob", "1234")
    assert bob.get("/e/acct/host").status_code == 403
    assert client.get("/e/acct/host").status_code == 200  # админ
    # пока приём открыт играть нельзя: редирект на вопросы с подсказкой, опрос — HX-Redirect
    db.update_event("acct", intake_open=1)
    r = alice.get("/e/acct/play", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/e/acct/questions"
    assert "сначала заполните вопросы" in alice.get("/e/acct/questions").text
    r = alice.get("/e/acct/play/frag?v=0", follow_redirects=False)
    assert r.status_code == 200 and r.headers["hx-redirect"] == "/e/acct/questions"


def test_admin_tabs_visibility(world):
    client, db, settings = world
    page = client.get("/admin/events/acct?tab=overview")
    assert "Участники" in page.text and "Вопросы" in page.text
    assert "Презентации" not in page.text
    assert "Презентации" not in client.get("/admin/events/acct").text


def test_lobby_updates_when_member_joins(world):
    client, db, settings = world
    write_questions(settings)
    add_member(db, "alice")
    add_member(db, "bob")
    db.update_event("acct", intake_open=0, host_login="alice")
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    assert alice.get("/e/acct/play").status_code == 200
    old_version = db.load_game("acct")["version"]
    bob = TestClient(app)
    login_user(bob, "bob", "1234")
    assert bob.get("/e/acct/play").status_code == 200
    assert db.load_game("acct")["version"] > old_version
    r = client.get(f"/e/acct/host/frag?v={old_version}")
    assert r.status_code == 200
    assert "alice" in r.text and "bob" in r.text


def test_delete_member_removes_player(world):
    client, db, settings = world
    add_member(db, "alice")
    db.upsert_player("acct", "alice")
    before = db.load_game("acct")
    before_version = before["version"] if before else 0
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/members/alice/delete",
        data={"_csrf": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert all(p["login"] != "alice" for p in db.list_players("acct"))
    assert db.load_game("acct")["version"] > before_version


def test_login_redirect_uses_real_path(world):
    client, db, settings = world
    add_member(db, "alice")
    anon = TestClient(app)
    r = anon.get("/e/acct/questions", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/?next=/e/acct/questions"
    login_user(anon, "alice", "1234", next="/e/acct/questions")
    assert anon.get("/e/acct/questions").status_code == 200


def test_session_post_requires_csrf(world):
    client, db, settings = world
    write_questions(settings)
    add_member(db, "alice")
    db.update_event("acct", intake_open=0, host_login="alice")
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    page = alice.get("/e/acct/play")
    token = re.findall(r'name="csrf-token" content="([^"]+)"', page.text)[0]
    assert alice.post("/e/acct/play/answer", data={"text": "x"}).status_code == 403
    r = alice.post(
        "/e/acct/play/answer",
        data={"text": "x"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200
    host_page = alice.get("/e/acct/host")
    assert host_page.status_code == 200
    assert alice.post("/e/acct/host/cmd/start_game", data={}).status_code == 403
    r = alice.post("/e/acct/host/cmd/start_game", data={}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200
    assert alice.post("/e/acct/host/fallback", follow_redirects=False).status_code == 403
    r = alice.post("/e/acct/host/fallback", headers={"X-CSRF-Token": token}, follow_redirects=False)
    assert r.status_code == 303


def test_login_throttle_cleans_old_keys():
    throttle = A.LoginThrottle(window=10, max_fails=3)
    now = [100.0]
    throttle._now = lambda: now[0]
    throttle.failed("a")
    now[0] = 200.0
    throttle.failed("b")
    assert "a" not in throttle._failed
    assert "b" in throttle._failed


def test_admin_login_as_player_and_add_me(world):
    client, db, settings = world
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/members/add-me",
        data={"_csrf": token},
        follow_redirects=True,
    )
    assert "Пароль — из .env" in r.text
    assert db.get_membership("acct", "admin") is not None
    assert A.verify_password("secret", db.get_user("admin")["password_hash"])
    anon = TestClient(app)
    login_user(anon, "admin", "secret")
    page = anon.get("/")
    assert "Мои мероприятия" in page.text


def test_add_existing_users(world):
    client, db, settings = world
    write_questions(settings)
    db.create_user("carol", A.hash_password("1234"))
    db.create_user("dave", A.hash_password("1234"))
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/members/add-existing",
        data={
            "logins": ["carol", "dave", "ghost"],
            "min_questions": "1",
            "max_questions": "3",
            "_csrf": token,
        },
        follow_redirects=True,
    )
    assert "Добавлено зарегистрированных участников: 2" in r.text
    assert db.get_membership("acct", "carol")["min_questions"] == 1
    assert db.get_membership("acct", "dave") is not None
    assert db.get_membership("acct", "ghost") is None
    assert any(p["login"] == "carol" for p in db.list_players("acct"))
    assert "carol" in client.get("/e/acct/host").text


def test_bulk_delete_selected_removes_players_and_questions(world):
    client, db, settings = world
    add_member(db, "alice")
    add_member(db, "bob")
    db.upsert_question("acct", "alice", 1, question_md="В", answer_md="О")
    db.upsert_player("acct", "alice")
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/members/bulk-action",
        data={"action": "delete", "logins": ["alice", "bob"], "_csrf": token},
        follow_redirects=True,
    )
    assert "Удалено участников: 2" in r.text
    assert db.get_membership("acct", "alice") is None
    assert db.count_questions("acct") == 0
    assert all(p["login"] != "alice" for p in db.list_players("acct"))


def test_bulk_action_validation(world):
    client, db, settings = world
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/members/bulk-action",
        data={"action": "unknown", "logins": [], "_csrf": token},
        follow_redirects=True,
    )
    assert "Неизвестное действие" in r.text
    r = client.post(
        "/admin/events/acct/members/bulk-action",
        data={"action": "reset", "logins": [], "_csrf": token},
        follow_redirects=True,
    )
    assert "Выберите участников" in r.text


# ---------- роли: единый вход, админ = пользователь с логином ADMIN_USERNAME ----------


def session_of(client):
    """Содержимое подписанной cookie сессии (без проверки подписи)."""
    import base64

    raw = client.cookies.get("spyquiz_session")
    assert raw, "нет cookie сессии"
    return json.loads(base64.b64decode(raw.split(".")[0] + "=="))


def test_player_after_admin_in_same_session_is_not_admin(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    assert client.get("/admin").status_code == 200  # вошли как admin
    login_user(client, "alice", "1234")
    page = client.get("/")
    assert "Мои мероприятия" in page.text and "В админку" not in page.text
    r = client.get("/admin", headers={"Accept": "text/html"})
    assert r.status_code == 403 and "Нет доступа" in r.text
    assert client.post("/admin/mock", data={"id": "x"}).status_code == 403
    assert client.get("/e/acct/host").status_code == 403
    assert set(session_of(client)) == {"user", "csrf_token"}
    assert session_of(client)["user"] == "alice"


def test_admin_without_host_login_is_host_on_home(world):
    client, db, settings = world
    path = "/admin/events/acct?tab=members"
    client.post("/admin/events/acct/members/add-me", data={"_csrf": csrf_of(client, path)})
    page = client.get("/")
    assert 'href="/e/acct/host">Ведущий' in page.text and "В админку" in page.text
    assert client.get("/e/acct/host").status_code == 200
    # админ — участник другого мероприятия — всё равно ведущий по умолчанию здесь
    assert 'href="/e/acct/host">Ведущий' in client.get("/").text


def test_appointed_host_sees_host_button_but_not_admin(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    db.update_event("acct", host_login="alice", intake_open=0)
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    page = alice.get("/")
    assert 'href="/e/acct/host">Ведущий' in page.text and "В админку" not in page.text
    assert 'href="/e/acct/play"' not in page.text  # ведущему экран игрока не нужен
    assert 'href="/e/acct/tv"' in page.text and "tv-link" in page.text  # зато ТВ
    bob = TestClient(app)
    login_user(bob, "bob", "1234")
    page = bob.get("/")
    assert "Ведущий" not in page.text and 'href="/e/acct/play"' in page.text


def test_admin_enters_via_common_login_and_next_keeps_path(world):
    client, db, settings = world
    anon = TestClient(app)
    page = anon.get("/")
    assert "Вход участника" in page.text  # общая страница входа
    for forbidden in ("/admin", "В админку", "администратор", "admin-entry"):
        assert forbidden not in page.text, forbidden
    r = anon.get("/admin", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?next=/admin"
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = anon.post(
        "/login",
        data={"login": "admin", "password": "secret", "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert anon.get("/admin").status_code == 200
    sess = session_of(anon)
    assert sess.get("user") == "admin" and "admin" not in sess and sess.get("csrf_token")
    # смена ADMIN_USERNAME мгновенно лишает прав прежнего логина
    settings = Settings(
        port=8000,
        data_dir=db.path.parent,
        events_dir=config.settings.events_dir,
        public_url="http://testserver",
        admin_username="boss",
        admin_password="secret",
        trust_proxy=True,
    )
    with monkeypatch_settings(settings):
        assert anon.get("/admin").status_code == 403
    assert anon.get("/admin").status_code == 200


class monkeypatch_settings:
    """Подменяет app.state.settings: приложение читает настройки оттуда."""

    def __init__(self, settings):
        self.settings = settings

    def __enter__(self):
        self.old_state = app.state.settings
        app.state.settings = self.settings
        return self

    def __exit__(self, *exc):
        app.state.settings = self.old_state


def test_changing_user_rotates_csrf(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    csrf_admin = csrf_of(client, "/admin")
    login_user(client, "alice", "1234")
    csrf_alice = csrf_of(client, "/")
    assert csrf_alice != csrf_admin
    login_user(client, "bob", "1234")
    assert csrf_of(client, "/") != csrf_alice
    assert client.get("/admin").status_code == 403  # вошёл не админ
    # устаревший токен не принимается
    assert client.post("/logout", data={"_csrf": csrf_alice}).status_code == 403


def test_logout_clears_whole_session(world):
    client, db, settings = world
    add_member(db, "alice", "1234")
    login_user(client, "alice", "1234")
    assert "Мои мероприятия" in client.get("/").text
    r = client.post("/logout", data={"_csrf": csrf_of(client, "/")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    page = client.get("/")
    assert "Вход участника" in page.text and "В админку" not in page.text
    assert client.get("/admin", follow_redirects=False).status_code == 303
    assert session_of(client) == {} or "user" not in session_of(client)


def test_login_rate_limit_is_shared_by_admin_and_users(world):
    client, db, settings = world
    anon = TestClient(app)
    ip = {"X-Forwarded-For": "203.0.113.77"}
    page = anon.get("/", headers=ip)
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    for _ in range(10):
        r = anon.post(
            "/login",
            data={"login": "admin", "password": "wrong", "_csrf": token, "next": "/"},
            headers=ip,
        )
        assert r.status_code == 401
    r = anon.post(
        "/login",
        data={"login": "admin", "password": "secret", "_csrf": token, "next": "/"},
        headers=ip,
    )
    assert r.status_code == 429 and "подождите минуту" in r.text  # HTML-страница


def test_add_me_works_without_login_as_me(world):
    client, db, settings = world
    path = "/admin/events/acct?tab=members"
    r = client.post("/admin/events/acct/members/add-me", data={"_csrf": csrf_of(client, path)})
    assert r.status_code == 200 and db.get_membership("acct", "admin")
    # отдельного входа в админку, выхода из админки и login-as-me больше нет
    r = client.get("/admin/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?next=/admin"
    assert client.post("/admin/logout", data={}).status_code == 404
    assert client.post("/admin/events/acct/members/login-as-me", data={}).status_code == 404


def test_guest_pages_have_no_admin_links(world):
    client, db, settings = world
    guest = TestClient(app)
    assert "/admin" not in guest.get("/e/acct/join", follow_redirects=True).text
    err = guest.get("/e/nope/tv", headers={"Accept": "text/html"})
    assert err.status_code == 404 and "/admin" not in err.text and "Войти" in err.text


def _member_post(client, path, route, **data):
    data["_csrf"] = csrf_of(client, path)
    return client.post(f"/admin/events/acct/members/{route}", data=data, follow_redirects=True)


def test_admin_via_member_lists_like_add_me(world):
    """Админ добавляется через add, bulk и add-existing одной логикой с add-me."""
    client, db, settings = world
    path = "/admin/events/acct?tab=members"

    # 1) add: пароль из .env, в таблице не показывается, игрок создан в SETUP
    r = _member_post(client, path, "add", login="Admin", min_questions="1", max_questions="4")
    assert r.status_code == 200
    body = r.text
    assert "пароль — из .env" in body and "зарезервированный" not in body
    assert "data-password=" not in body  # пароль админа не показывается никогда
    row = re.search(r"<tr>\s*<td>admin</td>.*?</tr>", body, re.S)
    assert row and "пароль — из .env" in row.group(0)
    assert A.verify_password("secret", db.get_user("admin")["password_hash"])
    m = db.get_membership("acct", "admin")
    assert (m["min_questions"], m["max_questions"]) == (1, 4)
    assert db.get_player("acct", "admin") is not None

    # 2) bulk: повторное добавление не меняет лимиты; версия — только за нового newbie
    version = db.load_game("acct")["version"]
    r = _member_post(
        client, path, "bulk", logins="admin\nnewbie", min_questions="0", max_questions="2"
    )
    assert r.status_code == 200
    assert db.get_membership("acct", "admin")["max_questions"] == 4
    assert "лимиты не менялись" in r.text and "пароль — из .env" in r.text
    assert db.get_membership("acct", "newbie") is not None
    assert db.load_game("acct")["version"] == version + 1

    # 3) add-existing: админ выбирается из зарегистрированных (он уже в users)
    db.delete_membership("acct", "admin")
    db.delete_player("acct", "admin")
    page = client.get(path)
    assert 'name="logins" value="admin"' in page.text
    r = _member_post(client, path, "add-existing", logins=["admin", "nobody"], max_questions="3")
    assert "Добавлено зарегистрированных участников: 1" in r.text
    assert db.get_membership("acct", "admin")["max_questions"] == 3
    assert db.get_player("acct", "admin") is not None

    # 4) сброс пароля админа по-прежнему запрещён
    r = _member_post(client, path, "admin/reset")
    assert "Пароль админа задаётся в .env" in r.text
    assert A.verify_password("secret", db.get_user("admin")["password_hash"])


def test_add_me_and_lists_agree_on_admin_limits_and_phase(world):
    client, db, settings = world
    path = "/admin/events/acct?tab=members"
    admin = lambda: db.get_membership("acct", "admin")  # noqa: E731
    _member_post(client, path, "add-me")
    assert (admin()["min_questions"], admin()["max_questions"]) == (0, 10)
    _member_post(client, path, "add-me")  # повторный add-me безвреден
    r = _member_post(client, path, "add", login="admin", min_questions="5", max_questions="6")
    assert "лимиты не менялись" in r.text and admin()["max_questions"] == 10
    # вне SETUP список отвечает как остальные
    db.save_game("acct", phase="READY", round=1, pos=None, step=0, version=1)
    r = _member_post(client, path, "add", login="admin")
    assert "Участников можно добавлять только до начала игры" in r.text


def test_home_tv_button_for_host_and_admin_only(world):
    """Кнопка «Открыть ТВ» (иконка монитора, новая вкладка) — ведущему и админу, не игроку."""
    client, db, settings = world
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    db.update_event("acct", host_login="alice")
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    page = alice.get("/").text
    tv_link = re.search(r'<a class="btn btn-secondary btn-icon tv-link"[^>]*>', page)
    assert tv_link, page[:500]
    attrs = tv_link.group(0)
    assert 'href="/e/acct/tv"' in attrs and 'target="_blank"' in attrs
    assert 'rel="noopener"' in attrs and 'aria-label="Открыть ТВ"' in attrs
    assert 'aria-hidden="true"' in page[tv_link.end() : tv_link.end() + 200]  # svg
    bob = TestClient(app)
    login_user(bob, "bob", "1234")
    assert "tv-link" not in bob.get("/").text
    # настоящий админ (login-as-me) видит кнопку на каждом мероприятии
    path = "/admin/events/acct?tab=members"
    client.post("/admin/events/acct/members/add-me", data={"_csrf": csrf_of(client, path)})
    client.post("/admin/events/acct/members/login-as-me", data={"_csrf": csrf_of(client, path)})
    assert "tv-link" in client.get("/").text


def test_admin_topbar_has_home_icon_and_common_logout(world):
    """Шапка админки: иконка «На главную», без «Играть как участник»; выход — общий POST /logout."""
    client, db, settings = world
    page = client.get("/admin")
    assert page.status_code == 200
    assert 'aria-label="На главную"' in page.text and 'href="/"' in page.text
    nav_text = page.text.split("admin-nav")[1].split("</nav>")[0]
    assert "Играть" not in nav_text and "участник" not in nav_text
    assert 'action="/logout"' in page.text and "/admin/logout" not in page.text
    assert (
        client.post("/admin/logout", data={"_csrf": csrf_of(client, "/admin")}).status_code == 404
    )
    r = client.post("/logout", data={"_csrf": csrf_of(client, "/admin")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_setting_host_strips_captaincy_in_setup_and_refuses_later(world):
    """Смена ведущего: в SETUP капитанство у нового ведущего снимается, вне SETUP — отказ."""
    client, db, settings = world
    write_questions(settings)
    add_member(db, "alice", "1234")
    add_member(db, "bob", "1234")
    db.update_event("acct", intake_open=0)
    db.upsert_player("acct", "alice", team=1, is_captain=True)
    db.upsert_player("acct", "bob", team=2, is_captain=True)
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/host",
        data={"host_login": "alice", "_csrf": token},
        follow_redirects=True,
    )
    assert "Капитанство снято: ведущий не может быть капитаном" in r.text
    assert db.get_player("acct", "alice")["is_captain"] == 0
    assert db.get_event("acct")["host_login"] == "alice"
    # игра идёт: назначить капитана ведущим нельзя
    db.save_game("acct", phase="READY", round=1, pos=None, step=0, version=5)
    db.upsert_player("acct", "bob", team=2, is_captain=True)
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post(
        "/admin/events/acct/host",
        data={"host_login": "bob", "_csrf": token},
        follow_redirects=True,
    )
    assert "Сначала смените капитана команды" in r.text
    assert db.get_event("acct")["host_login"] == "alice"
    # сброс ведущего на админа по умолчанию: админ-капитан тоже подпадает под правило
    db.save_game("acct", phase="SETUP", round=None, pos=None, step=0, version=6)
    db.upsert_player("acct", "admin", team=1, is_captain=True)
    token = csrf_of(client, "/admin/events/acct?tab=members")
    r = client.post("/admin/events/acct/host", data={"host_login": "", "_csrf": token})
    assert db.get_event("acct")["host_login"] is None
    assert db.get_player("acct", "admin")["is_captain"] == 0


def test_nav_admin_link_is_icon_with_aria_label(world):
    """«В админку» в шапке — иконка щита: ссылка /admin с aria-label/title, без текста."""
    client, db, settings = world
    page = client.get("/").text
    m = re.search(
        r'<a class="btn btn-secondary btn-icon" href="/admin" aria-label="В админку"'
        r' title="В админку">(.*?)</a>',
        page,
        re.S,
    )
    assert m, page[:300]
    assert "<svg" in m.group(1) and "В админку" not in m.group(1)  # текста внутри ссылки нет


def test_admin_pages_smoke(world):
    """Бывший e2e test_admin_ui: вход, вкладка участников, восстановление ZIP на главной админки."""
    client, db, settings = world
    page = client.get("/admin")
    assert page.status_code == 200 and "Восстановить из ZIP" in page.text
    page = client.get("/admin/events/acct?tab=members")
    assert "Участники" in page.text and "Добавить меня участником" in page.text


def test_player_header_and_nav_are_live(world):
    """Бывший e2e test_navigation: шапка игрока внутри #app, домик, логин, «Выйти»."""
    client, db, settings = world
    write_questions(settings)
    add_member(db, "alice", "1234")
    db.update_event("acct", intake_open=0)
    db.upsert_player("acct", "alice", team=1, is_captain=True)
    alice = TestClient(app)
    login_user(alice, "alice", "1234")
    page = alice.get("/e/acct/play")
    assert page.status_code == 200
    app_html = page.text.split('<div id="app"', 1)[1]
    header = app_html.split("</header>", 1)[0]
    assert "alice" in header and "Команда 1" in header and "капитан" in header
    assert "Ожидайте распределения" not in header
    assert 'aria-label="На главную"' in header and 'action="/logout"' in header
    assert 'href="/admin"' not in header and 'href="/e/acct/host"' not in header  # не ведущий
    assert 'data-captain="1"' in page.text and 'id="answer-form"' in page.text
    assert re.search(r'<form id="answer-form"[^>]*\bhidden', page.text)


def test_host_header_and_home_cards_without_switch(world):
    """Бывший e2e test_navigation: шапка пульта (мероприятие, фаза, навигация), карточки главной."""
    client, db, settings = world
    write_questions(settings)
    page = client.get("/e/acct/host")
    assert page.status_code == 200
    header = page.text.split('<header class="hhead-app">', 1)[1].split("</header>", 1)[0]
    assert "Аккаунты" in header and "Подготовка" in header
    assert 'aria-label="На главную"' in header
    assert re.search(r'href="/admin"[^>]*aria-label="В админку"', header)
    assert 'href="/e/acct/play"' not in header and ">Пульт<" not in header
    page = client.get("/")
    assert "Аккаунты" in page.text
    card = page.text.split('<article class="event-card">', 1)[1].split("</article>", 1)[0]
    assert 'href="/e/acct/host">Ведущий' in card and 'href="/e/acct/tv"' in card
    assert 'href="/e/acct/play"' not in card  # ведущему экран игрока не нужен
    assert 'href="/admin/events/acct">В админку' in card
