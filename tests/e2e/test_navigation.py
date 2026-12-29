"""E2E (этап 3): общая навигация, шапка пульта и «живая» шапка игрока внутри #app."""

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен")


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def test_player_header_and_nav_are_live(server, browser_type):
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, "u1", "1234")
    page.goto(f"{base}/e/mock/play")
    page.wait_for_selector("#app .phead")
    header = page.locator("#app .phead")
    assert "u1" in header.inner_text()
    assert "Команда 1" in header.inner_text() and "капитан" in header.inner_text()
    assert "Ожидайте распределения" not in header.inner_text()
    nav = header.locator("nav.nav")
    assert nav.get_by_role("link", name="На главную").count() == 1
    assert nav.get_by_role("button", name="Выйти").count() == 1
    assert nav.get_by_role("link", name="В админку").count() == 0
    assert nav.get_by_role("link", name="Пульт").count() == 0  # u1 не ведущий
    # data-атрибуты для формы ответа на месте, форма скрыта вне SETUP
    assert page.locator("#app[data-captain='1']").count() == 1
    assert page.locator("#answer-form").is_hidden()
    ctx.close()


def test_host_header_and_home_cards_without_switch(server, browser_type):
    """Шапка пульта и карточки главной: без переключателя «Играть» ↔ «Пульт»."""
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    page.goto(f"{base}/?next=/admin")
    page.fill("#login", "admin")
    page.fill("#password", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")
    page.goto(f"{base}/e/mock/host")
    header = page.locator("#app .hhead-app")
    header.wait_for()
    assert "Моковое мероприятие" in header.inner_text()
    assert header.locator("[data-phase-label]").inner_text() == "Подготовка"
    nav = header.locator("nav.nav")
    assert nav.locator("a[href='/'][aria-label='На главную']").count() == 1
    assert nav.get_by_role("link", name="В админку").count() == 1
    assert nav.get_by_role("link", name="Играть").count() == 0
    assert nav.get_by_role("link", name="Пульт").count() == 0
    # админ становится участником: карточка с «Ведущим» и «ТВ», без «Играть»
    page.goto(f"{base}/admin/events/mock?tab=members")
    page.get_by_role("button", name="Добавить меня участником").click()
    page.wait_for_load_state()
    page.goto(base + "/")
    cards = page.locator(".event-card", has_text="Моковое")
    assert cards.get_by_role("link", name="Ведущий").count() == 1
    assert cards.get_by_role("link", name="Играть").count() == 0
    assert cards.locator("a.tv-link").count() == 1
    # у игрока в шапке нет «Пульта» и «В админку»
    uctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    u1 = uctx.new_page()
    u1.set_default_timeout(12000)
    u1.goto(base + "/")
    u1.fill("#login", "u1")
    u1.fill("#password", "1234")
    u1.get_by_role("button", name="Войти").click()
    u1.wait_for_url(base + "/")
    u1.goto(f"{base}/e/mock/play")
    u1.wait_for_selector("#app .phead")
    nav = u1.locator("#app nav.nav")
    assert nav.get_by_role("link", name="Пульт").count() == 0
    assert nav.get_by_role("link", name="В админку").count() == 0
    assert nav.locator("a[href='/'][aria-label='На главную']").count() == 1
    uctx.close()
    ctx.close()
