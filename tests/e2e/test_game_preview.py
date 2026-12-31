"""E2E: безопасное превью (ТВ/игрок) и тестовый комплект — без спойлеров и overflow."""

import json
import os
import re
import sys
from pathlib import Path

import pytest

from tests.conftest import settle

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


def _goto_step(page, base, role, n, extra="", event=EVENT):
    page.goto(f"{base}/admin/events/{event}/preview/{role}?step={n}{extra}")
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
            page.wait_for_selector("#preview-panel")
            total = page.evaluate(
                "() => JSON.parse(document.getElementById('preview-overlay').dataset.steps).length"
            )
            assert total > 10
            seen_leak = False
            for n in range(total):
                if n:
                    page.keyboard.press("ArrowRight")
                    _wait_step(page, n)
                text = page.inner_text("#app")
                seen_leak |= SECRET in text or "ОтветСекретный" in text
                overflow = page.evaluate(OVERFLOW_JS)
                assert overflow <= 1, (viewport, n, overflow)
            assert not seen_leak
            assert "Итоги" in page.inner_text("#preview-steps .preview-step.active")
            assert page.url.endswith(f"?step={total - 1}")
            # прямая ссылка на шаг + PageUp назад
            page.goto(f"{base}/admin/events/{EVENT}/preview/tv?step=5")
            page.wait_for_function(
                "() => document.getElementById('preview-counter').textContent.includes('шаг 6 из')"
            )
            page.keyboard.press("PageUp")
            _wait_step(page, 4)
            # на ТВ панель сама полностью скрывается через 3 с бездействия, движение мыши возвращает
            page.wait_for_selector("#preview-panel.hidden", state="attached")
            page.mouse.move(10, 10)
            page.wait_for_selector("#preview-panel:not(.hidden)")
            # H скрывает полностью и возвращает
            page.keyboard.press("h")
            page.wait_for_selector("#preview-panel.off", state="attached")
            page.keyboard.press("h")
            page.wait_for_selector("#preview-panel:not(.off)")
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
        page.wait_for_selector("#preview-panel")
        steps = page.evaluate(
            "() => JSON.parse(document.getElementById('preview-overlay').dataset.steps)"
        )
        # первый шаг обсуждения вопроса: игрок — без формы, капитан — с формой ответа
        q_step = next(i for i, st in enumerate(steps) if st["phase"] == "Q_ANSWER")
        _goto_step(page, base, "player", q_step)
        assert page.get_attribute("#answer-form", "hidden") is not None
        page.click("[data-sheet-open]")  # переключатели — в листе «⋯»
        page.wait_for_selector("#preview-sheet:not([hidden])")
        page.check("input[name=preview-role][value=captain]")
        page.wait_for_selector("#answer-form:not([hidden])")
        page.keyboard.press("Escape")  # Esc закрывает лист
        page.wait_for_selector("#preview-sheet", state="hidden")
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
        assert page.is_checked("input[name=preview-role][value=captain]")  # из ?captain=1
        # все шаги игрока — без overflow и секретов
        total = len(steps)
        for n in range(total):
            _goto_step(page, base, "player", n)
            assert SECRET not in page.inner_text("#app")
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


# ---------- правка 2: превью игрока = DOM реальной игры; панель — оверлей ----------

GAME = "gpar"
SHOTS_DIR = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
SHOTS_ENABLED = os.environ.get("SHOTS") == "1" or "--screenshots" in sys.argv
_GAMES: dict[str, dict] = {}

MEASURE_JS = """
() => {
  const box = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {l: r.left, w: r.width, h: r.height, t: r.top, b: r.bottom};
  };
  return {
    app: box('#app'), stage: box('#app .stage'), phead: box('.phead'), img: box('#app .qimg'),
    form: box('#answer-form'), panel: box('#preview-panel'),
    buttons: document.querySelectorAll('.phead button').length,
    scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    phase: document.getElementById('app').dataset.phase,
    version: document.getElementById('app').dataset.version,
  };
}
"""


def _admin_get(server, path):
    import httpx

    from .conftest import _login

    with httpx.Client(base_url=server["base"], follow_redirects=False) as client:
        _login(client)
        return client.get(path)


def _phase(server):
    r = _admin_get(server, f"/e/{GAME}/host/frag")
    m = re.search(r'data-phase="([A-Z_]+)"', r.text)
    return m.group(1) if m else ""


def _drive(server, cmds):
    for c in cmds:
        admin_post(server, f"/e/{GAME}/host/cmd/{c[0]}", c[1] if len(c) > 1 else {})
    return _phase(server)


def _drive_until(server, cmd, target, limit=12):
    for _ in range(limit):
        if _phase(server) == target:
            return
        admin_post(server, f"/e/{GAME}/host/cmd/{cmd}", {})
    assert _phase(server) == target, _phase(server)


