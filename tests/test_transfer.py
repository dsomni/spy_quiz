"""ZIP-выгрузка и восстановление мероприятия (ТЗ 11)."""

import io
import json
import re
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import accounts as A
from app import config, intake, service, transfer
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
        with G.LOCK:
            service.create_accounts_event(
                app.state.db, settings.events_dir, "acct", name="Аккаунты", min_round_size=2
            )
            db = app.state.db
            for login in ("alice", "bob"):
                db.create_user(login, A.hash_password("1234"))
                db.add_membership("acct", login, 1, 5)
            buf = io.BytesIO()
            Image.new("RGB", (8, 8), (0, 128, 255)).save(buf, "PNG")
            rel = "uploads/acct/alice/" + "a" * 32 + ".png"
            path = settings.data_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(buf.getvalue())
            db.upsert_question(
                "acct",
                "alice",
                1,
                question_md="Вопрос",
                answer_md="Ответ",
                question_image=rel,
                time_sec=60,
            )
            db.upsert_question("acct", "bob", 1, question_md="Вопрос Боба", answer_md="Ответ")
            report = service.build_questions_from_db(settings, db, "acct")
            assert report["ok"], report
        yield client, app.state.db, settings


def test_export_import_roundtrip(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    assert data[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        assert {
            "manifest.json",
            "event.json",
            "users.json",
            "memberships.json",
            "questions_db.json",
            "game.json",
            "questions.json",
            "rules.md",
        } <= names
        event = json.loads(zf.read("event.json"))
        assert "host_slug" not in event
        assert any(n.startswith("uploads/alice/") for n in names)
        assert any(n.startswith("assets/") for n in names)
    old_slug = db.get_event("acct")["host_slug"]
    report = transfer.import_event(settings, db, data, "restored")
    assert report["ok"], report
    ev = db.get_event("restored")
    assert ev and ev["managed"] == 1 and ev["host_slug"] != old_slug
    assert ev["access_mode"] == "accounts"
    assert db.count_questions("restored") == 2
    assert {m["login"] for m in db.list_memberships("restored")} == {"alice", "bob"}
    assert (settings.events_dir / "restored" / "questions.json").is_file()
    assert (settings.events_dir / "restored" / "fallback" / "restored_game.html").is_file()
    assert any((settings.data_dir / "uploads" / "restored" / "alice").iterdir())
    old_q = db.list_questions("acct")
    new_q = db.list_questions("restored")
    assert [q["question_md"] for q in old_q] == [q["question_md"] for q in new_q]
    restored_image = new_q[0]["question_image"]
    assert restored_image.startswith("uploads/restored/")
    assert (settings.data_dir / restored_image).is_file()
    report = service.build_questions_from_db(settings, db, "restored")
    assert report["ok"], report
    old_image = db.list_questions("acct")[0]["question_image"]
    intake.delete_upload(settings, restored_image)
    assert (settings.data_dir / old_image).is_file()


def test_existing_user_not_overwritten(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    before = db.get_user("alice")["password_hash"]
    db.update_user_password("alice", A.hash_password("newpass"))
    changed = db.get_user("alice")["password_hash"]
    report = transfer.import_event(settings, db, data, "restored2")
    assert "alice" in report["existing_users"]
    assert db.get_user("alice")["password_hash"] == changed != before


def test_duplicate_id_and_bad_paths(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with pytest.raises(transfer.TransferError, match="занят"):
        transfer.import_event(settings, db, data, "acct")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with pytest.raises(transfer.TransferError, match="недопустимое имя"):
        transfer.import_event(settings, db, buf.getvalue(), "x1")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("/etc/passwd", "x")
    with pytest.raises(transfer.TransferError):
        transfer.import_event(settings, db, buf.getvalue(), "x2")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("assets/link")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "x")
    with pytest.raises(transfer.TransferError, match="симлинк"):
        transfer.import_event(settings, db, buf.getvalue(), "x3")


def test_size_limits(world, monkeypatch):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 10)
    with pytest.raises(transfer.TransferError, match="500 МБ"):
        transfer.import_event(settings, db, data, "x4")
    monkeypatch.undo()
    monkeypatch.setattr(transfer, "MAX_UNPACKED_BYTES", 10)
    with pytest.raises(transfer.TransferError, match="200 МБ"):
        transfer.import_event(settings, db, data, "x5")


def test_rollback_on_error(world, monkeypatch):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.fallback.ensure_fallback", broken)
    with pytest.raises(RuntimeError):
        transfer.import_event(settings, db, data, "restored3")
    assert db.get_event("restored3") is None
    assert not (settings.events_dir / "restored3").exists()
    assert not (settings.data_dir / "uploads" / "restored3").exists()


def _rewrite_zip(data: bytes, replacement: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, replacement.get(info.filename, src.read(info.filename)))
    return out.getvalue()


def test_import_rejects_bad_image_paths(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    questions = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("questions_db.json"))
    questions[0]["question_image"] = "../game.db"
    bad = _rewrite_zip(data, {"questions_db.json": json.dumps(questions).encode()})
    with pytest.raises(transfer.TransferError, match="недопустимый путь"):
        transfer.import_event(settings, db, bad, "badpath")
    questions[0]["question_image"] = "uploads/acct/alice/" + "b" * 32 + ".png"
    missing = _rewrite_zip(data, {"questions_db.json": json.dumps(questions).encode()})
    with pytest.raises(transfer.TransferError, match="отсутствует"):
        transfer.import_event(settings, db, missing, "missingfile")


def test_import_rejects_bad_game_json(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    game = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("game.json"))
    game["players"].append({"login": "bad login!", "team": 1, "status": "active"})
    bad = _rewrite_zip(data, {"game.json": json.dumps(game).encode()})
    with pytest.raises(transfer.TransferError, match="недопустимый логин"):
        transfer.import_event(settings, db, bad, "badgame")


def test_export_unknown_event_returns_404(world):
    client, db, settings = world
    r = client.get("/admin/events/nope/export.zip")
    assert r.status_code == 404


def test_export_delete_import_same_and_new_id(world):
    client, db, settings = world
    db.set_team("acct", 1, "Синие")
    db.set_team("acct", 2, "Красные")
    db.upsert_player("acct", "alice", team=1, is_captain=True, status="active")
    db.upsert_player("acct", "bob", team=2, is_captain=True, status="active")
    db.set_answer("acct", "alice-1", 1, "ответ")
    db.set_mark("acct", "alice-1", 1, True)
    db.add_accusation("acct", 1, "alice", "alice-1", "bob")
    db.add_skip("acct", 1, "bob")
    assert service.build_questions_from_db(settings, db, "acct")["ok"]
    db.update_event("acct", intake_open=0)
    data = transfer.export_event(settings, db, "acct")
    service.delete_event(db, settings.events_dir, "acct", settings.data_dir)
    assert db.get_event("acct") is None
    report = transfer.import_event(settings, db, data, "acct")
    assert report["ok"], report
    alice = TestClient(app)
    page = alice.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    alice.post(
        "/login",
        data={"login": "alice", "password": "1234", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    image = db.list_questions("acct")[0]["question_image"]
    r = alice.get(f"/e/acct/uploads/alice/{Path(image).name}")
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert service.build_questions_from_db(settings, db, "acct")["ok"]
    assert db.list_teams("acct") == {1: "Синие", 2: "Красные"}
    assert db.list_answers("acct")[("alice-1", 1)] == "ответ"
    assert db.list_marks("acct")[("alice-1", 1)] is True
    assert db.list_accusations("acct")[0]["suspect"] == "bob"
    assert (1, "bob") in db.list_skips("acct")
    # импорт под новым id
    report = transfer.import_event(settings, db, data, "acct2")
    assert report["ok"], report
    image2 = db.list_questions("acct2")[0]["question_image"]
    assert image2.startswith("uploads/acct2/")
    assert (settings.data_dir / image2).is_file()
    assert service.build_questions_from_db(settings, db, "acct2")["ok"]
    bob = TestClient(app)
    page = bob.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = bob.post(
        "/login",
        data={"login": "bob", "password": "1234", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert bob.get("/e/acct2/play").status_code == 200


def test_file_source_export_import(world):
    client, db, settings = world
    folder = settings.events_dir / "filev"
    folder.mkdir(parents=True)
    payload = {
        "event": "filev",
        "authors": ["alice"],
        "questions": [
            {
                "id": "alice-1",
                "author": "alice",
                "index": 1,
                "question_html": "<p>Вопрос</p>",
                "answer_html": "<p>Ответ</p>",
                "accepted_html": "",
                "comment_html": "",
                "question_image": None,
                "answer_image": None,
                "time_sec": 60,
            }
        ],
        "warnings": [],
    }
    (folder / "questions.json").write_text(json.dumps(payload, ensure_ascii=False))
    service.create_event_from_questions_json(db, settings.events_dir, "filev")
    data = transfer.export_event(settings, db, "filev")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        event = json.loads(zf.read("event.json"))
        assert event["questions_source"] == "file"
        assert json.loads(zf.read("questions_db.json")) == []
        assert "questions.json" in zf.namelist()
    report = transfer.import_event(settings, db, data, "filev2")
    assert report["ok"], report
    assert db.get_event("filev2")["questions_source"] == "file"
    assert (settings.events_dir / "filev2" / "questions.json").is_file()
    assert db.count_questions("filev2") == 0


def test_old_archive_migrates_to_accounts(world):
    client, db, settings = world
    buf = io.BytesIO()
    questions = {
        "event": "oldimp",
        "authors": ["alice"],
        "questions": [
            {
                "id": "alice-1",
                "author": "alice",
                "index": 1,
                "question_html": "<p>Вопрос</p>",
                "answer_html": "<p>Ответ</p>",
                "accepted_html": "",
                "comment_html": "",
                "question_image": None,
                "answer_image": None,
                "time_sec": 60,
            }
        ],
        "warnings": [],
    }
    game = {
        "players": [{"login": "alice", "team": 1, "is_captain": False, "status": "active"}],
        "teams": [],
        "game": {"phase": "SETUP"},
        "answers": [],
        "marks": [],
        "accusations": [],
        "skips": [],
    }
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({"format": 1, "app": "spy_quiz", "event_id": "oldimp"}),
        )
        zf.writestr(
            "event.json",
            json.dumps({"id": "oldimp", "name": "Old", "seed": 1, "min_round_size": 2}),
        )
        zf.writestr("rules.md", "rules")
        zf.writestr("users.json", "[]")
        zf.writestr("memberships.json", "[]")
        zf.writestr("questions_db.json", "[]")
        zf.writestr("game.json", json.dumps(game))
        zf.writestr("questions.json", json.dumps(questions))
    report = transfer.import_event(settings, db, buf.getvalue(), "oldimp")
    assert report["ok"] and report["migrated_accounts"], report
    ev = db.get_event("oldimp")
    assert ev["access_mode"] == "accounts" and ev["questions_source"] == "file"
    assert db.get_user("alice") and db.get_membership("oldimp", "alice")
