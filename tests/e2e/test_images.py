"""E2E (этап 9): картинки проверки/разбора — телефон (dialog), ТВ и пульт без обрезания."""

import io
import re
import uuid

import httpx
import pytest
from PIL import Image

from tests.conftest import settle

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "imgs"
USERS: list[str] = []
IMAGES_LOADED = "() => [...document.querySelectorAll('.stage img.qimg')].every((i) => i.complete)"
LONG = ("Очень длинный вопрос с картинкой для проверки переполнения экрана. " * 40)[:3900]


def _png(w, h, color=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


MEASURE = """
() => {
  const sel = ['.stage', '.stage .review-question', '.stage .answer-box', '.stage .teams-answers',
    '.stage .recap-question', '.stage .recap-side', '.stage .recap-grid', '.stage .recap-item',
    '.stage .result-teams', '.stage .points-wrap', '.stage .recap-title'];
  const els = [...document.querySelectorAll(sel.join(','))];
  const overflow = (el) =>
    el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
  const size = (el) =>
    el.scrollHeight + '/' + el.clientHeight + ' ' + el.scrollWidth + '/' + el.clientWidth;
  const bad = els.filter(overflow).map((el) => el.className + ' ' + size(el));
  const imgs = [...document.querySelectorAll('.stage img.qimg')].map((i) => {
    const r = i.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, w: r.width, h: r.height,
            loaded: i.complete && i.naturalWidth > 0};
  });
  return {bad, imgs, vw: innerWidth, vh: innerHeight,
          doc: document.documentElement.scrollWidth - document.documentElement.clientWidth};
}
"""


def _csrf(html):
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None, html[:200]
    return match.group(1)


def _setup(server, question_text=LONG):
    """question_text — текст вопроса: для ТВ предельно длинный, для телефона — реальный (~700)."""
    base = server["base"]
    admin_post(server, f"/admin/events/{EVENT}/delete", {"confirm_id": EVENT})
    admin_post(server, "/admin/new", {"name": "Картинки", "id": EVENT, "min_round_size": "2"})
    suffix = uuid.uuid4().hex[:6]
    users = [f"imga{suffix}", f"imgb{suffix}"]  # новые логины: сервер один на сессию
    r = admin_post(
        server,
        f"/admin/events/{EVENT}/members/bulk",
        {"logins": "\n".join(users), "min_questions": "0", "max_questions": "5"},
    )
    passwords = dict(re.findall(r'data-login="(\w+)" data-password="(\w+)"', r.text))
    assert set(passwords) == set(users), r.text[:300]
    USERS[:] = users
    # два участника — по вопросу с очень большими картинками (один раунд из двух вопросов)
    with httpx.Client(base_url=base, follow_redirects=False, timeout=60) as c:
        for login in USERS:
            html = c.get("/").text
            token = _csrf(html)
            c.post(
                "/login",
                data={"login": login, "password": passwords[login], "_csrf": token, "next": "/"},
            )
            html = c.get(f"/e/{EVENT}/questions/new").text
            token = _csrf(html)
            c.post(
                f"/e/{EVENT}/questions/new",
                data={
                    "_csrf": token,
                    "question_md": f"{question_text} №{login}",
                    "answer_md": "Ответ " + "длинный " * (80 if question_text is LONG else 12),
                    "accepted_md": "",
                    "comment_md": "Комментарий "
                    + "текст " * (120 if question_text is LONG else 20),
                    "time_sec": "60",
                },
                files={
                    "question_image": ("q.png", _png(4000, 3000), "image/png"),
                    "answer_image": ("a.png", _png(600, 4000, (200, 40, 40)), "image/png"),
                },
            )
    assert admin_post(server, f"/admin/events/{EVENT}/intake/close", {}).status_code == 303
    return passwords


def _host(server, cmd, **data):
    r = admin_post(server, f"/e/{EVENT}/host/cmd/{cmd}", data)
    assert r.status_code == 200, (cmd, r.text[:200])


def _reset_and(server, phase):
    _host(server, "reset")
    _host(server, "set_team_name", team=1, name="Синие")
    _host(server, "set_team_name", team=2, name="Красные")
    _host(server, "assign_team", login=USERS[0], team=1)
    _host(server, "assign_team", login=USERS[1], team=2)
    _host(server, "set_captain", login=USERS[0], captain=1)
    _host(server, "set_captain", login=USERS[1], captain=1)
    _host(server, "start_game")
    _host(server, "start_round")
    for _ in range(2):
        _host(server, "skip_question")
        _host(server, "next")
    _host(server, "to_review")
    if phase == "review":
        return
    for _ in range(2):
        _host(server, "mark", team=1, correct=1)
        _host(server, "mark", team=2, correct=0)
        _host(server, "review_next")
    _host(server, "next_round")
    if phase == "recap1":
        _host(server, "recap_next")
    elif phase == "recap2":
        _host(server, "recap_next")
        _host(server, "recap_next")


@pytest.mark.parametrize("viewport", [(1920, 1080), (1366, 768), (1280, 720)])
def test_tv_review_and_recap_fit_with_huge_images(server, browser_type, viewport):
    base = server["base"]
    _setup(server)
    ctx = browser_type.new_context(viewport={"width": viewport[0], "height": viewport[1]})
    page = ctx.new_page()
    page.set_default_timeout(15000)
    stages = (("review", ".stage.review"), ("recap1", ".stage.recap"), ("recap2", ".stage.recap"))
    for phase, selector in stages:
        _reset_and(server, phase)
        page.goto(f"{base}/e/{EVENT}/tv")
        page.wait_for_selector(selector)
        page.wait_for_function(
            "() => [...document.querySelectorAll('.stage img.qimg')].every((i) => i.complete)"
        )
        settle(page)
        m = page.evaluate(MEASURE)
        assert not m["bad"], (phase, viewport, m["bad"])
        assert m["doc"] <= 1, (phase, m["doc"])
        assert m["imgs"], phase
        for img in m["imgs"]:
            assert img["loaded"], (phase, img)
            assert img["top"] >= -1 and img["bottom"] <= m["vh"] + 1, (phase, viewport, img)
            assert img["left"] >= -1 and img["right"] <= m["vw"] + 1, (phase, viewport, img)
    ctx.close()


def test_phone_review_images_fit_and_open_in_dialog(server, browser_type):
    base = server["base"]
    realistic = ("Реалистично длинный вопрос: " + "текст для проверки экрана проверки. " * 20)[:700]
    passwords = _setup(server, realistic)
    _reset_and(server, "review")
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(15000)
    page.goto(base + "/")
    page.fill("#login", USERS[0])
    page.fill("#password", passwords[USERS[0]])
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")
    page.goto(f"{base}/e/{EVENT}/play")
    page.wait_for_selector(".stage.review")
    page.wait_for_function(IMAGES_LOADED)
    settle(page)
    m = page.evaluate(MEASURE)
    assert m["doc"] <= 1, m["doc"]
    heights = page.evaluate(
        "() => [...document.querySelectorAll('.stage.review img.qimg')]"
        ".map((i) => i.getBoundingClientRect().height)"
    )
    assert heights and all(h <= 0.40 * 844 + 2 for h in heights), heights  # зона --img-zone ≤ 40dvh
    total = page.evaluate("() => document.documentElement.scrollHeight")
    assert total <= 2 * 844 + 1, total  # весь экран проверки — не больше двух высот экрана
    page.locator(".stage.review img.qimg").first.click()
    dialog = page.locator("dialog.img-dialog[open]")
    dialog.wait_for()
    assert dialog.locator("img").evaluate("(i) => i.naturalWidth") == 4000
    box = dialog.bounding_box()
    assert box["width"] == 390 and box["height"] == 844
    dialog.get_by_role("button", name="Закрыть").click()
    assert page.locator("dialog.img-dialog[open]").count() == 0
    # пульт: миниатюры ≤ 180px, по тапу — dialog
    actx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    ap = actx.new_page()
    ap.goto(f"{base}/?next=/admin")
    ap.fill("#login", "admin")
    ap.fill("#password", "secret")
    ap.get_by_role("button", name="Войти").click()
    ap.wait_for_url(f"{base}/admin")
    ap.goto(f"{base}/e/{EVENT}/host")
    ap.wait_for_selector(".host-question img.qimg")
    thumb = ap.locator(".host-question img.qimg").first
    h = thumb.evaluate("(i) => i.getBoundingClientRect().height")
    assert h <= 181, h
    ap.locator(".host-question img.qimg").first.click()
    ap.locator("dialog.img-dialog[open]").wait_for()
    actx.close()
    ctx.close()
