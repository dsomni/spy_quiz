"""E2E (этап 15): полный день игры — от создания мероприятия до итогов, со скриншотами."""

import os
import sys
import uuid
from pathlib import Path

import pytest
from PIL import Image

from tests.conftest import settle

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "day"
SUFFIX = uuid.uuid4().hex[:5]  # сервер один на сессию: логины не должны повторяться
P1, P2, P3 = f"p1{SUFFIX}", f"p2{SUFFIX}", f"p3{SUFFIX}"
SHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
PHONE = {"width": 390, "height": 844}
DESK = {"width": 1366, "height": 900}


SHOTS_ENABLED = os.environ.get("SHOTS") == "1" or "--screenshots" in sys.argv


def _shot(page, name, full=False):
    """Скриншоты — только по флагу (SHOTS=1 или --screenshots), в обычном прогоне не снимаются."""
    if not SHOTS_ENABLED:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=full)


def _html(page):
    content = page.content()
    assert content.lstrip()[:15].lower().startswith("<!doctype html"), content[:120]
    return content


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def _check_player_chrome(page):
    """На каждом шаге у игрока: HTML (не JSON), «На главную» в шапке, нет «В админку»."""
    _html(page)
    assert page.locator("#app nav.nav a[href='/']").count() == 1, "нет «На главную»"
    assert page.locator("#app nav.nav").get_by_role("link", name="В админку").count() == 0


def _version(page):
    return page.evaluate("() => document.querySelector('#app')?.dataset.version")


def _wait_version(page, before):
    """Команда ведущего повышает версию игры — ждём её вместо фиксированной паузы."""
    page.wait_for_function(
        "(v) => document.querySelector('#app')?.dataset.version !== v", arg=before
    )


def _click(page, name, exact=False):
    before = _version(page)
    page.get_by_role("button", name=name, exact=exact).first.click()
    _wait_version(page, before)


def APP_HAS(text):
    return f"document.querySelector('#app').textContent.includes({text!r})"


def HEADER_HAS(text):
    return f"document.querySelector('#app .phead').textContent.includes({text!r})"


def _wait_phase(page, phase, timeout=30000):
    page.wait_for_function(
        f"() => document.querySelector('#app')?.dataset.phase === '{phase}'", timeout=timeout
    )


