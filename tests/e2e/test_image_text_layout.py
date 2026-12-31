"""E2E: картинка + длинный текст — резерв под картинку, подгонка текста, dialog; ТВ и телефон."""

import io
import re
import uuid
from pathlib import Path

import httpx
import pytest
from PIL import Image

from tests.conftest import settle

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "layout"
LONG = ("Очень длинный вопрос с картинкой для проверки переполнения экрана. " * 40)[:3500]
SHORT = "Короткий вопрос: что изображено?"
SHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
USERS: list[str] = []
SERVER: list = []

MEASURE = """
(sel) => {
  const stage = document.querySelector(sel);
  if (!stage) return null;
  const boxSel = ['.qbody', '.review-question', '.answer-box', '.recap-question', '.recap-side',
    '.recap-grid', '.result-teams', '.points-wrap'].join(',');
  const boxes = [stage, ...stage.querySelectorAll(boxSel)];
  const over = (el) => el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
  const bad = boxes.filter(over)
    .map((el) => el.className + ' ' + el.scrollHeight + '/' + el.clientHeight);
  const s = stage.getBoundingClientRect();
  const imgs = [...stage.querySelectorAll('img.qimg')].map((i) => {
    const r = i.getBoundingClientRect();
    const par = i.parentElement; const pcs = getComputedStyle(par);
    const inner = par.clientHeight - parseFloat(pcs.paddingTop) - parseFloat(pcs.paddingBottom);
    const inside = r.top >= s.top - 1 && r.bottom <= s.bottom + 1
      && r.left >= s.left - 1 && r.right <= s.right + 1;
    return {h: r.height, w: r.width, loaded: i.complete && i.naturalWidth > 0, inside,
            block_h: inner, parent: par.className + ' ' + pcs.display};
  });
  const q = stage.querySelector('.qtext');
  const grid = stage.querySelector('.recap-grid');
  const gcs = grid ? getComputedStyle(grid) : null;
  const gr = grid ? grid.getBoundingClientRect() : null;
  const info = grid
    ? {d: gcs.display, cols: gcs.gridTemplateColumns, w: gr.width, h: gr.height}
    : null;
  return {info, bad, imgs, fs: q ? parseFloat(getComputedStyle(q).fontSize) : null,
          base: q ? parseFloat(q.dataset.fitBase) || 0 : 0,
          sh: stage.clientHeight, sw: stage.clientWidth, vh: innerHeight, vw: innerWidth,
          wide: stage.clientWidth / Math.max(1, stage.clientHeight) >= 4 / 3};
}
"""
IMAGES_LOADED = "() => [...document.querySelectorAll('.stage img.qimg')].every((i) => i.complete)"
# три размера окна × две худшие картинки (4000×3000 и 600×4000) в вопросах; одна загрузка
# страницы на размер, четыре варианта (длинный/короткий × с картинкой/без) проверяются внутри.
# 1366×768 и 1280×720 для проверки/разбора — в test_images.py.
VIEWPORTS = [
    (1920, 1080, "tv-wide"),
    (1080, 1920, "tv-portrait"),
    (390, 844, "phone"),
]