def _reach_recap(server):
    """После счёта раунда: «Следующий раунд» и доигрываем; после счёта последнего — разбор."""
    for _ in range(12):
        ph = _phase(server)
        if ph == "RECAP":
            return
        if ph == "SCORES":
            admin_post(server, f"/e/{GAME}/host/cmd/next_round", {})
        elif ph in ("ROUND", "READY"):
            admin_post(server, f"/e/{GAME}/host/cmd/start_round", {})
        elif ph in ("Q_DISCUSS", "Q_ANSWER", "Q_WAIT"):
            _drive_to_mole(server)
        elif ph == "MOLE":
            admin_post(server, f"/e/{GAME}/host/cmd/to_review", {})
        elif ph == "REVIEW":
            _drive_until(server, "review_next", "SCORES")
        else:
            raise AssertionError(f"неожиданная фаза {ph}")
    raise AssertionError(_phase(server))


def _drive_to_mole(server):
    """Как на пульте: «Пропустить вопрос» (Q_WAIT) → «Дальше»; после последнего вопроса — MOLE."""
    for _ in range(20):
        ph = _phase(server)
        if ph == "MOLE":
            return
        if ph in ("Q_DISCUSS", "Q_ANSWER"):
            admin_post(server, f"/e/{GAME}/host/cmd/skip_question", {})
        elif ph == "Q_WAIT":
            admin_post(server, f"/e/{GAME}/host/cmd/next", {})
        else:
            raise AssertionError(f"неожиданная фаза {ph}")
    raise AssertionError(_phase(server))


@pytest.fixture(scope="module")
def real_game(server, browser, tmp_path_factory):
    """Реальная игра: 2 автора × 2 вопроса (первые — с картинкой), 2 команды с капитанами."""
    if server["base"] in _GAMES:
        return _GAMES[server["base"]]
    from PIL import Image

    base = server["base"]
    png = tmp_path_factory.mktemp("gpar") / "q.png"
    Image.new("RGB", (640, 480), (30, 120, 200)).save(png, "PNG")
    admin_post(server, f"/admin/events/{GAME}/delete", {"confirm_id": GAME})
    admin_post(server, "/admin/new", {"name": "Паритет превью", "id": GAME, "min_round_size": "1"})
    r = admin_post(server, f"/admin/events/{GAME}/members/bulk", {"logins": "pa1\npa2\npb1\npb2"})
    passwords = dict(re.findall(r'data-login="(\w+)"[^>]*data-password="(\w+)"', r.text))
    assert len(passwords) == 4, r.text[:300]
    for login in ("pa1", "pb1"):  # отдельный контекст на автора
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(15000)
        page.goto(base + "/")
        page.fill("#login", login)
        page.fill("#password", passwords[login])
        page.get_by_role("button", name="Войти").click()
        page.wait_for_url(base + "/")
        for i in (1, 2):
            page.goto(f"{base}/e/{GAME}/questions/new")
            page.fill("textarea[name=question_md]", f"Вопрос {i} от {login} про картинки")
            page.fill("textarea[name=answer_md]", f"Ответ {i}")
            if i == 1:
                page.set_input_files("input[name=question_image]", str(png))
            page.get_by_role("button", name="Сохранить").click()
            page.wait_for_url(f"{base}/e/{GAME}/questions")
        ctx.close()
    admin_post(server, f"/admin/events/{GAME}/intake/close", {})
    for login, team in (("pa1", "1"), ("pa2", "1"), ("pb1", "2"), ("pb2", "2")):
        admin_post(server, f"/e/{GAME}/host/cmd/assign_team", {"login": login, "team": team})
    for login in ("pa1", "pb1"):
        admin_post(server, f"/e/{GAME}/host/cmd/set_captain", {"login": login, "captain": "1"})
    _drive(server, [("start_game",), ("start_round",)])
    assert _phase(server) == "Q_DISCUSS", _phase(server)
    _GAMES[server["base"]] = {"base": base, "passwords": passwords}
    return _GAMES[server["base"]]


def _measure_player(page, base, viewport):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.goto(f"{base}/e/{GAME}/play")
    page.wait_for_selector("#app[data-phase]")
    page.wait_for_function(IMGS_LOADED_JS)
    page.evaluate("() => document.fonts.ready.then(() => true)")
    settle(page)
    return page.evaluate(MEASURE_JS)


IMGS_LOADED_JS = "() => [...document.querySelectorAll('img.qimg')].every((i) => i.complete)"
STEPS_JS = "JSON.parse(document.getElementById('preview-overlay').dataset.steps)"


def _measure_preview(page, base, viewport, step):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    _goto_step(page, base, "player", step, "&captain=1&team=1", event=GAME)
    page.wait_for_function(IMGS_LOADED_JS)
    page.evaluate("() => document.fonts.ready.then(() => true)")
    settle(page)
    return page.evaluate(MEASURE_JS)


