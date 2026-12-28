"""Админка в браузере: загрузка с прогрессом и ошибка не теряются, запрос один."""

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен (uv sync --dev)")


def test_invalid_upload_shows_error_and_sends_one_request(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        requests = []
        page.on(
            "request",
            lambda r: (
                requests.append(r) if r.method == "POST" and r.url.endswith("/sources") else None
            ),
        )
        try:
            page.goto(f"{server['base']}/admin/login")
            page.get_by_label("Логин").fill("admin")
            page.get_by_label("Пароль").fill("secret")
            page.get_by_role("button", name="Войти").click()
            page.wait_for_url("**/admin")
            page.goto(f"{server['base']}/admin/events/mock?tab=presentations")
            page.get_by_role("button", name="Удалить").first.click()
            page.get_by_role("button", name="Отмена").click()
            mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            page.locator('input[name="files"]').set_input_files(
                {"name": "bad.pptx", "mimeType": mime, "buffer": b"not a pptx"}
            )
            page.get_by_role("button", name="Загрузить презентации").click()
            page.wait_for_timeout(1500)
            assert len(requests) == 1, requests
            assert "Файлы не сохранены" in page.inner_text("body")
        finally:
            context.close()
            browser.close()
