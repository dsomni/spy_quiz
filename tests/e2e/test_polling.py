"""E2E (этап 10): устаревший CSRF и потеря связи — заметные баннеры, опрос не умирает молча."""

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен")


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def _login_admin(page, base):
    page.goto(f"{base}/admin/login")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")


def test_stale_csrf_shows_session_banner_on_host(server, browser_type):
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_admin(page, base)
    page.goto(f"{base}/e/mock/host")
    page.wait_for_selector("#app.host-app")
    # вторая сессия админа: подменяем cookie — CSRF в странице устарел
    other = browser_type.new_context()
    other_page = other.new_page()
    _login_admin(other_page, base)
    new_cookie = next(c for c in other.cookies() if c["name"] == "spyquiz_session")
    old_cookie = next(c for c in ctx.cookies() if c["name"] == "spyquiz_session")
    ctx.add_cookies([{**old_cookie, "value": new_cookie["value"]}])
    page.get_by_role("button", name="Разбросать случайно").click()
    banner = page.locator(".app-banner")
    banner.wait_for()
    assert "Сессия обновилась" in banner.inner_text()
    assert banner.get_by_role("button", name="Обновить").count() == 1
    assert "u1" in page.locator("#app").inner_text()  # пульт не заменён JSON-страницей
    assert "{" not in page.locator("#app").inner_text()[:5]
    other.close()
    ctx.close()


def test_lost_connection_banner_and_recovery(server, browser_type):
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, "u1", "1234")
    page.goto(f"{base}/e/mock/play")
    page.wait_for_selector("#app .phead")
    page.route("**/play/frag*", lambda route: route.abort())
    banner = page.locator(".app-banner")
    banner.wait_for(timeout=10000)
    assert "Нет связи" in banner.inner_text()
    assert banner.get_by_role("button", name="Обновить").count() == 1
    page.unroute("**/play/frag*")
    page.wait_for_function(
        "!document.querySelector('.app-banner') || document.querySelector('.app-banner').hidden"
    )
    # сессию подменили на пользователя без участия — опрос получает 403 и показывает баннер
    import re

    from .conftest import admin_post

    admin_post(server, "/admin/events/pollx/delete", {"confirm_id": "pollx"})
    admin_post(
        server, "/admin/new", {"name": "Для чужой сессии", "id": "pollx", "min_round_size": "1"}
    )
    r = admin_post(
        server,
        "/admin/events/pollx/members/bulk",
        {"logins": "outsider", "min_questions": "0", "max_questions": "1"},
    )
    password = re.search(r'data-password="(\w+)"', r.text)
    other = browser_type.new_context()
    other_page = other.new_page()
    _login_user(other_page, base, "outsider", password.group(1) if password else "1234")
    new_cookie = next(c for c in other.cookies() if c["name"] == "spyquiz_session")
    old_cookie = next(c for c in ctx.cookies() if c["name"] == "spyquiz_session")
    ctx.add_cookies([{**old_cookie, "value": new_cookie["value"]}])
    page.wait_for_function(
        "document.querySelector('.app-banner') && !document.querySelector('.app-banner').hidden"
    )
    assert "войти заново" in page.locator(".app-banner").inner_text()
    other.close()
    ctx.close()


def test_anonymous_poll_redirects_to_login(server, browser_type):
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, "u1", "1234")
    page.goto(f"{base}/e/mock/play")
    page.wait_for_selector("#app .phead")
    ctx.clear_cookies()
    page.wait_for_url("**/?next=/e/mock/play", timeout=10000)
    assert "Вход участника" in page.inner_text("body")
    ctx.close()
