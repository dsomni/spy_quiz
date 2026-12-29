"""Админка в браузере: вход, вкладка участников, сообщение об ошибке восстановления."""

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен (uv sync --dev)")


def test_admin_login_and_members_tab(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        try:
            page.goto(f"{server['base']}/?next=/admin")
            page.get_by_label("Логин").fill("admin")
            page.get_by_label("Пароль").fill("secret")
            page.get_by_role("button", name="Войти").click()
            page.wait_for_url("**/admin")
            page.goto(f"{server['base']}/admin/events/mock?tab=members")
            assert "Участники" in page.inner_text("body")
            assert "Добавить меня участником" in page.inner_text("body")
            page.goto(f"{server['base']}/admin")
            assert "Восстановить из ZIP" in page.inner_text("body")
        finally:
            context.close()
            browser.close()
