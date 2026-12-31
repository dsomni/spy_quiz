"""E2E (этап 7): общие стили пользовательских страниц, таблица /questions, удаление через dialog."""

import os
import re
import sys
from pathlib import Path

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


def _setup(server, event=EVENT, login="uiu"):
    admin_post(server, f"/admin/events/{event}/delete", {"confirm_id": event})  # идемпотентно
    r = admin_post(server, "/admin/new", {"name": "UI вопрос", "id": event, "min_round_size": "1"})
    assert r.status_code in (303, 200)
    r = admin_post(
        server,
        f"/admin/events/{event}/members/bulk",
        {"logins": login, "min_questions": "0", "max_questions": "5"},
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
    page.goto(f"{base}/?next=/admin")
    css = page.evaluate("() => Array.from(document.styleSheets).map((s) => s.href)")
    assert any(str(h).endswith("/static/ui.css") for h in css), css
    assert _style(page, "button.primary", "backgroundColor") != TRANSPARENT  # «Войти»
    page.fill("#login", "admin")
    page.fill("#password", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")
    page.goto(f"{base}/admin/events/mock?tab=members")
    assert _style(page, "table.data-table th", "textTransform") == "uppercase"
    assert _style(page, ".data-table td", "borderBottomWidth") != "0px"
    ctx.close()


SHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
SHOTS_ENABLED = os.environ.get("SHOTS") == "1" or "--screenshots" in sys.argv

LAYOUT_JS = """
() => {
  const table = document.querySelector('table.questions-table');
  const rows = [...table.querySelectorAll('tbody tr')];
  const mobile = getComputedStyle(rows[0]).display !== 'table-row';
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height};
  };
  const inside = (a, b, tol = 1) =>
    a.l >= b.l - tol && a.r <= b.r + tol && a.t >= b.t - tol && a.b <= b.b + tol;
  const ths = [...table.querySelectorAll('thead th')].map(box);
  const thOverlap = [];
  for (let i = 1; i < ths.length; i++) {
    if (ths[i].l < ths[i - 1].r - 0.5) thOverlap.push([i - 1, i, ths[i - 1].r, ths[i].l]);
  }
  const outside = [];
  for (const tr of rows) {
    tr.querySelectorAll('button, a.btn').forEach((el) => {
      const cell = mobile ? tr : el.closest('td');
      if (!inside(box(el), box(cell))) outside.push([el.textContent.trim(), box(el), box(cell)]);
    });
  }
  const arrowSize = [...table.querySelectorAll('.qmove')].map(
    (b) => Math.round(box(b).w) + 'x' + Math.round(box(b).h)
  );
  const doc = document.documentElement;
  return {mobile, thOverlap, outside, arrowSize, scroll: doc.scrollWidth - doc.clientWidth};
}
"""


def _png(path):
    from PIL import Image

    Image.new("RGB", (640, 480), (30, 120, 200)).save(path, "PNG")
    return path


def test_questions_table_layout_viewports(server, browser_type, tmp_path):
    """Колонки не наезжают, кнопки в своих ячейках, стрелки у краёв disabled, ↓ меняет порядок."""
    base = server["base"]
    event, login = "uiql", "uiql"  # своё мероприятие и пользователь: тест не зависит от соседнего
    password = _setup(server, event, login)
    png = _png(tmp_path / "q.png")
    ctx = browser_type.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, login, password)
    page.goto(f"{base}/e/{event}/questions")
    texts = []
    for i in (1, 2, 3):
        page.get_by_role("link", name="+ Добавить вопрос").click()
        page.fill("textarea[name=question_md]", f"Вопрос с картинкой {i}")
        page.fill("textarea[name=answer_md]", f"Ответ {i}")
        page.set_input_files("input[name=question_image]", str(png))
        page.get_by_role("button", name="Сохранить").click()
        page.wait_for_url(f"{base}/e/{event}/questions")
        texts.append(f"Вопрос с картинкой {i}")
    ctx.close()
    for width, height in ((1280, 800), (1000, 900), (768, 1024), (390, 844)):
        ctx = browser_type.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        page.set_default_timeout(12000)
        _login_user(page, base, login, password)
        page.goto(f"{base}/e/{event}/questions")
        page.wait_for_selector("table.questions-table tbody tr:nth-child(3)")
        page.wait_for_function(
            "() => [...document.querySelectorAll('table.questions-table img.thumb')]"
            ".every((i) => i.complete)"
        )
        info = page.evaluate(LAYOUT_JS)
        assert info["scroll"] <= 1, (width, info["scroll"])
        assert not info["thOverlap"], (width, info["thOverlap"])
        assert not info["outside"], (width, info["outside"])
        assert info["mobile"] == (width <= 700), (width, info["mobile"])
        size = 44 if width <= 700 else 36
        assert set(info["arrowSize"]) == {f"{size}x{size}"}, (width, info["arrowSize"])
        rows = page.locator("table.questions-table tbody tr")
        assert rows.first.get_by_role("button", name="Выше").is_disabled()
        assert rows.last.get_by_role("button", name="Ниже").is_disabled()
        assert rows.nth(1).get_by_role("button", name="Выше").is_enabled()
        if SHOTS_ENABLED and width in (1000, 390):
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"questions-{width}.png"), full_page=True)
        if width == 390:  # клик ↓ меняет порядок (проверяем на последнем вьюпорте)
            rows.first.get_by_role("button", name="Ниже").click()
            page.wait_for_function(
                "(t) => document.querySelector('table.questions-table tbody tr td.question-text')"
                ".textContent.startsWith(t)",
                arg=texts[1],
            )
        ctx.close()
