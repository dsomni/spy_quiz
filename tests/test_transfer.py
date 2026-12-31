"""ZIP-выгрузка и урезанный импорт: участники, игроки, команды, вопросы; без хода игры."""

import io
import json
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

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
        page = client.get("/")
        token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
        r = client.post(
            "/login",
            data={"login": "admin", "password": "secret", "_csrf": token, "next": "/admin"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        db = app.state.db
        with G.LOCK:
            service.create_accounts_event(db, settings.events_dir, "acct", name="Аккаунты")
            for login in ("alice", "bob"):
                db.create_user(login, A.hash_password("1234"))
                db.add_membership("acct", login, 1, 5)
            import io

            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (8, 8), (10, 200, 10)).save(buf, "PNG")
            rel = intake.save_upload(settings, "acct", "alice", buf.getvalue(), ".png")
            db.upsert_question(
                "acct", "alice", 1, question_md="Вопрос", answer_md="Ответ", question_image=rel
            )
            db.upsert_question("acct", "bob", 1, question_md="Вопрос Боба", answer_md="Ответ")
            assert service.build_questions_from_db(settings, db, "acct")["ok"]
            db.set_team("acct", 1, "Синие")
            db.set_team("acct", 2, "Красные")
            db.upsert_player("acct", "alice", team=1, is_captain=True)
            db.upsert_player("acct", "bob", team=2, is_captain=True)
        yield client, db, settings


def _rewrite_zip(data: bytes, replacement: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, replacement.get(info.filename, src.read(info.filename)))
    return out.getvalue()


def test_export_import_roundtrip(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert "players.json" in zf.namelist()
        assert "game.json" not in zf.namelist()
    report = transfer.import_event(settings, db, data, "restored")
    assert report["ok"] and report["players"] == 2 and report["teams_transferred"]
    assert db.get_event("restored") is not None
    assert db.count_questions("restored") == 2
    assert {m["login"] for m in db.list_memberships("restored")} == {"alice", "bob"}
    assert db.list_teams("restored") == {1: "Синие", 2: "Красные"}
    players = {p["login"]: p for p in db.list_players("restored")}
    assert players["alice"]["team"] == 1 and players["alice"]["is_captain"]
    assert players["bob"]["team"] == 2 and players["bob"]["is_captain"]
    assert not db.list_answers("restored")
    assert not db.list_marks("restored")
    assert not db.list_accusations("restored")
    assert not db.list_skips("restored")
    assert (settings.events_dir / "restored" / "questions.json").is_file()
    assert (settings.events_dir / "restored" / "fallback" / "restored_game.html").is_file()
    assert client.get("/e/restored/host").status_code == 200


def test_existing_user_not_overwritten(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    db.update_user_password("alice", A.hash_password("newpass"))
    changed = db.get_user("alice")["password_hash"]
    report = transfer.import_event(settings, db, data, "restored2")
    assert "alice" in report["existing_users"]
    assert db.get_user("alice")["password_hash"] == changed


def test_old_game_json_players_and_teams_only(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        players = json.loads(zf.read("players.json"))
    players["answers"] = [{"question_id": "x", "team": 1, "text": "secret"}]
    old = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(old, "w") as dst:
        for info in src.infolist():
            if info.filename == "players.json":
                dst.writestr("game.json", json.dumps(players).encode())
            else:
                dst.writestr(info, src.read(info.filename))
    report = transfer.import_event(settings, db, old.getvalue(), "oldimp")
    assert report["ok"] and report["players"] == 2
    assert db.list_teams("oldimp") == {1: "Синие", 2: "Красные"}
    assert not db.list_answers("oldimp")


def test_invalid_player_rolls_back(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        players = json.loads(zf.read("players.json"))
    players["players"].append({"login": "ghost", "team": 1, "is_captain": False})
    bad = _rewrite_zip(data, {"players.json": json.dumps(players).encode()})
    with pytest.raises(transfer.TransferError, match="не состоит"):
        transfer.import_event(settings, db, bad, "badplayer")
    assert db.get_event("badplayer") is None
    assert not (settings.events_dir / "badplayer").exists()


def test_two_captains_keeps_first(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        players = json.loads(zf.read("players.json"))
    for p in players["players"]:
        if p["login"] == "bob":
            p["team"] = 1
            p["is_captain"] = True
    fixed = _rewrite_zip(data, {"players.json": json.dumps(players).encode()})
    report = transfer.import_event(settings, db, fixed, "twocap")
    assert report["ok"]
    captains = [p["login"] for p in db.list_players("twocap") if p["is_captain"]]
    assert len(captains) == 1


def test_size_limits_and_duplicate_id(world, monkeypatch):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 10)
    with pytest.raises(transfer.TransferError, match="500 МБ"):
        transfer.import_event(settings, db, data, "x1")
    monkeypatch.undo()
    with pytest.raises(transfer.TransferError, match="занят"):
        transfer.import_event(settings, db, data, "acct")


def test_bad_path_rejected(world):
    client, db, settings = world
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with pytest.raises(transfer.TransferError, match="недопустимое имя"):
        transfer.import_event(settings, db, buf.getvalue(), "x2")


def test_import_rewrites_image_paths_and_rebuild(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    report = transfer.import_event(settings, db, data, "imgimp")
    assert report["ok"], report
    image = db.list_questions("imgimp")[0]["question_image"]
    assert image.startswith("uploads/imgimp/")
    assert (settings.data_dir / image).is_file()
    service.delete_event(db, settings.events_dir, "acct", settings.data_dir)
    assert service.build_questions_from_db(settings, db, "imgimp")["ok"]
    assert (settings.events_dir / "imgimp" / "assets" / "alice-1-q.png").is_file()


def test_invalid_manifest_and_event_json(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    bad_manifest = _rewrite_zip(data, {"manifest.json": json.dumps([]).encode()})
    with pytest.raises(transfer.TransferError, match="manifest"):
        transfer.import_event(settings, db, bad_manifest, "bad1")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        event = json.loads(zf.read("event.json"))
    event["seed"] = "not-int"
    bad_seed = _rewrite_zip(data, {"event.json": json.dumps(event).encode()})
    with pytest.raises(transfer.TransferError, match="seed"):
        transfer.import_event(settings, db, bad_seed, "bad2")
    event["seed"] = 1
    event["min_round_size"] = 0
    bad_min = _rewrite_zip(data, {"event.json": json.dumps(event).encode()})
    with pytest.raises(transfer.TransferError, match="min_round_size"):
        transfer.import_event(settings, db, bad_min, "bad3")


def test_import_creates_default_teams_when_archive_has_none(world):
    client, db, settings = world
    data = transfer.export_event(settings, db, "acct")
    with zipfile.ZipFile(io.BytesIO(data)) as src:
        players = json.loads(src.read("players.json"))
    players["teams"] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w") as dst:
        for info in src.infolist():
            dst.writestr(
                info, json.dumps(players) if info.filename == "players.json" else src.read(info)
            )
    report = transfer.import_event(settings, db, buf.getvalue(), "noteams")
    assert report["ok"] and not report["teams_transferred"]
    assert db.list_teams("noteams") == {1: "Команда 1", 2: "Команда 2"}


def test_import_strips_captaincy_from_effective_host(world):
    """При восстановлении ведущий-капитан теряет флаг, в отчёте host_captain_removed."""
    client, db, settings = world
    db.update_event("acct", host_login="alice")
    db.upsert_player("acct", "alice", team=1, is_captain=True)
    data = transfer.export_event(settings, db, "acct")
    report = transfer.import_event(settings, db, data, "hostcap")
    assert report["ok"] and report["host_captain_removed"] is True
    players = {p["login"]: p for p in db.list_players("hostcap")}
    assert players["alice"]["team"] == 1 and players["alice"]["is_captain"] == 0
    assert players["bob"]["is_captain"] == 1  # остальные капитаны не тронуты


def test_export_zip_and_import_routes(world):
    """Бывший e2e test_accounts_intake (ZIP): скачивание архива и восстановление формой."""
    client, db, settings = world
    r = client.get("/admin/events/acct/export.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert 'filename="acct.zip"' in r.headers["content-disposition"]
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post(
        "/admin/import",
        data={"id": "acct2", "_csrf": token},
        files={"file": ("acct.zip", r.content, "application/zip")},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/admin/events/acct2"
    page = client.get("/admin/events/acct2")
    assert "восстановлено" in page.text and db.get_event("acct2") is not None


def test_round_mode_export_import(world):
    """ZIP переносит round_mode; старый архив без поля → by_order."""
    client, db, settings = world
    db.update_event("acct", round_mode="shuffle")
    data = transfer.export_event(settings, db, "acct")
    report = transfer.import_event(settings, db, data, "mode1")
    assert report["ok"] and db.get_event("mode1")["round_mode"] == "shuffle"
    # архив без round_mode
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w") as dst:
        for info in src.infolist():
            content = src.read(info)
            if info.filename == "event.json":
                event = json.loads(content)
                event.pop("round_mode", None)
                content = json.dumps(event).encode()
            dst.writestr(info, content)
    report = transfer.import_event(settings, db, buf.getvalue(), "mode2")
    assert report["ok"] and db.get_event("mode2")["round_mode"] == "by_order"