def _close(a, b, tol):
    return abs(a - b) <= tol


def test_player_preview_layout_matches_real_game(server, browser_type, real_game):
    """Та же раскладка, что у реального экрана игрока: stage/phead/qimg ±2px, те же кнопки шапки."""
    base = server["base"]
    admin_ctx = _admin_context(browser_type, server, (390, 844))
    admin = admin_ctx.new_page()
    admin.set_default_timeout(15000)
    admin.goto(f"{base}/admin/events/{GAME}/preview/player")
    admin.wait_for_selector("#preview-panel")
    steps = admin.evaluate("JSON.parse(document.getElementById('preview-overlay').dataset.steps)")
    first_step = {}
    for st in steps:
        first_step.setdefault(st["phase"], st["n"])
    errors = _watch(admin)
    for viewport in ((390, 844), (360, 740)):
        pctx = browser_type.new_context(viewport={"width": viewport[0], "height": viewport[1]})
        player = pctx.new_page()
        player.set_default_timeout(15000)
        player.goto(base + "/")
        player.fill("#login", "pa1")
        player.fill("#password", real_game["passwords"]["pa1"])
        player.get_by_role("button", name="Войти").click()
        player.wait_for_url(base + "/")
        errors += _watch(player)
        # игра идёт с начала (сброс — только если фаза уже дальше Q_DISCUSS)
        if _phase(server) != "Q_DISCUSS":
            _drive(server, [("reset",), ("start_game",), ("start_round",)])
        for phase in ("Q_DISCUSS", "MOLE", "REVIEW", "SCORES", "RECAP"):
            if phase == "MOLE":
                _drive_to_mole(server)
                assert _phase(server) == "MOLE"
            elif phase == "REVIEW":
                admin_post(server, f"/e/{GAME}/host/cmd/to_review", {})  # «К проверке»
            elif phase == "SCORES":
                _drive_until(server, "review_next", phase)  # по вопросам проверки → счёт
            elif phase == "RECAP":
                _reach_recap(server)  # доигрываем оставшиеся раунды, в счёте — «Дальше»
            real = _measure_player(player, base, viewport)
            assert real["phase"] == phase, (real["phase"], phase)
            prev = _measure_preview(admin, base, viewport, first_step[phase])
            assert prev["phase"] == phase, (prev["phase"], phase)
            for key in ("stage", "phead"):
                assert _close(real[key]["l"], prev[key]["l"], 2), (
                    viewport,
                    phase,
                    key,
                    real[key],
                    prev[key],
                )
                assert _close(real[key]["w"], prev[key]["w"], 2), (
                    viewport,
                    phase,
                    key,
                    real[key],
                    prev[key],
                )
            assert _close(real["phead"]["h"], prev["phead"]["h"], 2), (viewport, phase)
            if real["img"] or prev["img"]:
                assert real["img"] and prev["img"], (viewport, phase)
                assert _close(real["img"]["w"], prev["img"]["w"], 2), (
                    viewport,
                    phase,
                    real["img"],
                    prev["img"],
                )
                assert _close(real["img"]["h"], prev["img"]["h"], 2), (
                    viewport,
                    phase,
                    real["img"],
                    prev["img"],
                )
            assert real["buttons"] == prev["buttons"], (viewport, phase)
            assert real["scroll"] <= 1 and prev["scroll"] <= 1, (viewport, phase)
            if SHOTS_ENABLED and phase == "Q_DISCUSS" and viewport == (390, 844):
                SHOTS_DIR.mkdir(parents=True, exist_ok=True)
                player.screenshot(path=str(SHOTS_DIR / "preview-vs-real-game.png"))
                admin.screenshot(path=str(SHOTS_DIR / "preview-vs-real-preview.png"))
        # превью не меняет игру: версия и фаза реальной игры прежние
        before = real["version"]
        for st in steps:
            admin.goto(f"{base}/admin/events/{GAME}/preview/player?step={st['n']}")
            _wait_step(admin, st["n"])
        after = _measure_player(player, base, viewport)
        assert after["version"] == before and after["phase"] == "RECAP", (before, after)
        pctx.close()
    assert not errors, errors
    admin_ctx.close()


def _boxes_equal(a, b):
    for key in ("app", "stage", "phead", "img"):
        if a[key] is None or b[key] is None:
            assert a[key] == b[key], key
            continue
        for side in ("l", "w", "h", "t"):
            assert a[key][side] == b[key][side], (key, side, a[key], b[key])


def _intersects(a, b):
    return (
        a["l"] < b["l"] + b["w"]
        and b["l"] < a["l"] + a["w"]
        and a["t"] < b["t"] + b["h"]
        and b["t"] < a["t"] + a["h"]
    )