def test_full_game_day(server, browser_type, tmp_path):
    base = server["base"]
    # ---------- админ: мероприятие и участники ----------
    admin = browser_type.new_context(viewport=DESK)
    page = admin.new_page()
    page.set_default_timeout(15000)
    page.goto(f"{base}/?next=/admin")
    page.fill("#login", "admin")
    page.fill("#password", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")
    page.goto(f"{base}/admin")
    for btn in page.locator(f"button[data-delete='{EVENT}']").all():
        btn.click()
        page.locator("#delete-confirm").fill(EVENT)
        page.get_by_role("button", name="Удалить навсегда").click()
        page.wait_for_load_state()
    page.goto(f"{base}/admin/new")
    _shot(page, "01-admin-new")
    page.fill("input[name=name]", "День игры")
    page.fill("input[name=id]", EVENT)
    page.fill("input[name=min_round_size]", "2")
    page.get_by_role("button", name="Создать").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=members")
    page.fill("textarea[name=logins]", f"{P1}\n{P2}\n{P3}")
    page.fill("input[name=min_questions]", "1")
    page.fill("input[name=max_questions]", "3")
    page.get_by_role("button", name="Добавить", exact=True).click()
    page.wait_for_selector("#passwords-table")
    passwords = {}
    for row in page.locator("#passwords-table tbody tr").all():
        login = row.locator("td").nth(0).inner_text().strip()
        code = row.locator("[data-password]")
        if code.count():
            passwords[login] = code.first.get_attribute("data-password")
    assert set(passwords) == {P1, P2, P3}, passwords
    _shot(page, "02-admin-passwords")
    page.get_by_role("link", name="К участникам").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=members")
    page.get_by_role("button", name="Добавить меня участником").click()
    page.wait_for_load_state()
    _shot(page, "03-admin-members", full=True)
    page.goto(base + "/")  # админ — обычный пользователь: его карточка на главной

    # ---------- игроки: вопросы ----------
    image = tmp_path / "q.png"
    Image.new("RGB", (640, 360), (30, 120, 200)).save(image)
    players = {}
    for login in (P1, P2, P3):
        ctx = browser_type.new_context(viewport=PHONE)
        p = ctx.new_page()
        p.set_default_timeout(15000)
        _login_user(p, base, login, passwords[login])
        players[login] = (ctx, p)
    # page — админ-как-участник: ведущий по умолчанию и игрок
    players["admin"] = (admin, page)
    for login, (_ctx, p) in players.items():
        _html(p)
        assert p.locator(".event-card", has_text="День игры").count() == 1
        if login == P1:
            _shot(p, "04-home")
        p.get_by_role("link", name="Вопросы").first.click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions")
        if login == P1:
            _shot(p, "05-questions-empty")
        p.get_by_role("link", name="+ Добавить вопрос").click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions/new")
        p.fill("textarea[name=question_md]", f"Вопрос игрока {login}: что изображено на картинке?")
        p.fill("textarea[name=answer_md]", f"Ответ игрока {login}")
        p.fill("textarea[name=accepted_md]", f"зачётный {login}")
        p.fill("textarea[name=comment_md]", f"Комментарий {login}")
        p.fill("input[name=time_sec]", "15")
        p.set_input_files("input[name=question_image]", str(image))
        p.set_input_files("input[name=answer_image]", str(image))
        if login == P1:
            _shot(p, "06-question-form", full=True)
            p.click("#preview-btn")
            p.wait_for_selector("#preview-frame[srcdoc]")
            p.frame_locator("#preview-frame").get_by_text(f"Вопрос игрока {login}").first.wait_for()
            _shot(p, "07-question-preview", full=True)
        p.get_by_role("button", name="Сохранить").click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions")
        assert f"Вопрос игрока {login}" in p.locator("table.questions-table").inner_text()
        # редактирование: все тексты на месте
        p.locator("table.questions-table").get_by_role("link", name="Изменить").first.click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions/1")
        assert "что изображено на картинке?" in p.input_value("textarea[name=question_md]")
        assert f"Ответ игрока {login}" in p.input_value("textarea[name=answer_md]")
        assert f"зачётный {login}" in p.input_value("textarea[name=accepted_md]")
        p.fill("textarea[name=comment_md]", f"Комментарий {login} (обновлён)")
        p.get_by_role("button", name="Сохранить").click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions")
    p2 = players[P2][1]
    p2.locator("table.questions-table").get_by_role("link", name="Изменить").first.click()
    p2.wait_for_url(f"{base}/e/{EVENT}/questions/1")
    # повторное редактирование сохранило комментарий
    assert "(обновлён)" in p2.input_value("textarea[name=comment_md]")

    # ---------- админ закрывает приём ----------
    page.goto(f"{base}/admin/events/{EVENT}?tab=questions")
    page.get_by_role("button", name="Остановить приём").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=questions")
    assert "закрыт" in page.content()
    _shot(page, "08-admin-questions")

    # ---------- ведущий начинает с главной ----------
    page.goto(base + "/")
    card = page.locator(".event-card", has_text="День игры")
    assert card.get_by_role("link", name="Ведущий").count() == 1
    assert card.get_by_role("link", name="Играть").count() == 0  # ведущему — только пульт и ТВ
    _shot(page, "09-home")
    card.get_by_role("link", name="Ведущий").click()
    page.wait_for_url(f"{base}/e/{EVENT}/host")
    _wait_phase(page, "SETUP")
    assert "День игры" in page.locator(".hhead-app").inner_text()
    for n, name in ((0, "Синие"), (1, "Красные")):
        page.get_by_label(f"Название команды {n + 1}").fill(name)
        before = _version(page)
        page.locator("form.teams-form").nth(n).get_by_role("button").click()
        _wait_version(page, before)
    for login, team in ((P1, "1"), (P2, "1"), (P3, "2"), ("admin", "2")):
        before = _version(page)
        page.locator("tr", has_text=login).first.locator("select[name=team]").select_option(team)
        _wait_version(page, before)
    for login in (P1, P3):
        before = _version(page)
        row = page.locator("tr", has_text=login).first
        row.get_by_role("button", name="Сделать капитаном").click()
        _wait_version(page, before)
    _shot(page, "10-host-lobby", full=True)
    tv_ctx = browser_type.new_context(viewport={"width": 1920, "height": 1080})
    tv = tv_ctx.new_page()
    tv.set_default_timeout(15000)
    tv.goto(f"{base}/e/{EVENT}/tv")
    tv.wait_for_selector(".stage.lobby")
    lobby_text = tv.inner_text(".stage.lobby")
    assert f"★ {P1} · капитан" in lobby_text and f"★ {P3} · капитан" in lobby_text
    _shot(tv, "11-tv-lobby")
    for login in (P1, P2, P3):
        p = players[login][1]
        p.goto(base + "/")
        p.get_by_role("link", name="Играть").first.click()
        p.wait_for_url(f"{base}/e/{EVENT}/play")
        _check_player_chrome(p)
    captain_page = players[P1][1]
    captain_page.wait_for_function(HEADER_HAS("капитан"))  # команда и роль — в строке мероприятия
    assert "Ожидайте распределения" not in captain_page.locator("#app .phead").inner_text()
    assert "Красные" in p.locator("#app .phead-status").inner_text()
    _shot(players[P1][1], "12-player-lobby")

    # ---------- вопрос, запись ответа ----------
    _click(page, "Начать игру")
    _wait_phase(page, "READY")
    _click(page, "Начать раунд")
    _wait_phase(page, "Q_DISCUSS")
    p1 = players[P1][1]
    p1.wait_for_selector(".stage.question")
    _check_player_chrome(p1)
    assert "что изображено" in p1.inner_text(".stage.question")
    _shot(p1, "13-player-question")
    _shot(page, "14-host-question", full=True)
    _wait_phase(page, "Q_ANSWER", timeout=25000)
    p1.wait_for_selector("#answer-form:not([hidden])")
    p1.fill("#answer-form textarea", "Ответ синих")
    p1.get_by_role("button", name="Отправить").click()
    p1.wait_for_function(
        "document.querySelector('#answer-status').textContent.includes('Сохранено')"
    )
    host_stage = page.inner_text(".host-stage")
    assert "Капитаны записывают ответ на листок" in host_stage
    assert "что изображено" not in host_stage  # ведущий не видит вопрос при записи ответа
    _shot(page, "15-host-answer", full=True)
    _shot(p1, "16-player-answer")
    _click(page, "Пропустить вопрос")
    _wait_phase(page, "Q_WAIT")
    assert "Ответы приняты" in page.inner_text(".host-stage")
    assert "что изображено" not in page.inner_text(".host-stage")
    _click(page, "К следующему вопросу")
    for _ in range(3):
        _click(page, "Пропустить вопрос")
        _click(page, "К следующему вопросу" if _ < 2 else "К выбору крота")
    _wait_phase(page, "MOLE")

    # ---------- крот ----------
    p1.wait_for_selector("select[name=suspect]")  # страница игрока опрашивается независимо
    suspects = p1.locator("select[name=suspect] option").all_inner_texts()
    assert suspects == [P2], suspects
    # верное обвинение: вопрос игрока P2, подозреваемый P2 (автор)
    q_opt = p1.locator("select[name=question] option", has_text=f"игрока {P2}")
    p1.select_option("select[name=question]", value=q_opt.first.get_attribute("value"))
    p1.select_option("select[name=suspect]", P2)
    _shot(p1, "17-player-mole")
    p1.get_by_role("button", name="Обвинить").click()
    p1.wait_for_function(APP_HAS("Принято"))
    for login in (P2, P3):
        players[login][1].get_by_role("button", name="Пропустить, никого не обвиняю").click()
        players[login][1].wait_for_function(APP_HAS("Пропуск принят"))
    block = page.locator("#host-mole")
    block.wait_for()
    assert block.locator("select[name=suspect] option").all_inner_texts() == [P3]
    # неверное обвинение: тот же вопрос (автор P2), подозреваемый P3 — не автор
    q_opt = block.locator("select[name=question] option", has_text=f"игрока {P2}")
    page.select_option("#host-mole select[name=question]", value=q_opt.first.get_attribute("value"))
    page.select_option("#host-mole select[name=suspect]", P3)
    _shot(page, "18-host-mole", full=True)
    page.get_by_role("button", name="Обвинить").click()
    page.wait_for_function("document.querySelector('#mole-status').textContent.includes('Принято')")
    assert page.locator("#app.host-app .host-stage").count() == 1
    _check_player_chrome(p1)

    # ---------- проверка ----------
    _click(page, "К проверке")
    _wait_phase(page, "REVIEW")
    p1.wait_for_selector(".stage.review")
    _check_player_chrome(p1)
    assert p1.evaluate("() => document.documentElement.scrollHeight") <= 2 * 844 + 1
    _shot(p1, "19-player-review", full=True)
    _shot(page, "20-host-review", full=True)
    tv.wait_for_selector(".stage.review img.qimg")
    tv.wait_for_function(
        "() => [...document.querySelectorAll('.stage.review img.qimg')].every((i) => i.complete)"
    )
    settle(tv)
    tv_imgs = tv.locator(".stage.review img.qimg")
    assert tv_imgs.count() == 2  # картинка вопроса и картинка ответа — на ТВ
    for i in range(tv_imgs.count()):
        box = tv_imgs.nth(i).bounding_box()
        assert box and box["height"] > 20, (i, box)
    _shot(tv, "21-tv-review")
    for _ in range(4):
        for btn in page.locator(".team-mark").get_by_role("button", name="Верно", exact=True).all():
            before = _version(page)
            btn.click()
            _wait_version(page, before)
        _click(page, "Дальше")
    _wait_phase(page, "SCORES")
    tv.wait_for_selector(".stage.scores")
    _shot(tv, "22-tv-scores")

    # ---------- разбор и итоги ----------
    shot_summary = False
    _click(page, "К разбору")
    _wait_phase(page, "RECAP")
    # шаг 0 — вступительный экран «А сейчас — разбор!» на ТВ, у игрока и на пульте
    tv.wait_for_selector(".stage.recap .recap-intro")
    tv_text = tv.inner_text("#app")
    assert "А сейчас — разбор!" in tv_text and "Вопросов: 4" in tv_text
    p1.wait_for_selector(".recap-intro")
    assert "А сейчас — разбор!" in p1.inner_text("#app")
    assert "А сейчас — разбор!" in page.inner_text("#app")
    _shot(tv, "24-tv-recap-intro")
    _shot(p1, "24a-player-recap-intro")
    _click(page, "Дальше")
    p1.wait_for_selector(".recap-item")
    tv.wait_for_selector(".stage.recap .recap-item")
    assert "Ответ игрока" in tv.inner_text(".recap-side .answer")  # эталон виден на ТВ

    # шаг с автором, обвинениями (верное и неверное) и очками за вопрос; страница игрока
    # опрашивается каждые 2 с — ждём, пока она покажет тот же шаг, что и пульт
    def _player_syncs_step():
        head = page.inner_text(".recap-head .muted") if page.locator(".recap-head").count() else ""
        parts = head.split()
        if parts and parts[0] == "шаг":
            p1.wait_for_function(
                "(n) => document.querySelector('.recap-head .muted')?.textContent"
                ".includes('шаг ' + n + ' ')",
                arg=parts[1],
            )

    for _ in range(12):
        _click(page, "Дальше")
        _player_syncs_step()
        if p1.locator("table.points").count() and p1.locator(".accusations li").count():
            break
    p1.wait_for_selector("table.points")
    cells = p1.locator("table.points td:first-child").all_inner_texts()
    assert cells and all("\n" in c for c in cells), cells  # «логин» и «команда» на разных строках
    # цветовое кодирование: верное/неверное, +/−, «ответила» — зелёный/красный, текст сохранён
    assert p1.locator(".accusations li.ok").count() == 1
    assert p1.locator(".accusations li.bad").count() == 1
    acc_text = p1.inner_text(".accusations")
    assert "верно" in acc_text and "неверно" in acc_text and "+3" in acc_text and "-2" in acc_text
    colors = p1.evaluate(
        "() => ['.accusations li.ok', '.accusations li.bad', '.points td.plus',"
        " '.points td.minus'].map((s) => getComputedStyle(document.querySelector(s)).color)"
        ".concat([getComputedStyle(document.querySelector('.team-result.yes')).borderLeftColor])"
    )
    assert colors[0] == colors[2] == colors[4] and colors[1] == colors[3], colors
    assert colors[0] != colors[1]
    tv.wait_for_selector(".stage.recap .accusations li.ok")
    tv_colors = tv.evaluate(
        "() => ['.accusations li.ok', '.accusations li.bad']"
        ".map((s) => getComputedStyle(document.querySelector(s)).color)"
    )
    assert tv_colors[0] == colors[0] and tv_colors[1] == colors[1]
    _shot(p1, "23-player-recap", full=True)
    _shot(tv, "24-tv-recap")
    _check_player_chrome(p1)
    for _ in range(40):
        if page.get_by_role("link", name="Скачать итоги (CSV)").count():
            break
        _click(page, "Дальше")
        if not shot_summary and page.locator(".recap-title").count():
            tv.wait_for_selector(".recap-title")
            assert tv.locator("table.summary td.yes").count() >= 1
            _shot(tv, "24b-tv-recap-summary")
            shot_summary = True
    _wait_phase(page, "TOTALS")
    assert page.get_by_role("link", name="Скачать итоги (CSV)").count() == 1
    tv.wait_for_selector(".stage.totals")
    _shot(tv, "25-tv-totals")
    _shot(page, "26-host-totals", full=True)
    for login in (P1, P2, P3):
        _check_player_chrome(players[login][1])
        _html(players[login][1])
    assert "Победитель" in tv.inner_text("body")
    for ctx, _ in players.values():
        if ctx is not admin:
            ctx.close()
    tv_ctx.close()
    admin.close()
