"""E2E (этап 4): лобби — команда выбирается селектором, капитаны видны на ТВ и у игроков."""

import re

import pytest

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")


HEADER = "document.querySelector('#app .phead').textContent"
LOBBY = "document.querySelector('.stage.lobby').textContent"


def _wait_text(page, expr, text):
    page.wait_for_function(f"{expr}.includes({text!r})")


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def test_lobby_assign_team_by_select_and_captains_visible(server, browser_type):
    base = server["base"]
    r = admin_post(
        server,
        "/admin/events/mock/members/bulk",
        {"logins": "late", "min_questions": "0", "max_questions": "1"},
    )
    assert r.status_code == 200, r.text
    match = re.search(r'data-password="([^"]+)"', r.text)
    assert match is not None, r.text[:300]
    password = match.group(1)

    tv_ctx = browser_type.new_context(viewport={"width": 1280, "height": 720})
    tv = tv_ctx.new_page()
    tv.set_default_timeout(12000)
    tv.goto(f"{base}/e/mock/tv")
    lobby = tv.locator(".stage.lobby")
    lobby.wait_for()
    assert "★ u1 · капитан" in lobby.inner_text() and "★ u2 · капитан" in lobby.inner_text()
    assert "late" in lobby.inner_text()  # игрок появился в «Вошли»

    late_ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    late = late_ctx.new_page()
    late.set_default_timeout(12000)
    _login_user(late, base, "late", password)
    late.goto(f"{base}/e/mock/play")
    header = late.locator("#app .phead")
    header.wait_for()
    assert "Ожидайте распределения" in header.inner_text()
    assert "★ u1 · капитан" in late.locator(".stage.lobby").inner_text()

    host_ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    host = host_ctx.new_page()
    host.set_default_timeout(12000)
    host.goto(f"{base}/?next=/admin")
    host.fill("#login", "admin")
    host.fill("#password", "secret")
    host.get_by_role("button", name="Войти").click()
    host.wait_for_url(f"{base}/admin")
    host.goto(f"{base}/e/mock/host")
    row = host.locator("tr", has_text="late").first
    assert row.get_by_role("button", name="В команду").count() == 0
    before = host.evaluate("() => document.querySelector('#app').dataset.version")
    row.locator("select[name=team]").select_option("1")
    host.wait_for_function(
        "(v) => document.querySelector('#app').dataset.version !== v", arg=before
    )
    assert host.locator(".host-error").count() == 0
    # шапка игрока обновилась опросом: команда появилась, плашка ушла
    _wait_text(late, HEADER, "Команда 1")
    assert "Ожидайте распределения" not in late.locator("#app .phead").inner_text()
    assert "Команда 1" in late.locator("#app .phead").inner_text()
    # капитан через кнопку с понятной подписью
    row = host.locator("tr", has_text="late").first
    before = host.evaluate("() => document.querySelector('#app').dataset.version")
    row.get_by_role("button", name="Сделать капитаном").click()
    host.wait_for_function(
        "(v) => document.querySelector('#app').dataset.version !== v", arg=before
    )
    late_row = host.locator("tr", has_text="late").first
    assert late_row.get_by_role("button", name="Капитан ✓").count() == 1
    _wait_text(late, HEADER, "капитан")
    _wait_text(tv, LOBBY, "late · капитан")
    assert "late · капитан" in tv.locator(".stage.lobby").inner_text()
    # сервер один на сессию: возвращаем капитана u1, чтобы не влиять на другие тесты
    before = host.evaluate("() => document.querySelector('#app').dataset.version")
    host.locator("tr", has_text="u1").first.get_by_role("button", name="Сделать капитаном").click()
    host.wait_for_function(
        "(v) => document.querySelector('#app').dataset.version !== v", arg=before
    )
    for c in (tv_ctx, late_ctx, host_ctx):
        c.close()