def _png(w, h, color=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _csrf(html):
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None, html[:200]
    return match.group(1)


def _setup(server):
    base = server["base"]
    admin_post(server, f"/admin/events/{EVENT}/delete", {"confirm_id": EVENT})
    admin_post(server, "/admin/new", {"name": "Раскладка", "id": EVENT, "min_round_size": "4"})
    suffix = uuid.uuid4().hex[:6]
    USERS[:] = [f"l{c}{suffix}" for c in "abcd"]  # 4 автора по одному вопросу = один раунд
    r = admin_post(
        server,
        f"/admin/events/{EVENT}/members/bulk",
        {"logins": "\n".join(USERS), "min_questions": "0", "max_questions": "5"},
    )
    passwords = dict(re.findall(r'data-login="(\w+)" data-password="(\w+)"', r.text))
    with httpx.Client(base_url=base, follow_redirects=False, timeout=120) as c:
        for login in USERS:
            c.post(
                "/login",
                data={
                    "login": login,
                    "password": passwords[login],
                    "_csrf": _csrf(c.get("/").text),
                    "next": "/",
                },
            )
            token = _csrf(c.get(f"/e/{EVENT}/questions/new").text)
            specs = {
                USERS[0]: [(LONG, (4000, 3000))],
                USERS[1]: [(SHORT, (600, 4000))],
                USERS[2]: [(LONG, None)],
                USERS[3]: [(SHORT, None)],
            }[login]
            for text, img in specs:
                files = {}
                if img:
                    files["question_image"] = ("q.png", _png(*img), "image/png")
                    files["answer_image"] = ("a.png", _png(800, 600, (200, 40, 40)), "image/png")
                c.post(
                    f"/e/{EVENT}/questions/new",
                    data={
                        "_csrf": token,
                        "question_md": text,
                        "answer_md": "Ответ: " + ("длинный " * 60 if text is LONG else "короткий"),
                        "comment_md": "",
                        "time_sec": "60",
                    },
                    files=files or None,
                )
    assert admin_post(server, f"/admin/events/{EVENT}/intake/close", {}).status_code == 303


def _host(server, cmd, **data):
    r = admin_post(server, f"/e/{EVENT}/host/cmd/{cmd}", data)
    assert r.status_code == 200, (cmd, r.text[:200])


def _reset_and_start(server):
    _host(server, "reset")
    _host(server, "set_team_name", team=1, name="Синие")
    _host(server, "set_team_name", team=2, name="Красные")
    _host(server, "assign_team", login=USERS[0], team=1)
    _host(server, "assign_team", login=USERS[1], team=1)
    _host(server, "assign_team", login=USERS[2], team=2)
    _host(server, "assign_team", login=USERS[3], team=2)
    _host(server, "set_captain", login=USERS[0], captain=1)
    _host(server, "set_captain", login=USERS[2], captain=1)
    _host(server, "start_game")
    _host(server, "start_round")


def _login_player(page, base, login):
    """Пароль игрока сбрасывается через админку (новый показывается в ответе) и выполняется вход."""
    r = admin_post(SERVER[0], f"/admin/events/{EVENT}/members/{login}/reset", {})
    pwd = re.search(r'data-password="(\w+)"', r.text)
    assert pwd, r.text[:200]
    page.goto(f"{base}/?next=/e/{EVENT}/play")
    page.fill("#login", login)
    page.fill("#password", pwd.group(1))
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/e/{EVENT}/play")


def _check(page, selector, *, long_text, has_image, phone):
    m = page.evaluate(MEASURE, selector)
    assert m, selector
    assert not m["bad"], (selector, page.viewport_size, m["bad"])
    min_primary = min(m["base"] or 14, 14 if phone else max(20, m["sh"] * 0.022))
    abs_min = 11 if phone else 10
    threshold = abs_min if long_text else min_primary
    assert m["fs"] >= threshold - 0.01, (selector, page.viewport_size, m["fs"], threshold)
    if has_image:
        assert m["imgs"] and all(i["loaded"] for i in m["imgs"]), (selector, m["imgs"])
        assert all(i["h"] > 0 for i in m["imgs"]), (selector, page.viewport_size, m)
        for img in m["imgs"]:
            assert img["inside"], (selector, page.viewport_size, img)
        if phone:
            # портрет телефона: зона картинки в dvh, не меньше 25% и не больше 40% высоты окна
            assert all(0.25 * m["vh"] - 2 <= i["h"] <= 0.40 * m["vh"] + 2 for i in m["imgs"]), m
        elif m["wide"]:
            assert all(i["w"] >= 0.40 * m["sw"] - 2 for i in m["imgs"]), m["imgs"]
        else:
            # узкий режим: картинка ≥ 25% высоты своего блока (в проверке блоки друг над другом)
            assert all(i["h"] >= 0.25 * i["block_h"] - 2 for i in m["imgs"]), (
                page.viewport_size,
                m["imgs"],
            )
    return m


def _shot(page, name):
    page.screenshot(path=str(SHOTS / f"{name}.png"))


@pytest.mark.parametrize("w,h,tag", VIEWPORTS)
def test_question_text_and_image_reserve(server, browser_type, w, h, tag):
    """4 варианта (длинный/короткий текст × с картинкой/без) на ТВ и телефоне."""
    base = server["base"]
    _setup(server)
    _reset_and_start(server)
    phone = tag == "phone"
    ctx = browser_type.new_context(viewport={"width": w, "height": h})
    page = ctx.new_page()
    page.set_default_timeout(20000)
    if phone:
        SERVER[:] = [server]
        _login_player(page, base, USERS[0])
    else:
        page.goto(f"{base}/e/{EVENT}/tv")
    page.wait_for_selector(".stage.question")
    seen = []
    prev = None
    for _ in range(4):
        if prev is not None:
            # страница обновляется опросом раз в 2 с — ждём именно новый вопрос
            page.wait_for_function(
                "(p) => document.querySelector('.stage.question')?.dataset.question !== p",
                arg=prev,
            )
        page.wait_for_function(IMAGES_LOADED)
        settle(page)
        text = page.inner_text(".stage.question .qtext")
        long_text = len(text) > 2000
        has_image = page.locator(".stage.question img.qimg").count() > 0
        _check(page, ".stage.question", long_text=long_text, has_image=has_image, phone=phone)
        seen.append((long_text, has_image))
        if tag in ("tv-wide", "tv-portrait", "phone"):
            kind = ("long" if long_text else "short") + ("-image" if has_image else "")
            _shot(page, f"37-{tag}-{kind}-question")
        prev = page.locator(".stage.question").get_attribute("data-question")
        _host(server, "skip_question")
        _host(server, "next")
    expected = sorted([(False, False), (False, True), (True, False), (True, True)])
    assert sorted(seen) == expected, seen
    ctx.close()


def test_review_and_recap_with_both_images(server, browser_type):
    base = server["base"]
    _setup(server)

    def to_review():
        _reset_and_start(server)
        for _ in range(4):
            _host(server, "skip_question")
            _host(server, "next")
        _host(server, "to_review")

    for w, h, tag in ((1920, 1080, "tv-wide"), (1080, 1920, "tv-portrait"), (390, 844, "phone")):
        to_review()
        phone = tag == "phone"
        ctx = browser_type.new_context(viewport={"width": w, "height": h})
        page = ctx.new_page()
        page.set_default_timeout(20000)
        if phone:
            SERVER[:] = [server]
            _login_player(page, base, USERS[0])
        else:
            page.goto(f"{base}/e/{EVENT}/tv")
        page.wait_for_selector(".stage.review")
        for i in range(4):
            page.wait_for_function(IMAGES_LOADED)
            settle(page)
            has_image = page.locator(".stage.review img.qimg").count() > 0
            long_text = len(page.inner_text(".stage.review .review-question .qtext")) > 2000
            _check(page, ".stage.review", long_text=long_text, has_image=has_image, phone=phone)
            if i == 1:
                _shot(page, f"35-{tag}-review-image")
            _host(server, "mark", team=1, correct=1)
            _host(server, "mark", team=2, correct=0)
            _host(server, "review_next")
        ctx.close()
    _host(server, "next_round")  # RECAP
    for w, h, tag in ((1920, 1080, "tv-wide"), (1080, 1920, "tv-portrait")):
        _host(server, "recap_next")  # шаг 1 — первый вопрос
        _host(server, "recap_next")  # шаг 2 — автор и обвинения
        ctx = browser_type.new_context(viewport={"width": w, "height": h})
        page = ctx.new_page()
        page.set_default_timeout(20000)
        page.goto(f"{base}/e/{EVENT}/tv")
        page.wait_for_selector(".stage.recap .recap-item")
        # идём по шагам разбора до вопроса с картинкой (у вопросов по два шага)
        for _ in range(8):
            page.wait_for_function(IMAGES_LOADED)
            settle(page)
            if page.locator(".stage.recap .recap-item img.qimg").count():
                break
            prev = page.inner_text(".recap-head .muted")
            _host(server, "recap_next")
            page.wait_for_function(
                "(p) => document.querySelector('.recap-head .muted')?.textContent !== p", arg=prev
            )
        long_text = len(page.inner_text(".stage.recap .qtext")) > 2000
        _check(page, ".stage.recap", long_text=long_text, has_image=True, phone=False)
        if tag == "tv-wide":
            _shot(page, "36-tv-recap-both-images")
        ctx.close()


def test_image_click_opens_dialog_and_esc_closes(server, browser_type):
    base = server["base"]
    _setup(server)
    _reset_and_start(server)
    SERVER[:] = [server]
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(20000)
    _login_player(page, base, USERS[1])
    for _ in range(4):
        if page.locator(".stage.question img.qimg").count():
            break
        prev = page.locator(".stage.question").get_attribute("data-question")
        _host(server, "skip_question")
        _host(server, "next")
        page.wait_for_function(
            "(p) => document.querySelector('.stage.question')?.dataset.question !== p"
            " || document.querySelector('.stage.question') === null",
            arg=prev,
        )
        settle(page)
    page.wait_for_selector(".stage.question img.qimg")
    page.locator(".stage.question img.qimg").click()
    page.locator("dialog.img-dialog[open]").wait_for()
    page.keyboard.press("Escape")
    assert page.locator("dialog.img-dialog[open]").count() == 0
    ctx.close()
