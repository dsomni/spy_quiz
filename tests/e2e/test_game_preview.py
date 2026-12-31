"""E2E: безопасное превью (ТВ/игрок) и тестовый комплект — без спойлеров и overflow."""

import json
import re

import pytest

from .conftest import _login, admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "gprev"
SECRET = "Секретнейший"
VIEWPORTS = [(1920, 1080), (1366, 768), (1080, 1920)]


def _watch(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    return errors


def _admin_context(browser_type, server, viewport):
    """Контекст браузера с сессией админа (cookie из httpx-логина)."""
    import httpx

    with httpx.Client(base_url=server["base"], follow_redirects=False) as client:
        _login(client)
        cookies = [
            {"name": c.name, "value": c.value, "domain": "127.0.0.1", "path": "/"}
            for c in client.cookies.jar
        ]
    ctx = browser_type.new_context(viewport={"width": viewport[0], "height": viewport[1]})
    ctx.add_cookies(cookies)
    return ctx


@pytest.fixture(scope="session")
def questions(server, browser):
    """Мероприятие с вопросами от двух авторов (тексты — секретные для стража утечек)."""
    admin_post(server, f"/admin/events/{EVENT}/delete", {"confirm_id": EVENT})
    admin_post(server, "/admin/new", {"name": "Превью", "id": EVENT, "min_round_size": "1"})
    r = admin_post(
        server,
        f"/admin/events/{EVENT}/members/bulk",
        {"logins": "gp1\ngp2\ngp3\ngp4", "max_questions": "4"},
    )
    passwords = dict(re.findall(r'data-login="(\w+)"[^>]*data-password="(\w+)"', r.text))
    assert len(passwords) == 4, [
        ln.strip()[:160]
        for ln in r.text.splitlines()
        if "data-" in ln or "already" in ln or "уже" in ln
    ]
    base = server["base"]
    for login in ("gp1", "gp2"):
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(15000)
        page.goto(base + "/")
        page.fill("#login", login)
        page.fill("#password", passwords[login])
        page.get_by_role("button", name="Войти").click()
        page.wait_for_url(base + "/")
        for i in (1, 2):
            page.goto(f"{base}/e/{EVENT}/questions/new")
            page.fill("textarea[name=question_md]", f"{SECRET} вопрос {i} от {login}")
            page.fill("textarea[name=answer_md]", f"ОтветСекретный {i}")
            page.get_by_role("button", name=re.compile("Сохранить|Отправить")).click()
            page.wait_for_url(f"{base}/e/{EVENT}/questions")
        ctx.close()
    return passwords


def _counter(page):
    return page.inner_text("#preview-counter")


COUNTER_JS = (
    "(n) => document.getElementById('preview-counter')"
    ".textContent.includes('шаг ' + (n + 1) + ' из')"
)


def _wait_step(page, n):
    page.wait_for_function(COUNTER_JS, arg=n)


def _goto_step(page, base, role, n, extra=""):
    page.goto(f"{base}/admin/events/{EVENT}/preview/{role}?step={n}{extra}")
    _wait_step(page, n)


OVERFLOW_JS = "() => document.documentElement.scrollWidth - window.innerWidth"


def test_tv_preview_all_steps_all_viewports(server, browser_type, questions):
    base = server["base"]
    for viewport in VIEWPORTS:
        ctx = _admin_context(browser_type, server, viewport)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = _watch(page)
        try:
            page.goto(f"{base}/admin/events/{EVENT}/preview/tv")
            page.wait_for_selector("#preview-badge")
            total = page.evaluate("() => JSON.parse(document.body.dataset.steps).length")
            assert total > 10
            seen_leak = False
            for n in range(total):
                if n:
                    page.keyboard.press("ArrowRight")
                    _wait_step(page, n)
                text = page.inner_text("#stage")
                seen_leak |= SECRET in text or "ОтветСекретный" in text
                overflow = page.evaluate(OVERFLOW_JS)
                assert overflow <= 1, (viewport, n, overflow)
            assert not seen_leak
            assert "Итоги" in page.inner_text("#preview-label")
            assert page.url.endswith(f"?step={total - 1}")
            # прямая ссылка на шаг + PageUp назад
            page.goto(f"{base}/admin/events/{EVENT}/preview/tv?step=5")
            page.wait_for_function(
                "() => document.getElementById('preview-counter').textContent.includes('шаг 6 из')"
            )
            page.keyboard.press("PageUp")
            _wait_step(page, 4)
            # H скрывает панель, мышка/клавиша возвращает
            page.keyboard.press("h")
            page.wait_for_selector("#preview-panel.hidden", state="attached")
            page.mouse.move(10, 10)
            page.wait_for_selector("#preview-panel:not(.hidden)")
            assert not errors, errors
        finally:
            ctx.close()


def test_player_preview_captain_switch_and_no_submit(server, browser_type, questions):
    base = server["base"]
    ctx = _admin_context(browser_type, server, (390, 844))
    page = ctx.new_page()
    page.set_default_timeout(15000)
    errors = _watch(page)
    requests = []
    page.on("request", lambda rq: requests.append(rq.url) if rq.method == "POST" else None)
    try:
        page.goto(f"{base}/admin/events/{EVENT}/preview/player")
        page.wait_for_selector("#preview-badge")
        steps = page.evaluate("() => JSON.parse(document.body.dataset.steps)")
        # первый шаг обсуждения вопроса: игрок — без формы, капитан — с формой ответа
        q_step = next(i for i, st in enumerate(steps) if st["phase"] == "Q_ANSWER")
        _goto_step(page, base, "player", q_step)
        assert page.get_attribute("#answer-form", "hidden") is not None
        page.check("input[name=preview-role][value=captain]")
        page.wait_for_selector("#answer-form:not([hidden])")
        page.fill("#answer-form textarea", "Ответ команды")
        page.click("#answer-form button[type=submit]")
        page.wait_for_function("() => location.search.includes('step=')")
        # форма крота в превью не отправляется
        mole_step = next(i for i, st in enumerate(steps) if st["phase"] == "MOLE")
        _goto_step(page, base, "player", mole_step, "&captain=1")
        page.wait_for_selector("form.mole-form[data-preview]")
        suspect = page.locator("form.mole-form select[name=suspect] option")
        if suspect.count() > 1 and page.locator("form.mole-form button.primary").is_enabled():
            page.select_option("form.mole-form select[name=suspect]", index=1)
            page.click("form.mole-form button.primary")
        page.click("form.mole-form button.secondary")  # «Пропустить» с formaction — тоже не уходит
        page.wait_for_selector("form.mole-form[data-preview]")
        assert page.evaluate("() => location.search").endswith("captain=1")
        # все шаги игрока — без overflow и секретов
        total = len(steps)
        for n in range(total):
            _goto_step(page, base, "player", n)
            assert SECRET not in page.inner_text("#stage")
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - window.innerWidth"
            )
            assert overflow <= 1, (n, overflow)
        assert not [u for u in requests if "/preview/" not in u], requests
        assert not errors, errors
    finally:
        ctx.close()