def test_preview_panel_is_overlay(server, browser_type, real_game):
    """Панель — оверлей: те же боксы при видимой/тусклой/скрытой; форме не мешает."""
    base = server["base"]
    for viewport in ((390, 844), (1920, 1080)):
        ctx = _admin_context(browser_type, server, viewport)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = _watch(page)
        try:
            page.goto(f"{base}/admin/events/{GAME}/preview/player")
            page.wait_for_selector("#preview-panel")
            steps = page.evaluate(
                "JSON.parse(document.getElementById('preview-overlay').dataset.steps)"
            )
            answer_step = next(i for i, st in enumerate(steps) if st["phase"] == "Q_ANSWER")
            discuss_step = next(i for i, st in enumerate(steps) if st["phase"] == "Q_DISCUSS")
            _goto_step(page, base, "player", discuss_step, "&captain=1&team=1", event=GAME)
            page.wait_for_function(
                "() => [...document.querySelectorAll('img.qimg')].every((i) => i.complete)"
            )
            settle(page)
            visible = page.evaluate(MEASURE_JS)
            # через 3 с бездействия — почти прозрачная, раскладка та же
            page.wait_for_selector("#preview-panel.dim", state="attached")
            dim = page.evaluate(MEASURE_JS)
            _boxes_equal(visible, dim)
            # H полностью скрывает; тап по сцене возвращает
            page.keyboard.press("h")
            page.wait_for_selector("#preview-panel.off", state="attached")
            off = page.evaluate(MEASURE_JS)
            _boxes_equal(visible, off)
            page.keyboard.press("h")
            page.wait_for_selector("#preview-panel:not(.off)")
            # клавиши листают
            page.keyboard.press("ArrowRight")
            _wait_step(page, discuss_step + 1)
            page.keyboard.press("ArrowLeft")
            _wait_step(page, discuss_step)
            # свайп по сцене листает (Synthetic touch через CDP, Chromium)
            cdp = ctx.new_cdp_session(page)
            y = visible["stage"]["t"] + visible["stage"]["h"] / 2
            x0 = visible["stage"]["l"] + visible["stage"]["w"] * 0.8
            x1 = visible["stage"]["l"] + visible["stage"]["w"] * 0.2
            cdp.send(
                "Input.dispatchTouchEvent",
                {"type": "touchStart", "touchPoints": [{"x": x0, "y": y}]},
            )
            cdp.send(
                "Input.dispatchTouchEvent",
                {"type": "touchMove", "touchPoints": [{"x": (x0 + x1) / 2, "y": y}]},
            )
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            _wait_step(page, discuss_step + 1)
            # капитан на шаге записи ответа: панель выше формы и не пересекает её
            _goto_step(page, base, "player", answer_step, "&captain=1&team=1", event=GAME)
            page.wait_for_selector("#answer-form:not([hidden])")
            settle(page)
            m = page.evaluate(MEASURE_JS)
            assert m["form"] and m["panel"]
            assert not _intersects(m["panel"], m["form"]), (m["panel"], m["form"])
            assert m["panel"]["h"] <= 44 + 0.5, m["panel"]
            if viewport[0] <= 700:
                assert m["panel"]["w"] < viewport[0] * 0.8, m["panel"]
            # лист «⋯» поверх сцены, закрывается тапом вне и Esc
            page.click("[data-sheet-open]")
            page.wait_for_selector("#preview-sheet:not([hidden])")
            assert (
                page.evaluate(
                    "() => getComputedStyle(document.getElementById('preview-sheet')).position"
                )
                == "fixed"
            )
            page.keyboard.press("Escape")
            page.wait_for_selector("#preview-sheet", state="hidden")
            page.click("[data-sheet-open]")
            page.wait_for_selector("#preview-sheet:not([hidden])")
            page.mouse.click(5, 5)
            page.wait_for_selector("#preview-sheet", state="hidden")
            _boxes_equal(m, page.evaluate(MEASURE_JS))  # раскладка шага не изменилась
            assert not errors, errors
        finally:
            ctx.close()
    # ТВ: панель сама скрывается полностью через 3 с, сцена на месте
    ctx = _admin_context(browser_type, server, (1920, 1080))
    page = ctx.new_page()
    errors = _watch(page)
    try:
        page.goto(f"{base}/admin/events/{GAME}/preview/tv")
        page.wait_for_selector("#preview-panel")
        settle(page)
        before = page.evaluate(MEASURE_JS)
        page.wait_for_selector("#preview-panel.hidden", state="attached")
        _boxes_equal(before, page.evaluate(MEASURE_JS))
        page.mouse.move(20, 20)
        page.wait_for_selector("#preview-panel:not(.hidden)")
        assert not errors, errors
    finally:
        ctx.close()
