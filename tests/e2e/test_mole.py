"""E2E (этап 6): селектор подозреваемых видим и выбирается; ведущий-игрок обвиняет с пульта."""

import pytest

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "mole"


def _login_user(page, base, login, password="1234"):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def _to_mole(server):
    admin_post(server, f"/e/{EVENT}/host/cmd/start_game", {})
    admin_post(server, f"/e/{EVENT}/host/cmd/start_round", {})
    for _ in range(4):
        admin_post(server, f"/e/{EVENT}/host/cmd/skip_question", {})
        admin_post(server, f"/e/{EVENT}/host/cmd/next", {})


def test_player_suspect_options_are_visible_and_selectable(server, browser_type):
    base = server["base"]
    assert admin_post(server, "/admin/mock", {"id": EVENT}).status_code == 200
    # отдельное имя, чтобы карточка не совпадала с «Моковое мероприятие» других тестов
    admin_post(
        server, f"/admin/events/{EVENT}/settings", {"name": "Демо крота", "min_round_size": "4"}
    )
    _to_mole(server)
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    _login_user(page, base, "u1")
    page.goto(f"{base}/e/{EVENT}/play")
    select = page.locator("select[name=suspect]")
    select.wait_for()
    options = select.locator("option")
    assert options.count() == 1 and options.first.inner_text() == "u3"
    styles = page.evaluate(
        """() => { const s = document.querySelector('select[name=suspect]');
        const o = s.options[0]; const cs = getComputedStyle(s), co = getComputedStyle(o);
        return {scheme: cs.colorScheme, sc: cs.color, sb: cs.backgroundColor, oc: co.color}; }"""
    )
    assert styles["scheme"] == "dark", styles
    assert styles["oc"] not in ("rgb(0, 0, 0)", ""), styles  # не чёрный на тёмном
    assert styles["oc"] != styles["sb"], styles
    assert styles["sc"] != styles["sb"], styles
    labels = page.locator("select[name=question] option").all_inner_texts()
    assert labels and all(" · " in label for label in labels)
    assert all(len(label.split(" · ", 1)[1]) <= 31 for label in labels)
    # выбор переживает опрос (кто-то другой действует), затем обвинение принимается
    select.select_option("u3")
    before = page.evaluate("() => document.querySelector('#app').dataset.version")
    # другой игрок действует (пропускает) — версия растёт, страница u1 морфится опросом:
    # выбор в селекторе должен пережить morph
    u2_ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    u2 = u2_ctx.new_page()
    u2.set_default_timeout(12000)
    _login_user(u2, base, "u2", "1234")
    u2.goto(f"{base}/e/{EVENT}/play")
    u2.wait_for_selector("button:has-text('Пропустить, никого не обвиняю')")
    u2.get_by_role("button", name="Пропустить, никого не обвиняю").click()
    page.wait_for_function(
        "(v) => document.querySelector('#app').dataset.version !== v", arg=before
    )
    assert select.input_value() == "u3"
    u2_ctx.close()
    page.get_by_role("button", name="Обвинить").click()
    page.wait_for_function("document.querySelector('#app').textContent.includes('Принято')")
    assert "Жетон раунда: 0/1" in page.locator("#app").inner_text()
    ctx.close()


def _click(page, name, exact=False):
    before = page.evaluate("() => document.querySelector('#app').dataset.version")
    page.get_by_role("button", name=name, exact=exact).first.click()
    page.wait_for_function(
        "(v) => document.querySelector('#app').dataset.version !== v", arg=before
    )


def _wait_phase(page, phase, timeout=20000):
    page.wait_for_function(
        f"() => document.querySelector('#app')?.dataset.phase === '{phase}'", timeout=timeout
    )


def test_host_who_plays_accuses_from_panel(server, browser_type):
    """Ведущий-игрок: блок крота появляется сразу в ответе команды «К выбору крота» и в опросе.

    До исправления представление пульта собиралось без login (do_host_core) — в ответе на
    команду ведущий-игрок видел «Вы не играете» до следующего опроса.
    """
    base = server["base"]
    assert admin_post(server, "/admin/mock", {"id": EVENT}).status_code == 200  # свой воркер
    ctx = browser_type.new_context(viewport={"width": 1366, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(15000)
    page.goto(f"{base}/?next=/admin")
    page.fill("#login", "admin")
    page.fill("#password", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(f"{base}/admin")
    admin_post(server, f"/e/{EVENT}/host/cmd/reset", {})  # после прошлого теста — снова SETUP
    page.goto(f"{base}/admin/events/{EVENT}?tab=members")
    page.get_by_role("button", name="Добавить меня участником").click()
    page.wait_for_load_state()
    assert admin_post(server, f"/e/{EVENT}/host/cmd/assign_team", {"login": "admin", "team": "1"})
    page.goto(f"{base}/e/{EVENT}/host")
    _wait_phase(page, "SETUP")
    _click(page, "Начать игру")
    _wait_phase(page, "READY")
    _click(page, "Начать раунд")
    _wait_phase(page, "Q_DISCUSS")
    for i in range(4):
        _click(page, "Пропустить вопрос")
        label = "К следующему вопросу" if i < 3 else "К выбору крота"
        if i < 3:
            _click(page, label)
        else:
            with page.expect_response(lambda r: r.url.endswith("/host/cmd/next")) as resp:
                page.get_by_role("button", name=label).click()
            body = resp.value.text()
            assert 'id="host-mole"' in body, body[:300]  # cmd-ответ: блок уже есть
            assert "Вы не играете" not in body and 'name="suspect"' in body
    _wait_phase(page, "MOLE")
    block = page.locator("#host-mole")
    block.wait_for()
    assert block.locator("select[name=suspect] option").all_inner_texts() == ["u1", "u3"]
    block.locator("select[name=question]").select_option("1")
    block.locator("select[name=suspect]").select_option("u3")
    page.get_by_role("button", name="Обвинить").click()
    page.wait_for_function("document.querySelector('#mole-status').textContent.includes('Принято')")
    assert page.locator("#app.host-app .host-stage").count() == 1  # пульт не заменён игроком
    page.wait_for_function("!document.querySelector('#host-mole form')")
    assert "Готово 1/5" in page.locator(".big-num").inner_text()
    ctx.close()