def test_test_kit_plays_to_end_and_rejects_real_state(server, browser_type, questions, tmp_path):
    import httpx

    base = server["base"]
    with httpx.Client(base_url=base, follow_redirects=False) as client:
        _login(client)
        r = client.get(f"/admin/events/{EVENT}/preview/fallback.html")
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    html = r.text
    assert SECRET not in html and "ТЕСТОВЫЙ КОМПЛЕКТ" in html
    kit = tmp_path / "kit.html"
    kit.write_text(html, encoding="utf-8")
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    host, tv = ctx.new_page(), ctx.new_page()
    errors = _watch(host) + _watch(tv)
    try:
        host.goto(kit.as_uri())
        tv.goto(kit.as_uri() + "?tv")
        host.wait_for_function("() => !!window.SpyQuiz")
        tv.wait_for_function("() => !!window.SpyQuiz")
        assert host.evaluate("() => SpyQuiz.KEY").startswith("spyquiz-preview:")
        assert "ТЕСТОВЫЙ КОМПЛЕКТ" in host.inner_text("body")
        assert "ТЕСТОВЫЙ КОМПЛЕКТ" in tv.inner_text("body")
        # снимок реальной игры (без preview) отклоняется
        real = json.dumps({"v": 1, "event_id": EVENT, "phase": "SETUP", "teams": {}})
        msg = host.evaluate(
            "(t) => { try { SpyQuiz.loadSnapshot(t); return ''; }"
            " catch (e) { return String(e.message); } }",
            real,
        )
        assert "снимок реальной игры" in msg, msg
        cmd = lambda name, arg=None: host.evaluate(  # noqa: E731
            "([n, a]) => SpyQuiz.cmd(n, a)", [name, arg or {}]
        )
        phases = set()
        for _ in range(600):  # весь комплект до итогов командами пульта
            phase = host.evaluate("() => SpyQuiz.state.phase")
            if phase == "TOTALS":
                break
            phases.add(phase)
            if phase == "Q_DISCUSS":
                cmd("answer", {"team": "1", "text": "ответ"})
                cmd("answer", {"team": "2", "text": "ответ"})
                cmd("skip")
            elif phase == "REVIEW":
                cmd("mark", {"team": "1"})
                cmd("next")
            elif phase == "SETUP":
                cmd("start")
            else:
                cmd("next")
        assert host.evaluate("() => SpyQuiz.state.phase") == "TOTALS", (
            phases,
            host.evaluate("() => SpyQuiz.checks(SpyQuiz.state)"),
            host.evaluate("() => JSON.stringify(SpyQuiz.PUB.roster)"),
            host.evaluate("() => JSON.stringify(SpyQuiz.state.players)"),
        )
        assert {"TITLE", "TEAMS", "ROUND", "MOLE", "REVIEW", "SCORES", "SLIPS", "RECAP"} <= phases
        tv.wait_for_function("() => document.body.classList.contains('phase-totals')")
        blob = json.dumps(host.evaluate("() => SpyQuiz.view"), ensure_ascii=False) + tv.inner_text(
            "#tv"
        )
        assert SECRET not in blob and "ОтветСекретный" not in blob
        assert not errors, errors
    finally:
        ctx.close()
