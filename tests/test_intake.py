"""Приём вопросов через форму и сборка questions.json (ТЗ 5.3, 7, 9)."""

import html
import io
import json
import re
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import accounts as A
from app import config, service
from app import game as G
from app import intake as I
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


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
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
        with G.LOCK:
            service.create_accounts_event(
                app.state.db, settings.events_dir, "acct", name="Аккаунты", min_round_size=2
            )
        yield client, app.state.db, settings


def add_member(db, login, password="1234", min_q=0, max_q=10):
    db.create_user(login, A.hash_password(password))
    db.add_membership("acct", login, min_q, max_q)


def login_user(client, login, password="1234"):
    page = client.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": login, "password": password, "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def user_csrf(client, path="/e/acct/questions/new"):
    page = client.get(path)
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


def png_bytes(color=(255, 0, 0), size=(12, 12)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def post_question(client, **fields):
    token = user_csrf(client)
    data = {"_csrf": token}
    files = []
    for key in ("question_image", "answer_image"):
        if key in fields:
            value = fields.pop(key)
            files.append((key, ("q.png", value, "image/png")))
    data.update(fields)
    return client.post(
        "/e/acct/questions/new", data=data, files=files or None, follow_redirects=False
    )


def test_question_create_edit_delete_and_limits(world):
    client, db, settings = world
    add_member(db, "alice", max_q=2)
    user = TestClient(app)
    login_user(user, "alice")
    r = post_question(
        user,
        question_md="**жирный** <script>alert(1)</script>",
        answer_md="Ответ",
        time_sec="45",
    )
    assert r.status_code == 303, r.text
    row = db.get_question("acct", "alice", 1)
    assert row and row["time_sec"] == 45 and "<script>" in row["question_md"]
    assert service._question_from_row(row)["question_html"].find("<script>") == -1
    assert "<b>жирный</b>" in service._question_from_row(row)["question_html"]
    # второй вопрос, затем максимум
    r = post_question(user, question_md="Второй", answer_md="Ответ2")
    assert r.status_code == 303
    r = post_question(user, question_md="Третий", answer_ms="x", answer_md="Ответ3")
    assert r.status_code == 303 and db.count_questions("acct", "alice") == 2
    # редактирование
    token = user_csrf(user, "/e/acct/questions/1")
    r = user.post(
        "/e/acct/questions/1",
        data={
            "question_md": "Изменён",
            "answer_md": "Новый ответ",
            "time_sec": "60",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_question("acct", "alice", 1)["question_md"] == "Изменён"
    # удаление сдвигает idx
    token = user_csrf(user, "/e/acct/questions/1")
    r = user.post("/e/acct/questions/1/delete", data={"_csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    assert db.count_questions("acct", "alice") == 1
    assert db.get_question("acct", "alice", 1)["question_md"] == "Второй"
    # чужой idx
    assert user.get("/e/acct/questions/99").status_code == 404


def _textarea(page, name):
    """Содержимое textarea/value поля формы (как его видит браузер)."""
    m = re.search(r'name="' + name + r'"[^>]*>(.*?)</textarea>', page, re.S)
    if m:
        return html.unescape(m.group(1))
    m = re.search(r'name="' + name + r'"[^>]*value="([^"]*)"', page)
    return html.unescape(m.group(1)) if m else None


def test_question_edit_page_shows_all_fields(world):
    """Форма редактирования заполнена данными вопроса (ключ form не конфликтует с dict.values)."""
    client, db, settings = world
    add_member(db, "alice")
    image_path = I.save_upload(settings, "acct", "alice", png_bytes(), ".png")
    db.upsert_question(
        "acct",
        "alice",
        1,
        question_md="Текст вопроса",
        answer_md="Эталон",
        accepted_md="зачётный 1\nзачётный 2",
        comment_md="Комментарий",
        time_sec=35,
        question_image=image_path,
    )
    user = TestClient(app)
    login_user(user, "alice")
    page = user.get("/e/acct/questions/1")
    assert page.status_code == 200
    assert _textarea(page.text, "question_md") == "Текст вопроса"
    assert _textarea(page.text, "answer_md") == "Эталон"
    assert _textarea(page.text, "accepted_md") == "зачётный 1\nзачётный 2"
    assert _textarea(page.text, "comment_md") == "Комментарий"
    assert _textarea(page.text, "time_sec") == "35"
    assert "/e/acct/uploads/alice/" in page.text and "remove_question_image" in page.text


@pytest.mark.parametrize(
    "bad",
    [
        {"question_md": "x" * 4001},
        {"question_image": b"not an image"},
        {"time_sec": "5"},
    ],
)
def test_question_form_keeps_values_after_validation_error(world, bad):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    fields = {
        "question_md": "Вопрос с ошибкой",
        "answer_md": "Ответ",
        "accepted_md": "зачётный",
        "comment_md": "комментарий",
        "time_sec": "40",
        **bad,
    }
    r = post_question(user, **fields)
    assert r.status_code == 400, r.text
    assert 'role="alert"' in r.text
    assert _textarea(r.text, "question_md") == fields["question_md"]
    assert _textarea(r.text, "answer_md") == "Ответ"
    assert _textarea(r.text, "accepted_md") == "зачётный"
    assert _textarea(r.text, "comment_md") == "комментарий"
    assert _textarea(r.text, "time_sec") == ("5" if "time_sec" in bad else "40")


def test_question_create_and_edit_keep_all_fields(world):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    r = post_question(
        user,
        question_md="Первый вопрос",
        answer_md="Первый ответ",
        accepted_md="вариант А\nвариант Б",
        comment_md="первый комментарий",
        time_sec="50",
        question_image=png_bytes((0, 255, 0)),
    )
    assert r.status_code == 303, r.text
    row = db.get_question("acct", "alice", 1)
    assert (row["accepted_md"], row["comment_md"], row["time_sec"]) == (
        "вариант А\nвариант Б",
        "первый комментарий",
        50,
    )
    page = user.get("/e/acct/questions/1")
    assert _textarea(page.text, "accepted_md") == "вариант А\nвариант Б"
    assert _textarea(page.text, "time_sec") == "50"
    token = user_csrf(user, "/e/acct/questions/1")
    r = user.post(
        "/e/acct/questions/1",
        data={
            "question_md": "Изменённый вопрос",
            "answer_md": "Изменённый ответ",
            "accepted_md": "новый зачёт",
            "comment_md": "новый комментарий",
            "time_sec": "75",
            "_csrf": token,
        },
        files={"answer_image": ("a.png", png_bytes((0, 0, 255)), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    row = db.get_question("acct", "alice", 1)
    assert row["question_md"] == "Изменённый вопрос" and row["time_sec"] == 75
    assert row["accepted_md"] == "новый зачёт" and row["comment_md"] == "новый комментарий"
    assert row["question_image"] and row["answer_image"]
    page = user.get("/e/acct/questions/1").text
    for name, value in (
        ("question_md", "Изменённый вопрос"),
        ("answer_md", "Изменённый ответ"),
        ("accepted_md", "новый зачёт"),
        ("comment_md", "новый комментарий"),
        ("time_sec", "75"),
    ):
        assert _textarea(page, name) == value, name
    assert "remove_question_image" in page and "remove_answer_image" in page


def test_question_access_and_closed_intake(world):
    client, db, settings = world
    add_member(db, "alice")
    add_member(db, "bob")
    db.upsert_question("acct", "bob", 1, question_md="Вопрос Боба", answer_md="Ответ")
    alice = TestClient(app)
    login_user(alice, "alice")
    assert alice.get("/e/acct/questions/1").status_code == 404  # чужой автор
    outsider = TestClient(app)
    db.create_user("carol", A.hash_password("1234"))
    login_user(outsider, "carol")
    assert outsider.get("/e/acct/questions").status_code == 403
    db.update_event("acct", intake_open=0)
    page = alice.get("/e/acct/questions")
    assert page.status_code == 200 and "только для чтения" in page.text
    r = alice.get("/e/acct/questions/new", follow_redirects=False)
    assert r.status_code == 303
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = alice.post("/e/acct/questions/1/delete", data={"_csrf": token}, follow_redirects=False)
    assert r.status_code == 303 and db.get_question("acct", "bob", 1) is not None


def test_images_validation_quota_and_removal(world, monkeypatch):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    r = post_question(
        user,
        question_md="С картинкой",
        answer_md="Ответ",
        question_image=png_bytes((0, 255, 0)),
    )
    assert r.status_code == 303, r.text
    row = db.get_question("acct", "alice", 1)
    assert row["question_image"] and (settings.data_dir / row["question_image"]).is_file()
    # неверный формат
    r = post_question(
        user,
        question_md="Плохая",
        answer_md="Ответ",
        question_image=b"not an image",
    )
    assert r.status_code == 400 and db.count_questions("acct", "alice") == 1
    # квота
    monkeypatch.setattr(I, "UPLOAD_QUOTA_BYTES", 100)
    r = post_question(
        user,
        question_md="Квота",
        answer_md="Ответ",
        question_image=png_bytes(),
    )
    assert r.status_code == 400 and "квота" in r.text
    monkeypatch.undo()
    # замена картинки удаляет старый файл
    old = row["question_image"]
    token = user_csrf(user, "/e/acct/questions/1")
    r = user.post(
        "/e/acct/questions/1",
        data={"question_md": "С картинкой", "answer_md": "Ответ", "time_sec": "", "_csrf": token},
        files={"question_image": ("q.png", png_bytes((0, 0, 255)), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert not (settings.data_dir / old).exists()


def test_build_questions_from_db_and_atomicity(world):
    client, db, settings = world
    add_member(db, "alice", min_q=1, max_q=5)
    add_member(db, "bob", min_q=1, max_q=5)
    db.upsert_question("acct", "alice", 1, question_md="Вопрос А", answer_md="Ответ А", time_sec=60)
    report = service.build_questions_from_db(settings, db, "acct")
    assert report["ok"], report
    assert any(w["id"] == "bob" for w in report["warnings"])
    data = json.loads((settings.events_dir / "acct" / "questions.json").read_text(encoding="utf-8"))
    assert data["authors"] == ["alice"]
    assert data["questions"][0]["id"] == "alice-1"
    assert (settings.events_dir / "acct" / "fallback" / "acct_game.html").is_file()
    # атомарность: пустой ответ не должен ломать существующий файл
    before = (settings.events_dir / "acct" / "questions.json").read_bytes()
    db.upsert_question("acct", "alice", 2, question_md="Плохой", answer_md="")
    report = service.build_questions_from_db(settings, db, "acct")
    assert not report["ok"]
    assert (settings.events_dir / "acct" / "questions.json").read_bytes() == before
    # повторное открытие и закрытие
    db.delete_question("acct", "alice", 2)
    db.update_event("acct", intake_open=1)
    token = re.findall(
        r'name="_csrf" value="([^"]+)"', client.get("/admin/events/acct?tab=questions").text
    )[0]
    r = client.post(
        "/admin/events/acct/intake/close", data={"_csrf": token}, follow_redirects=False
    )
    assert r.status_code == 303 and db.get_event("acct")["intake_open"] == 0


def test_admin_close_open_rebuild_and_preview(world):
    client, db, settings = world
    add_member(db, "alice", min_q=1)
    db.upsert_question(
        "acct", "alice", 1, question_md="Вопрос", answer_md="СекретныйОтвет", time_sec=60
    )
    tab = "/admin/events/acct?tab=questions"
    assert "Если вы играете" in client.get(tab).text
    preview = client.get("/admin/events/acct/questions-preview")
    assert "СекретныйОтвет" not in preview.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', preview.text)[0]
    r = client.post(
        "/admin/events/acct/preview/unlock", data={"_csrf": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "СекретныйОтвет" in client.get("/admin/events/acct/questions-preview").text
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get(tab).text)[0]
    r = client.post(
        "/admin/events/acct/intake/close", data={"_csrf": token}, follow_redirects=False
    )
    assert r.status_code == 303 and db.get_event("acct")["intake_open"] == 0
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get(tab).text)[0]
    r = client.post(
        "/admin/events/acct/intake/rebuild", data={"_csrf": token}, follow_redirects=False
    )
    assert r.status_code == 303
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get(tab).text)[0]
    r = client.post("/admin/events/acct/intake/open", data={"_csrf": token}, follow_redirects=False)
    assert r.status_code == 303 and db.get_event("acct")["intake_open"] == 1


def test_preview_returns_both_views_without_db_changes(world):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    token = user_csrf(user)
    r = user.post(
        "/e/acct/questions/preview",
        data={
            "question_md": "Длинный **вопрос**",
            "answer_md": "Ответ",
            "accepted_md": "вариант",
            "comment_md": "комментарий",
            "time_sec": "60",
            "_csrf": token,
        },
    )
    assert r.status_code == 200, r.text
    assert 'data-view="question"' in r.text and 'data-view="review"' in r.text
    assert "Длинный" in r.text and "Ответ" in r.text
    assert db.count_questions("acct", "alice") == 0


def test_jpeg_suffix_is_accepted(world):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), (200, 10, 10)).save(buf, "JPEG")
    token = user_csrf(user)
    r = user.post(
        "/e/acct/questions/new",
        data={"question_md": "JPEG", "answer_md": "Ответ", "_csrf": token},
        files={"question_image": ("photo.jpeg", buf.getvalue(), "image/jpeg")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    row = db.get_question("acct", "alice", 1)
    assert row["question_image"].endswith(".jpg")
    assert (settings.data_dir / row["question_image"]).is_file()


def test_rebuild_rejected_outside_setup(world):
    client, db, settings = world
    add_member(db, "alice")
    db.upsert_question("acct", "alice", 1, question_md="Вопрос", answer_md="Ответ")
    report = service.build_questions_from_db(settings, db, "acct")
    assert report["ok"], report
    path = settings.events_dir / "acct" / "questions.json"
    before = path.read_bytes()
    db.save_game("acct", phase="READY", round=1, pos=None, step=0, version=1)
    token = re.findall(
        r'name="_csrf" value="([^"]+)"', client.get("/admin/events/acct?tab=questions").text
    )[0]
    r = client.post(
        "/admin/events/acct/intake/rebuild",
        data={"_csrf": token},
        follow_redirects=True,
    )
    assert "Сначала сбросьте игру" in r.text
    assert path.read_bytes() == before


def test_pages_before_first_build_and_reset(world):
    client, db, settings = world
    page = client.get("/e/acct/host")
    assert page.status_code == 200 and "Вопросы ещё собираются" in page.text
    page = client.get("/e/acct/tv")
    assert page.status_code == 200 and "Вопросы ещё собираются" in page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post("/e/acct/host/cmd/start_game", data={}, headers={"X-CSRF-Token": token})
    assert r.status_code == 409 and "собираются" in r.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin/events/acct").text)[0]
    r = client.post("/admin/events/acct/reset", data={"_csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    assert db.load_game("acct")["phase"] == "SETUP"


def test_delete_event_removes_uploads(world):
    client, db, settings = world
    add_member(db, "alice")
    path = settings.data_dir / "uploads" / "acct" / "alice" / ("a" * 32 + ".png")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    service.delete_event(db, settings.events_dir, "acct", settings.data_dir)
    assert not (settings.data_dir / "uploads" / "acct").exists()
    service.create_accounts_event(db, settings.events_dir, "acct", name="Аккаунты")
    assert I.quota_used(settings, "acct", "alice") == 0


def test_read_limited_stops_at_limit():
    import asyncio

    from fastapi import HTTPException

    from app.main import read_limited

    class Fake:
        def __init__(self, data):
            self.data = data
            self.pos = 0

        async def read(self, size=-1):
            chunk = self.data[self.pos : self.pos + size]
            self.pos += len(chunk)
            return chunk

    fake = Fake(b"x" * (I.MAX_IMAGE_BYTES + 2))
    # в отдельном потоке: в воркере xdist после Playwright в главном потоке уже крутится loop
    caught: dict = {}

    def runner():
        try:
            asyncio.run(read_limited(fake, I.MAX_IMAGE_BYTES + 1, "big"))
        except BaseException as e:  # noqa: BLE001 — проверяем именно HTTPException
            caught["exc"] = e

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join()
    assert isinstance(caught.get("exc"), HTTPException)
    assert caught["exc"].status_code == 413
    assert fake.pos <= I.MAX_IMAGE_BYTES + 1 + 64 * 1024


def test_preview_remove_image_and_escape_error(world, monkeypatch):
    client, db, settings = world
    add_member(db, "alice")
    user = TestClient(app)
    login_user(user, "alice")
    token = user_csrf(user)
    r = user.post(
        "/e/acct/questions/preview",
        data={"question_md": "Вопрос", "answer_md": "Ответ", "_csrf": token},
    )
    assert r.status_code == 200
    token = user_csrf(user)
    r = user.post(
        "/e/acct/questions/preview",
        data={
            "question_md": "Вопрос",
            "answer_md": "Ответ",
            "remove_question_image": "1",
            "remove_answer_image": "1",
            "_csrf": token,
        },
    )
    assert r.status_code == 200 and 'src="data:image' not in r.text

    def broken(*args, **kwargs):
        raise I.IntakeError("<script>alert(1)</script>")

    monkeypatch.setattr(I, "validate_image", broken)
    token = user_csrf(user)
    r = user.post(
        "/e/acct/questions/preview",
        data={"question_md": "Вопрос", "answer_md": "Ответ", "_csrf": token},
        files={"question_image": ("x.png", b"bad", "image/png")},
    )
    assert r.status_code == 400
    assert "&lt;script&gt;" in r.text and "<script>" not in r.text


def test_build_warns_when_fallback_fails(world, monkeypatch):
    client, db, settings = world
    add_member(db, "alice")
    db.upsert_question("acct", "alice", 1, question_md="Вопрос", answer_md="Ответ")

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.fallback.ensure_fallback", broken)
    report = service.build_questions_from_db(settings, db, "acct")
    assert report["ok"] is True
    assert any("резервный комплект не пересоздан" in w["problem"] for w in report["warnings"])
    assert (settings.events_dir / "acct" / "questions.json").is_file()


def test_shift_questions_repeated(world):
    client, db, settings = world
    add_member(db, "alice")
    for idx in range(1, 5):
        db.upsert_question("acct", "alice", idx, question_md=f"В{idx}", answer_md="О")
    db.delete_question("acct", "alice", 2)
    db.shift_questions("acct", "alice", 2)
    db.delete_question("acct", "alice", 1)
    db.shift_questions("acct", "alice", 1)
    assert [q["idx"] for q in db.list_questions("acct", "alice")] == [1, 2]


def test_move_question_up_down_edges_and_guards(world):
    """Порядок вопросов автора: ↑/↓ через /move, крайние, пропуски idx, чужой, приём, игра."""
    client, db, settings = world
    add_member(db, "alice")
    add_member(db, "bob")
    for idx in (1, 2, 3):
        db.upsert_question("acct", "alice", idx, question_md=f"В{idx}", answer_md="О", time_sec=60)
    db.upsert_question("acct", "bob", 1, question_md="Боб", answer_md="О", time_sec=60)
    user = TestClient(app)
    login_user(user, "alice")
    token = user_csrf(user, "/e/acct/questions")

    def move(idx, direction, csrf=None):
        return user.post(
            f"/e/acct/questions/{idx}/move",
            data={"dir": direction, "_csrf": csrf or token},
            follow_redirects=False,
        )

    # вниз: 1 ↔ 2 (idx 2 — «В1», idx 1 — «В2»)
    r = move(1, "down")
    assert r.status_code == 303 and r.headers["location"].endswith("/questions#q2")
    assert db.get_question("acct", "alice", 2)["question_md"] == "В1"
    assert db.get_question("acct", "alice", 1)["question_md"] == "В2"
    # ещё вниз: 2 ↔ 3
    r = move(2, "down")
    assert r.headers["location"].endswith("/questions#q3")
    assert db.get_question("acct", "alice", 3)["question_md"] == "В1"
    assert db.get_question("acct", "alice", 2)["question_md"] == "В3"
    # крайние: последний вниз и первый вверх — без изменений
    assert move(3, "down").headers["location"].endswith("/questions#q3")
    assert move(1, "up").headers["location"].endswith("/questions#q1")
    assert db.get_question("acct", "alice", 3)["question_md"] == "В1"
    # пропуск в нумерации после удаления: сосед — ближайший по списку
    db.delete_question("acct", "alice", 1)  # остались idx 2 (В3), 3 (В1)
    assert move(3, "up").status_code == 303
    assert db.get_question("acct", "alice", 2)["question_md"] == "В1"
    assert db.get_question("acct", "alice", 3)["question_md"] == "В3"
    # список: позиции 1..N, а не сырой idx
    page = user.get("/e/acct/questions").text
    assert page.count('data-label="№" class="num">') == 2
    assert '<span class="qnum-n">1</span>' in page and '<span class="qnum-n">2</span>' in page
    assert '<span class="qnum-n">3</span>' not in page
    assert 'action="/e/acct/questions/2/move"' in page
    assert page.count('aria-label="Выше"') == 2 and page.count('aria-label="Ниже"') == 2
    assert "Порядок</th>" not in page  # отдельной колонки больше нет
    # чужой вопрос и неизвестный
    r = user.post(
        "/e/acct/questions/1/move", data={"dir": "up", "_csrf": token}, follow_redirects=True
    )
    assert "Вопрос не найден" in r.text
    assert db.get_question("acct", "bob", 1)["question_md"] == "Боб"
    # закрытый приём
    db.update_event("acct", intake_open=0)
    r = move(2, "down")
    closed = user.get("/e/acct/questions").text
    assert r.status_code == 303 and "приём вопросов закрыт" in closed
    assert 'aria-label="Выше"' not in closed and '<span class="qnum-n">1</span>' in closed
    # shuffle: номера без стрелок
    db.update_event("acct", intake_open=1)
    db.update_event("acct", round_mode="shuffle")
    shuffled = user.get("/e/acct/questions").text
    assert 'aria-label="Ниже"' not in shuffled and "меняется стрелками" not in shuffled
    db.update_event("acct", round_mode="by_order")
    # начатая игра (есть ответы) — отказ даже при открытом приёме
    db.update_event("acct", intake_open=1)
    db.set_answer("acct", "u1-1", 1, "ответ")
    r = move(2, "down")
    assert "игра уже началась" in user.get("/e/acct/questions").text
    assert db.get_question("acct", "alice", 2)["question_md"] == "В1"


def test_questions_list_shuffle_mode_hint(world):
    client, db, settings = world
    add_member(db, "alice")
    db.upsert_question("acct", "alice", 1, question_md="В", answer_md="О", time_sec=60)
    user = TestClient(app)
    login_user(user, "alice")
    page = user.get("/e/acct/questions")
    assert "Перемешать вопросы каждого автора" not in page.text
    db.update_event("acct", round_mode="shuffle")
    page = user.get("/e/acct/questions")
    assert "Админ включил перемешивание" in page.text and "/move" not in page.text


def test_build_questions_from_db_is_byte_identical(world):
    """Регрессия: после выделения compile_questions questions.json побайтно тот же, assets те же."""

    client, db, settings = world
    add_member(db, "alice")
    db.upsert_question(
        "acct",
        "alice",
        1,
        question_md="В **жирный**",
        answer_md="О",
        accepted_md="а\nб",
        comment_md="К",
        time_sec=45,
    )
    db.upsert_question("acct", "alice", 2, question_md="Второй", answer_md="О2", time_sec=60)
    assert service.build_questions_from_db(settings, db, "acct")["ok"]
    qjson = (settings.events_dir / "acct" / "questions.json").read_bytes()
    report = service.build_questions_from_db(settings, db, "acct")
    assert report["ok"]
    assert (settings.events_dir / "acct" / "questions.json").read_bytes() == qjson
    payload = json.loads(qjson)
    assert payload["questions"][0]["accepted_html"] == "<ul>\n<li>а</li>\n<li>б</li>\n</ul>"
    assert payload["questions"][0]["time_sec"] == 45 and "round_mode" not in payload


def test_admin_settings_round_mode_and_fallback_rounds(world):
    """Селект в настройках сохраняет режим (только в SETUP); fallback получает раунды по режиму."""
    client, db, settings = world
    add_member(db, "alice")
    add_member(db, "bob")
    for a in ("alice", "bob"):
        for i in (1, 2):
            db.upsert_question("acct", a, i, question_md=f"{a}{i}", answer_md="О", time_sec=60)
    page = client.get("/admin/events/acct?tab=settings")
    assert "Порядок вопросов по раундам" in page.text
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/admin/events/acct/settings",
        data={"name": "Аккаунты", "min_round_size": "2", "round_mode": "shuffle", "_csrf": token},
        follow_redirects=False,
    )
    assert r.status_code == 303 and db.get_event("acct")["round_mode"] == "shuffle"
    assert "Неизвестный режим" not in client.get("/admin/events/acct?tab=settings").text
    client.post(
        "/admin/events/acct/intake/close",
        data={"_csrf": re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]},
    )
    from app.fallback import ensure_fallback

    ev = db.get_event("acct")
    kit = ensure_fallback(settings, ev, db).read_text(encoding="utf-8")
    assert kit.count('"round":1,') == 2  # два вопроса первого раунда
    # начатая игра: режим не меняется
    db.save_game("acct", phase="Q_DISCUSS", round=1, pos=1, step=0, version=3)
    db.set_answer("acct", "alice-1", 1, "x")
    token = re.findall(r'name="_csrf" value="([^"]+)"', client.get("/admin").text)[0]
    r = client.post(
        "/admin/events/acct/settings",
        data={"name": "Аккаунты", "min_round_size": "2", "round_mode": "by_order", "_csrf": token},
        follow_redirects=True,
    )
    assert "Игра уже началась" in r.text or "только в фазе подготовки" in r.text
    assert db.get_event("acct")["round_mode"] == "shuffle"
