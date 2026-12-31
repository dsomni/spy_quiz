"""E2E: резервный комплект-черновик во время сбора вопросов — с пульта и из админки."""

from pathlib import Path

import pytest

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "mock"


def _login_admin(page, base, next_url="/admin"):
    page.goto(f"{base}/?next={next_url}")
    page.fill("#login", "admin")
    page.fill("#password", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}{next_url}")


def _open_kit(browser, path: Path):
    context = browser.new_context(viewport={"width": 1400, "height": 1000})
    host = context.new_page()
    tv = context.new_page()
    errors = []
    for p in (host, tv):
        p.on("pageerror", lambda e: errors.append(str(e)))
    host.goto(path.as_uri())
    tv.goto(path.as_uri() + "?tv")
    host.wait_for_function("() => !!window.SpyQuiz")
    return context, host, tv, errors


def test_draft_kit_from_host_and_admin_during_intake(server, browser_type, tmp_path):
    base = server["base"]
    # демо с открытым приёмом (questions.json остаётся от демо, но приём открыт → черновик)
    assert admin_post(server, f"/admin/events/{EVENT}/intake/open", {}).status_code == 303
    try:
        _run(server, browser_type, tmp_path, base)
    finally:
        # сервер один на сессию: возвращаем демо в исходное состояние (приём закрыт)
        admin_post(server, f"/admin/events/{EVENT}/intake/close", {})


def _run(server, browser_type, tmp_path, base):
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900}, accept_downloads=True)
    page = ctx.new_page()
    page.set_default_timeout(15000)
    page.on("dialog", lambda d: d.accept())  # hx-confirm на пересоздание комплекта
    _login_admin(page, base)
    # --- пульт: кнопка «черновик», статус, скачивание
    page.goto(f"{base}/e/{EVENT}/host")
    page.wait_for_selector("#app.host-app")
    page.get_by_role("button", name="Пересоздать комплект (черновик)").click()
    page.wait_for_selector(".draft-status")
    status = page.inner_text(".draft-status")
    assert "Черновик комплекта:" in status and "вопросов" in status and "собрано" in status
    link = page.get_by_role("link", name="Резервный комплект (HTML) — черновик")
    with page.expect_download() as dl:
        link.click()
    kit_from_host = Path(dl.value.path())
    assert kit_from_host.is_file() and b'"draft":{' in kit_from_host.read_bytes()
    # --- админка: вкладка «Резервный комплект»
    page.goto(f"{base}/admin/events/{EVENT}?tab=fallback")
    assert "Скачать HTML (черновик)" in page.inner_text("body")
    assert "Черновик: " in page.inner_text("[data-draft-status]")
    page.get_by_role("button", name="Пересоздать комплект (черновик)").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=fallback")
    assert "Резервный комплект пересоздан" in page.inner_text("body")
    with page.expect_download() as dl:
        page.get_by_role("link", name="Скачать HTML (черновик)").click()
    kit_from_admin = tmp_path / "draft_game.html"
    kit_from_admin.write_bytes(Path(dl.value.path()).read_bytes())
    assert b'"draft":{' in kit_from_admin.read_bytes()
    ctx.close()
    # --- скачанный HTML: плашка на титуле и в шапке пульта, игра начинается и идёт
    context, host, tv, errors = _open_kit(browser_type, kit_from_admin)
    try:
        host.wait_for_selector(".draft-badge")
        assert "ЧЕРНОВИК" in host.inner_text(".draft-badge")
        badge = host.inner_text(".draft-badge")
        assert "вопросов" in badge and "собрано" in badge
        tv.wait_for_selector("#tv .draft-badge")
        assert "ЧЕРНОВИК" in tv.inner_text("#tv .draft-badge")
        host.get_by_role("button", name="Начать показ").click()
        host.get_by_role("button", name="Дальше: правила").click()
        tv.wait_for_selector("#tv .stage.rules")
        host.get_by_role("button", name="Дальше: команды").click()
        host.get_by_role("button", name="Начать игру").click()
        host.get_by_role("button", name="Начать раунд").click()
        tv.wait_for_selector("#tv .stage.question")
        assert "Вопрос" in tv.inner_text("#tv .stage.question")
        assert host.evaluate("() => SpyQuiz.state.phase") == "Q_DISCUSS"
        assert not errors, errors
    finally:
        context.close()
