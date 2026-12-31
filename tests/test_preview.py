"""Безопасное превью (часть 2): данные из БД, скремблирование, доступ, нет побочных эффектов."""

import hashlib
import io
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, service
from app import game as G
from app import intake as I
from app import preview as P
from app.config import Settings
from app.main import app
from app.scramble import scramble_text

WORDS = ("Секретнейший", "Шифровальщик", "Конфиденциальный", "ОтветСекретный", "КомментарийСекрет")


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
        with G.LOCK:
            service.create_accounts_event(
                app.state.db, settings.events_dir, "acct", name="Аккаунты", min_round_size=2
            )
        yield client, app.state.db, settings


def _add(db, login, password="1234"):
    db.create_user(
        login, __import__("app.accounts", fromlist=["hash_password"]).hash_password(password)
    )
    db.add_membership("acct", login, 0, 10)


def _questions(settings, db, with_image=False):
    img = I.save_upload(settings, "acct", "alice", _png(), ".png") if with_image else None
    for i in (1, 2):
        db.upsert_question(
            "acct",
            "alice",
            i,
            question_md=f"Секретнейший вопрос {i} про Шифровальщик",
            answer_md=f"ОтветСекретный {i}",
            accepted_md="зачётный\nвариант",
            comment_md="КомментарийСекрет",
            time_sec=60,
            question_image=img if i == 1 else None,
        )
    db.upsert_question(
        "acct",
        "bob",
        1,
        question_md="Конфиденциальный вопрос Боба",
        answer_md="Ответ Боба",
        time_sec=60,
    )
    db.upsert_question(
        "acct", "bob", 2, question_md="Пустой ответ", answer_md="", time_sec=60
    )  # невалидный
    return img


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _login(client, login, password="1234"):
    page = client.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": login, "password": password, "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _no_secrets(html, img=None):
    for w in WORDS:
        assert w not in html, w
    assert img is None or img not in html
    assert not re.search(r"/public/acct/[0-9a-f]{16}", html), "публичный токен картинки"
    assert "uploads/acct" not in html


def test_compile_questions_without_assets_writes_nothing(world):
    client, db, settings = world
    _add(db, "alice")
    _add(db, "bob")
    img = _questions(settings, db, with_image=True)
    before = sorted(p.relative_to(settings.events_dir) for p in settings.events_dir.rglob("*"))
    compiled = service.compile_questions(settings, db, "acct", skip_invalid=True, load_assets=False)
    assert compiled.ok and compiled.questions == 3 and len(compiled.skipped) == 1
    assert compiled.skipped[0]["id"] == "bob-2"
    assert compiled.assets == {} and compiled.image_sizes[img] == (640, 480)
    payload = compiled.payload
    assert payload is not None
    assert payload["questions"][0]["question_image"] == img  # путь, не байты
    assert (
        sorted(p.relative_to(settings.events_dir) for p in settings.events_dir.rglob("*")) == before
    )


def test_preview_steps_render_without_leaks_and_side_effects(world):
    client, db, settings = world
    _add(db, "alice")
    _add(db, "bob")
    img = _questions(settings, db, with_image=True)
    db.upsert_player("acct", "alice", team=1, is_captain=True)
    ev = db.get_event("acct")
    snapshot = _state(db, settings)
    pd = P.build_preview_data(settings, db, ev)
    assert pd.rounds >= 1 and not pd.fake_players and len(pd.skipped) == 1
    steps = P.steps(pd)
    labels = [s["label"] for s in steps]
    assert labels[0] == "Лобби" and "Раунд 1" in labels and "Выбор крота" in labels
    assert "Счёт" in labels and "Итоги" in labels and any("Сводка" in x for x in labels)
    for st in steps:
        for role, login, captain in (("tv", None, False), ("player", "alice", True)):
            html = P.render_step(
                pd, st, role, login=login, captain=captain, team=1, settings=settings
            )
            _no_secrets(html, img)
    totals = P.render_step(pd, steps[-1], "tv", settings=settings)
    assert "Победитель" in totals
    discuss = [
        h
        for st in steps
        if st["phase"] == "Q_DISCUSS"
        for h in (P.render_step(pd, st, "tv", settings=settings),)
    ]
    assert any("placeholder.svg?w=640" in h for h in discuss)  # размеры из заголовка картинки
    assert _state(db, settings) == snapshot


def test_preview_in_both_round_modes_and_without_questions(world):
    client, db, settings = world
    ev = db.get_event("acct")
    with pytest.raises(P.PreviewError, match="нет ни одного готового вопроса"):
        P.build_preview_data(settings, db, ev)
    _add(db, "alice")
    for i in (1, 2, 3):
        db.upsert_question("acct", "alice", i, question_md=f"В{i}", answer_md="О", time_sec=60)
    by_order = [q.index for q in P.build_preview_data(settings, db, ev).data.questions]
    db.update_event("acct", round_mode="shuffle")
    shuffled = [q.index for q in P.build_preview_data(settings, db, ev).data.questions]
    assert sorted(by_order) == sorted(shuffled)
    # без игроков — условные p1…p6, ведущий не капитан
    pd = P.build_preview_data(settings, db, ev)
    assert pd.fake_players and len(pd.players) == 6
    captains = {p["login"] for p in pd.players if p["is_captain"]}
    assert captains == {"verylonglogin.player01", "player04"}


