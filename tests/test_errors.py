"""Ошибки и опрос (этап 10): HTML-страницы ошибок, редиректы, htmx-ответы, сборка вопросов."""

import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app import accounts as A
from app import config, service
from app import game as G
from app.config import Settings
from app.main import app

HTML = {"Accept": "text/html,application/xhtml+xml"}


def write_questions(settings):
    """Минимальный questions.json, чтобы пульт и скачиваемые ответы работали."""
    import json

    payload = {
        "event": "Аккаунты",
        "authors": ["alice"],
        "questions": [
            {
                "id": "alice-1",
                "author": "alice",
                "index": 1,
                "question_html": "<p>Вопрос</p>",
                "answer_html": "<p>Ответ</p>",
                "time_sec": 60,
            }
        ],
    }
    folder = settings.events_dir / "acct"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "questions.json").write_text(json.dumps(payload), encoding="utf-8")
    service._clear_caches()


def _csrf_of(client, path="/admin"):
    page = client.get(path)
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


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
        assert (
            client.post(
                "/login",
                data={
                    "login": "admin",
                    "password": "secret",
                    "_csrf": token,
                    "next": "/admin",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        with G.LOCK:
            service.create_accounts_event(
                app.state.db, settings.events_dir, "acct", name="Аккаунты", min_round_size=2
            )
        yield client, app.state.db, settings


def test_html_error_page_for_browser_and_json_for_htmx(world):
    client, db, settings = world
    anon = TestClient(app)
    r = anon.get("/e/nope/tv", headers=HTML)
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]
    assert "Не найдено" in r.text and "На главную" in r.text and "Войти" in r.text
    assert "мероприятие не найдено" in r.text
    assert "/admin" not in r.text  # страница ошибки гостя не знает про админку
    r = client.get("/e/nope/tv", headers={"HX-Request": "true"})
    assert r.status_code == 404 and r.json() == {"detail": "мероприятие не найдено"}
    r = client.get("/e/nope/tv/frag", headers=HTML)  # опрос — всегда без HTML-страницы
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")


def test_not_member_and_totals_messages(world):
    client, db, settings = world
    db.create_user("carol", A.hash_password("x"))
    carol = TestClient(app)
    page = carol.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    carol.post(
        "/login",
        data={"login": "carol", "password": "x", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    r = carol.get("/e/acct/play", headers=HTML)
    assert r.status_code == 403
    assert "Вас нет в списке участников этого мероприятия" in r.text
    assert "Обратитесь к организатору" in r.text
    # без questions.json скачивание итогов — понятная ошибка, не 500
    r = client.get("/e/acct/host/totals.csv", headers=HTML)
    assert r.status_code == 409 and "Вопросы ещё собираются" in r.text
    write_questions(settings)
    r = client.get("/e/acct/host/totals.csv", headers=HTML)
    assert r.status_code == 409 and "Итоги ещё не готовы" in r.text


def test_htmx_requests_without_session_get_redirect_header(world):
    client, db, settings = world
    anon = TestClient(app)
    r = anon.get("/e/acct/play/frag?v=0", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401
    assert unquote(r.headers["hx-redirect"]) == "/?next=/e/acct/play"  # страница, не URL опроса
    r = anon.get("/e/acct/host/frag?v=0", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["hx-redirect"].startswith("/?next=/e/acct/host")
    # обычный браузерный запрос — редирект 303 на вход с путём
    r = anon.get("/e/acct/play", headers=HTML, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?next=/e/acct/play"


def test_fallback_regen_returns_fragment_for_htmx(world):
    client, db, settings = world
    write_questions(settings)
    token = _csrf_of(
        client, "/admin"
    )  # пульт без вопросов показывает «собираются» — токен из админки
    r = client.post(
        "/e/acct/host/fallback",
        headers={"X-CSRF-Token": token, "HX-Request": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 200 and r.text.lstrip().startswith('<div id="app"')
    assert "<html" not in r.text and "Создать комплект (черновик)" in r.text  # приём открыт
    r = client.post(
        "/e/acct/host/fallback", headers={"X-CSRF-Token": token}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/e/acct/host"


def test_tv_and_frag_show_collecting_until_questions_exist(world):
    client, db, settings = world
    page = client.get("/e/acct/tv", headers=HTML)
    assert page.status_code == 200 and "Вопросы ещё собираются" in page.text
    assert 'http-equiv="refresh" content="5"' in page.text
    frag = client.get("/e/acct/tv/frag?v=0")
    assert frag.status_code == 200 and "Вопросы ещё собираются" in frag.text
    host = client.get("/e/acct/host", headers=HTML)
    assert host.status_code == 200 and "Вопросы ещё собираются" in host.text
    # битый questions.json — тоже не 500
    (settings.events_dir / "acct" / "questions.json").write_text("{not json", encoding="utf-8")
    service._clear_caches()
    assert "Вопросы ещё собираются" in client.get("/e/acct/tv", headers=HTML).text
    assert "Вопросы ещё собираются" in client.get("/e/acct/tv/frag?v=0").text


def test_validation_error_page_for_html(world):
    client, db, settings = world
    r = client.get("/e/acct/questions/notanumber", headers=HTML)
    assert r.status_code == 422 and "Некорректные данные" in r.text
    assert "Проверьте поля формы" in r.text


def test_fallback_kit_routes_before_questions_exist(world):
    """Мероприятие с открытым приёмом (нет questions.json): комплект собирается черновиком
    из готовых вопросов; без единого валидного вопроса — понятный отказ, а не 500/409-страница."""
    client, db, settings = world
    path = "/admin/events/acct?tab=fallback"
    # вопросов нет вообще: создание — flash с причиной, скачивание — 409 HTML с текстом
    r = client.post(
        "/admin/events/acct/fallback",
        data={"_csrf": _csrf_of(client, path)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get(path)
    assert "Комплект не создан" in page.text and "нечего собирать" in page.text
    r = client.get("/admin/events/acct/fallback/game.html", headers=HTML)
    assert r.status_code == 409 and "нечего собирать" in r.text
    assert not (settings.events_dir / "acct" / "questions.json").is_file()
    # добавили вопросы (один — с пустым ответом): черновик собирается, невалидный пропущен
    db.upsert_question("acct", "admin", 1, question_md="В", answer_md="О", time_sec=60)
    db.upsert_question("acct", "admin", 2, question_md="Пусто", answer_md="", time_sec=60)
    r = client.post(
        "/admin/events/acct/fallback",
        data={"_csrf": _csrf_of(client, path)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get(path)
    assert "Резервный комплект пересоздан" in page.text
    assert "(черновик)" in page.text and "Черновик: 1 вопросов от 1 авторов" in page.text
    assert "пропущено вопросов: 1" in page.text
    r = client.get("/admin/events/acct/fallback/game.html")
    assert r.status_code == 200 and r.content.startswith(b"<!doctype html")
    assert b'"draft":{"questions":1' in r.content
    assert not (settings.events_dir / "acct" / "questions.json").is_file()  # игра не затронута
    assert not (settings.events_dir / "acct" / "assets").exists()
    # пульт: страница «Вопросы ещё собираются» (questions.json нет) — создание черновика обычным
    # POST даёт flash, htmx-запрос — фрагмент пульта собрать нельзя, но ошибок нет
    token = _csrf_of(client, "/admin")
    r = client.post("/e/acct/host/fallback", headers={"X-CSRF-Token": token}, follow_redirects=True)
    assert r.status_code == 200 and "Вопросы ещё собираются" in r.text
    # после закрытия приёма — чистовой режим: плашки нет, _draft.json удалён
    db.delete_question("acct", "admin", 2)
    client.post("/admin/events/acct/intake/close", data={"_csrf": _csrf_of(client, path)})
    page = client.get(path)
    assert "(черновик)" not in page.text and "Скачать HTML" in page.text
    r = client.get("/admin/events/acct/fallback/game.html")
    assert r.status_code == 200 and b'"draft":null' in r.content
    assert not (settings.events_dir / "acct" / "fallback" / "acct_draft.json").exists()
