"""Демо-мероприятие: вопросы в БД, сборка, аккаунты u1..u4/1234, команды и капитаны."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import accounts as A
from app import config, service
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
        admin_password="secret",
        trust_proxy=True,
    )
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(app) as client:
        page = client.get("/admin/login")
        token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
        r = client.post(
            "/admin/login",
            data={"username": "admin", "password": "secret", "_csrf": token, "next": "/admin"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        yield client, app.state.db, settings


def test_demo_accounts_and_passwords(world):
    client, db, settings = world
    ev = service.setup_demo_event(settings, db, "demo", 4, 4, 2)
    assert ev["intake_open"] == 0 and ev["managed"] == 1
    assert db.count_questions("demo") == 8
    assert (settings.events_dir / "demo" / "questions.json").is_file()
    images = [q for q in db.list_questions("demo") if q["question_image"] or q["answer_image"]]
    assert len(images) == 2
    for q in images:
        for rel in (q["question_image"], q["answer_image"]):
            if rel:
                assert (settings.data_dir / rel).is_file()
    assert (settings.events_dir / "demo" / "assets" / "u1-1-q.png").is_file()
    assert (settings.events_dir / "demo" / "assets" / "u3-2-q.png").is_file()
    assert (settings.events_dir / "demo" / "assets" / "u3-2-a.png").is_file()
    data = json.loads((settings.events_dir / "demo" / "questions.json").read_text(encoding="utf-8"))
    u41 = next(q for q in data["questions"] if q["id"] == "u4-1")
    assert "<li>" in u41["accepted_html"]
    for i in range(1, 5):
        login = f"u{i}"
        assert A.verify_password("1234", db.get_user(login)["password_hash"])
        assert db.get_membership("demo", login)
    assert len(db.list_players("demo")) == 4
    assert db.list_teams("demo") == {1: "Команда 1", 2: "Команда 2"}
    captains = {p["login"] for p in db.list_players("demo") if p["is_captain"]}
    assert captains == {"u1", "u2"}


def test_demo_route_and_repeat(world):
    client, db, settings = world
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post("/admin/mock", data={"id": "mock", "_csrf": token})
    assert r.status_code == 200 and "пароль 1234" in r.text
    assert db.count_questions("mock") == 8
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post("/admin/mock", data={"id": "mock", "_csrf": token})
    assert r.status_code == 200 and db.count_questions("mock") == 8


def test_delete_demo_removes_demo_users(world):
    client, db, settings = world
    service.setup_demo_event(settings, db, "demo", 4, 4, 2)
    db.create_user("keeper", A.hash_password("x"))
    db.add_membership("demo", "keeper", 0, 1)
    db.create_event("other", "Other", seed=1, min_round_size=2)
    db.add_membership("other", "keeper", 0, 1)
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post(
        "/admin/events/demo/delete",
        data={"_csrf": token, "confirm_id": "demo"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_event("demo") is None
    assert all(db.get_user(f"u{i}") is None for i in range(1, 5))
    assert db.get_user("keeper") is not None


def test_rounds_cache_returns_copies(world):
    client, db, settings = world
    service.setup_demo_event(settings, db, "demo", 4, 4, 2)
    ev = db.get_event("demo")
    first = service.event_data(settings.events_dir, ev)
    second = service.event_data(settings.events_dir, ev)
    assert first.questions[0] is not second.questions[0]
    assert first.questions[0].id == second.questions[0].id


def test_accepted_answers_are_list_per_line(world):
    """Зачётные ответы: каждая непустая строка — пункт списка (на ТВ, у игроков и в превью)."""
    row = {
        "author": "alice",
        "idx": 1,
        "question_md": "Вопрос",
        "answer_md": "Ответ",
        "accepted_md": "Оттава\nOttawa\n",
        "comment_md": "",
        "time_sec": 60,
    }
    q = service._question_from_row(row)
    assert q["accepted_html"] == "<ul>\n<li>Оттава</li>\n<li>Ottawa</li>\n</ul>"
    assert "<p>" not in q["accepted_html"]
    row["accepted_md"] = ""
    assert service._question_from_row(row)["accepted_html"] == ""
