"""Статистика картинок в вопросах: db.question_stats и строка на странице мероприятия в админке."""

import re

import pytest
from fastapi.testclient import TestClient

from app import accounts as A
from app import config, service
from app import game as G
from app.config import Settings
from app.main import app


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://testserver",
        admin_username="admin",
        admin_password="pw-admin",
        trust_proxy=True,
    )
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(app) as client:
        token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/").text)[0]
        r = client.post(
            "/login",
            data={"login": "admin", "password": "pw-admin", "_csrf": token, "next": "/admin"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        with G.LOCK:
            for eid in ("acct", "other"):
                service.create_accounts_event(
                    app.state.db, settings.events_dir, eid, name=f"Событие {eid}", min_round_size=1
                )
        yield client, app.state.db, settings


def _member(db, login, event="acct"):
    db.create_user(login, "hash-not-used")
    db.add_membership(event, login, 0, 10)


def _q(db, login, idx, q_img=None, a_img=None, event="acct"):
    db.upsert_question(
        event,
        login,
        idx,
        question_md=f"В{idx}",
        answer_md="О",
        time_sec=60,
        question_image=q_img,
        answer_image=a_img,
    )


def test_question_stats_counts_only_real_images(world):
    _, db, _ = world
    empty = db.question_stats("acct")
    assert empty == {"total": 0, "with_question_image": 0, "with_answer_image": 0, "by_author": []}
    _member(db, "alice")
    _member(db, "bob")
    _q(db, "alice", 1)  # без картинок
    _q(db, "alice", 2, q_img="uploads/acct/alice/q2.png")  # картинка в вопросе
    _q(db, "alice", 3, a_img="uploads/acct/alice/a3.png")  # только в ответе
    _q(db, "alice", 4, q_img="", a_img="")  # пустые строки не считаются
    _q(db, "bob", 1, q_img="uploads/acct/bob/q1.png")
    _q(db, "carol", 1, q_img="uploads/acct/carol/q1.png", event="other")  # другое мероприятие
    stats = db.question_stats("acct")
    assert stats["total"] == 5
    assert stats["with_question_image"] == 2
    assert stats["with_answer_image"] == 1
    assert stats["by_author"] == [
        {"author": "alice", "total": 4, "with_question_image": 1},
        {"author": "bob", "total": 1, "with_question_image": 1},
    ]
    assert db.question_stats("other")["with_question_image"] == 1


def _row(html: str, login: str) -> str:
    m = re.search(rf'<tr>\s*<td><input[^>]*value="{login}".*?</tr>', html, re.S)
    assert m is not None, login
    return m.group(0)


def test_admin_event_page_shows_image_stats(world):
    client, db, _ = world
    page = client.get("/admin/events/acct")
    assert page.status_code == 200
    # 0 вопросов — прочерк, без деления на ноль
    assert re.search(r"Вопросов с картинкой в вопросе:\s*—", page.text), page.text[:200]
    _member(db, "alice")
    _member(db, "bob")
    _q(db, "alice", 1, q_img="uploads/acct/alice/q1.png")
    _q(db, "alice", 2)
    _q(db, "alice", 3)
    _q(db, "bob", 1, a_img="uploads/acct/bob/a1.png")
    page = client.get("/admin/events/acct")
    assert "Вопросов с картинкой в вопросе: <b>1</b> из 4 (25%)" in page.text
    assert "в ответах: 1" in page.text
    # обновляется при каждой загрузке
    _q(db, "bob", 2, q_img="uploads/acct/bob/q2.png")
    page = client.get("/admin/events/acct")
    assert "Вопросов с картинкой в вопросе: <b>2</b> из 5 (40%)" in page.text
    # колонка «С картинкой» в таблице участников (вкладка members)
    members = client.get("/admin/events/acct?tab=members").text
    assert "<th>С картинкой</th>" in members
    row_alice = _row(members, "alice")
    row_bob = _row(members, "bob")
    assert 'data-label="С картинкой">1</td>' in row_alice
    assert 'data-label="С картинкой">1</td>' in row_bob


def test_admin_event_page_is_admin_only(world):
    client, db, _ = world
    _member(db, "alice")
    _q(db, "alice", 1, q_img="uploads/acct/alice/q1.png")
    anon = TestClient(app)
    r = anon.get("/admin/events/acct", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?next=/admin/events/acct"
    user = TestClient(app)
    token = re.findall(r'name="_csrf" value="([^"]+)"', user.get("/").text)[0]
    db.update_user_password("alice", A.hash_password("1234"))
    user.post(
        "/login",
        data={"login": "alice", "password": "1234", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert user.get("/admin/events/acct", follow_redirects=False).status_code in (303, 403)