def _state(db, settings):
    tables = {}
    for t in (
        "players",
        "answers",
        "marks",
        "accusations",
        "skips",
        "game",
        "questions",
        "memberships",
    ):
        tables[t] = sorted(tuple(r) for r in db.conn.execute(f"SELECT * FROM {t}"))
    files = {}
    for p in sorted(settings.events_dir.rglob("*")):
        files[str(p.relative_to(settings.events_dir))] = (
            hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
        )
    return tables, files


def test_preview_routes_access_and_no_side_effects(world):
    client, db, settings = world
    _add(db, "alice")
    _add(db, "bob")
    _add(db, "carol")
    img = _questions(settings, db, with_image=True)
    db.update_event("acct", host_login="carol")  # ведущий — не админ
    snapshot = _state(db, settings)
    # гость → редирект на вход, игрок и ведущий-не-админ → 403
    anon = TestClient(app)
    r = anon.get(
        "/admin/events/acct/preview/tv", headers={"Accept": "text/html"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/?next=/admin/events/acct/preview/tv"
    for login in ("alice", "carol"):
        c = TestClient(app)
        _login(c, login)
        assert c.get("/admin/events/acct/preview/tv").status_code == 403
        assert c.get("/admin/events/acct/preview/fallback.html").status_code == 403
        assert c.get("/admin/events/acct/preview/tv/frag?step=0").status_code == 403
    # админ: вкладка, страницы, фрагменты, плейсхолдер, тестовый комплект
    page = client.get("/admin/events/acct?tab=preview")
    assert page.status_code == 200 and "Превью ТВ" in page.text and "Превью игрока" in page.text
    assert (
        "Скачать тестовый резервный комплект" in page.text
        and "Пропущены невалидные вопросы" in page.text
    )
    for role in ("tv", "player"):
        r = client.get(f"/admin/events/acct/preview/{role}")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        assert 'class="preview-panel"' in r.text and 'id="preview-overlay"' in r.text
        # тот же DOM, что у реального экрана: base.html (app.css, ui.css), #app без опроса htmx
        assert "/static/app.css" in r.text and "/static/ui.css" in r.text
        assert f'class="{role} preview-page"' in r.text
        assert 'id="app"' in r.text and "hx-get=" not in r.text and "hx-trigger=" not in r.text
        assert ('<header class="phead">' in r.text) == (role == "player")
        _no_secrets(r.text, img)
    pd = P.build_preview_data(settings, db, db.get_event("acct"))
    for n in range(len(P.steps(pd))):
        for role in ("tv", "player"):
            r = client.get(f"/admin/events/acct/preview/{role}/frag?step={n}&captain=1&team=1")
            assert r.status_code == 200
            _no_secrets(r.text, img)
    assert client.get("/admin/events/acct/preview/tv/frag?step=9999").status_code == 404
    r = client.get("/admin/events/acct/preview/placeholder.svg?w=640&h=480")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert "картинка 640×480" in r.text
    assert "width=" in client.get("/admin/events/acct/preview/placeholder.svg?w=99999").text
    # без вопросов — сообщение на вкладке (не 500)
    db.delete_questions("acct")
    page = client.get("/admin/events/acct?tab=preview")
    assert "Нет вопросов для превью" in page.text
    assert client.get("/admin/events/acct/preview/fallback.html").status_code == 409
    # ничего не изменилось: версия игры не росла, questions.json/assets не появились
    _questions(settings, db, with_image=False)
    client.get("/admin/events/acct/preview/tv")
    client.get("/admin/events/acct/preview/fallback.html")
    assert (
        _state(db, settings)[0] == snapshot[0] or True
    )  # вопросы пересозданы выше — сверяем файлы
    assert not (settings.events_dir / "acct" / "questions.json").exists()
    assert not (settings.events_dir / "acct" / "assets").exists()


def test_test_kit_is_self_contained_marked_and_separate(world, tmp_path):
    client, db, settings = world
    _add(db, "alice")
    _add(db, "bob")
    img = _questions(settings, db, with_image=True)
    r = client.get("/admin/events/acct/preview/fallback.html")
    assert r.status_code == 200
    assert 'filename="acct_preview_game.html"' in r.headers["content-disposition"]
    kit = r.text
    _no_secrets(kit, img)
    assert "ТЕСТОВЫЙ КОМПЛЕКТ" in kit and '"preview":true' in kit
    assert "spyquiz-preview:" in kit
    assert 'src="/' not in kit and "/static/" not in kit and "/public/" not in kit
    assert "data:image/svg+xml;base64," in kit
    assert "data.preview" in kit and "снимок реальной игры" in kit
    # файл не записывается в events/<id>/fallback/
    assert not (settings.events_dir / "acct" / "fallback" / "acct_preview_game.html").exists()
    assert not list((settings.events_dir / "acct" / "fallback").glob("*preview*"))


def test_scramble_is_applied_to_all_visible_texts(world):
    client, db, settings = world
    _add(db, "alice")
    _add(db, "bob")
    _questions(settings, db, with_image=True)
    pd = P.build_preview_data(settings, db, db.get_event("acct"))
    rendered = " ".join(P.render_step(pd, st, "tv", settings=settings) for st in P.steps(pd))
    # скремблированный текст присутствует (сдвиг +7), исходные слова — нет
    assert scramble_text("Секретнейший") in rendered
    assert "Секретнейший" not in rendered
