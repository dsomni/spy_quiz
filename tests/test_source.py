"""Источник вопросов и миграция старого режима (Д2)."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import accounts as A
from app import config, service
from app.config import Settings
from app.main import app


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


def write_questions(settings, event_id, authors=("alice", "bob")):
    payload = {
        "event": event_id,
        "authors": list(authors),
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
            for a in authors
        ],
        "warnings": [],
    }
    folder = settings.events_dir / event_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "questions.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    service._CACHE.clear()


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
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


def test_migrate_open_events(world):
    client, db, settings = world
    write_questions(settings, "old", ("alice", "bob"))
    db.create_event("old", "Old", host_slug="x", seed=1, min_round_size=2, access_mode="open")
    db.upsert_player("old", "alice", status="active")
    db.upsert_player("old", "pending1", status="pending")
    assert service.migrate_open_events(settings, db) == 1
    ev = db.get_event("old")
    assert ev["access_mode"] == "accounts"
    assert ev["questions_source"] == "file"
    assert ev["intake_open"] == 0
    assert db.get_user("alice") and db.get_membership("old", "alice")
    assert all(p["login"] != "pending1" for p in db.list_players("old"))
    assert service.migrate_open_events(settings, db) == 0
    db.update_user_password("alice", A.hash_password("newpass"))
    page = client.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    client.post(
        "/login",
        data={"login": "alice", "password": "newpass", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    page = client.get("/e/old/questions")
    assert page.status_code == 200 and "загружены из файла" in page.text


def test_create_event_from_questions_json(world):
    client, db, settings = world
    write_questions(settings, "fromjson", ("alice", "bob"))
    db.create_user("alice", A.hash_password("oldpass"))
    ev, created = service.create_event_from_questions_json(db, settings.events_dir, "fromjson")
    assert ev["access_mode"] == "accounts"
    assert ev["questions_source"] == "file"
    passwords = dict(created)
    assert passwords["alice"] is None
    assert passwords["bob"] and A.verify_password(
        passwords["bob"], db.get_user("bob")["password_hash"]
    )
    assert db.get_membership("fromjson", "alice")
    page = client.get("/admin/events/fromjson")
    assert "Просмотр (спойлеры)" in page.text and "Вопросы" not in page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/admin/events/fromjson/intake/open",
        data={"_csrf": token},
        follow_redirects=True,
    )
    assert "загружены из файла" in r.text


def test_demo_accounts_and_passwords(world):
    client, db, settings = world
    ev = service.setup_demo_event(settings, db, "demo", 4, 4, 2, announce=False)
    assert ev["access_mode"] == "accounts"
    assert ev["questions_source"] == "file"
    assert ev["intake_open"] == 0
    for i in range(1, 5):
        login = f"u{i}"
        assert A.verify_password("1234", db.get_user(login)["password_hash"])
        assert db.get_membership("demo", login)
    assert len(db.list_players("demo")) == 4
