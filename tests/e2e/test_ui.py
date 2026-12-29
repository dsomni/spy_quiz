"""E2E (этап 7): общие стили пользовательских страниц, таблица /questions, удаление через dialog."""

import re

import pytest

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "uiq"
TRANSPARENT = "rgba(0, 0, 0, 0)"
LONG_QUESTION = "Первый " + "вопрос " * 40


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def _style(page, selector, prop, pseudo=None):
    return page.evaluate(
        "([sel, prop, pseudo]) =>"
        " getComputedStyle(document.querySelector(sel), pseudo || null)[prop]",
        [selector, prop, pseudo],
    )


def _setup(server):
    admin_post(server, f"/admin/events/{EVENT}/delete", {"confirm_id": EVENT})  # идемпотентно
    r = admin_post(server, "/admin/new", {"name": "UI вопрос", "id": EVENT, "min_round_size": "1"})
    assert r.status_code in (303, 200)
    r = admin_post(
        server,
        f"/admin/events/{EVENT}/members/bulk",
        {"logins": "uiu", "min_questions": "0", "max_questions": "5"},
    )
    match = re.search(r'data-password="([^"]+)"', r.text)
    assert match is not None, r.text[:300]
    return match.group(1)


def _add_question(page, base, text, answer):
    page.get_by_role("link", name="+ Добавить вопрос").click()
    page.fill("textarea[name=question_md]", text)
    page.fill("textarea[name=answer_md]", answer)
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_url(f"{base}/e/{EVENT}/questions")


def test_questions_table_cards_and_dialog_delete(server, browser_type):
    base = server["base"]
    password = _setup(server)
    ctx = browser_type.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, "uiu", password)
    page.goto(f"{base}/e/{EVENT}/questions")
    assert page.get_by_role("button", name="Выйти").count() == 1
    _add_question(page, base, LONG_QUESTION, "Первый ответ")
    _add_question(page, base, "Второй вопрос", "Второй ответ")
    table = page.locator("table.questions-table")
    box = table.bounding_box()
    assert box["width"] >= 900, box  # во всю ширину контейнера (~1000px)
    edit = table.get_by_role("link", name="Изменить").first
    assert edit.bounding_box()["height"] >= 44
    first = table.locator("td.question-text").first.inner_text()
    assert first.startswith("Первый вопрос") and len(first) <= 143  # обрезка ~140 символов
    # удаление через <dialog>, не confirm()
    assert "confirm(" not in page.content()
    table.get_by_role("button", name="Удалить").first.click()
    dialog = page.locator("#delete-dialog")
    dialog.wait_for(state="visible")
    assert "Удалить вопрос?" in dialog.inner_text()
    dialog.get_by_role("button", name="Отмена").click()
    assert table.locator("tbody tr").count() == 2
    table.get_by_role("button", name="Удалить").first.click()
    dialog.get_by_role("button", name="Удалить", exact=True).click()
    page.wait_for_load_state()
    assert table.locator("tbody tr").count() == 1
    assert "Второй вопрос" in table.inner_text() and "Первый" not in table.inner_text()
    # общие компоненты (кнопки) стилизованы на пользовательских страницах
    assert _style(page, ".btn-primary", "backgroundColor") != TRANSPARENT
    assert _style(page, ".btn-danger", "backgroundColor") != TRANSPARENT
    ctx.close()
    # телефон: строки — карточки с подписями, без горизонтального скролла
    mctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    m = mctx.new_page()
    m.set_default_timeout(12000)
    _login_user(m, base, "uiu", password)
    m.goto(f"{base}/e/{EVENT}/questions")
    m.wait_for_selector("table.questions-table tbody tr")
    assert _style(m, ".questions-table tr", "display") in ("block", "grid")
    assert "Вопрос" in _style(m, ".questions-table td.question-text", "content", "::before")
    overflow = m.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, overflow
    edit_btn = m.locator(".questions-table").get_by_role("link", name="Изменить").first
    assert edit_btn.bounding_box()["height"] >= 44
    mctx.close()


def test_admin_pages_use_shared_ui_css(server, browser_type):
    base = server["base"]
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    page = ctx.new_page()
    page.goto(f"{base}/admin/login")
    css = page.evaluate("() => Array.from(document.styleSheets).map((s) => s.href)")
    assert any(str(h).endswith("/static/ui.css") for h in css), css
    assert _style(page, ".btn-primary", "backgroundColor") != TRANSPARENT
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")
    page.goto(f"{base}/admin/events/mock?tab=members")
    assert _style(page, "table.data-table th", "textTransform") == "uppercase"
    assert _style(page, ".data-table td", "borderBottomWidth") != "0px"
    ctx.close()
