"""E2E (ТЗ 13.2): аккаунты → вопросы с превью → закрытие → два раунда → CSV → ZIP."""

import re
from pathlib import Path

import pytest
from PIL import Image

from .conftest import ARTIFACTS

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "e2eacct"
SHOTS = ARTIFACTS / "screenshots"


def _shot(page, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=False)


def _click(page, name, exact=False):
    page.get_by_role("button", name=name, exact=exact).first.click()
    page.wait_for_timeout(350)


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def test_accounts_intake_end_to_end(server, browser_type, tmp_path):
    base = server["base"]
    context = browser_type.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(12000)

    # --- скриншот входа ---
    page.goto(base + "/")
    _shot(page, "01-login")

    # --- админ: вход и создание accounts-мероприятия ---
    page.goto(base + "/admin/login")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", "secret")
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/admin")
    page.goto(base + "/admin/new")
    _shot(page, "10-admin-new")
    page.fill("input[name=name]", "E2E аккаунты")
    page.fill("input[name=id]", EVENT)
    page.fill("input[name=min_round_size]", "2")
    page.get_by_role("button", name="Создать").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=members")

    # --- массовое добавление 4 участников ---
    page.fill("textarea[name=logins]", "p1\np2\np3\np4")
    page.fill("input[name=min_questions]", "1")
    page.fill("input[name=max_questions]", "2")
    page.get_by_role("button", name="Добавить", exact=True).click()
    page.wait_for_selector("#passwords-table")
    _shot(page, "08-passwords")
    passwords = {}
    for row in page.locator("#passwords-table tbody tr").all():
        login = row.locator("td").nth(0).inner_text().strip()
        code = row.locator("[data-password]")
        if code.count():
            passwords[login] = code.first.get_attribute("data-password")
    assert set(passwords) == {"p1", "p2", "p3", "p4"}, passwords

    # --- назначение ведущего u1 ---
    page.get_by_role("link", name="К участникам").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=members")
    _shot(page, "02-admin-members")
    page.locator('form[action$="/host"] select').select_option("p1")
    page.locator('form[action$="/host"] button').click()
    page.wait_for_load_state()

    # --- участники пишут вопросы с картинкой и превью ---
    image_path = tmp_path / "question.png"
    Image.new("RGB", (64, 64), (30, 120, 200)).save(image_path)
    member_pages = {}
    for login in ("p1", "p2", "p3", "p4"):
        ctx = browser_type.new_context(viewport={"width": 1440, "height": 900})
        p = ctx.new_page()
        p.set_default_timeout(12000)
        _login_user(p, base, login, passwords[login])
        if login == "p1":
            _shot(p, "03-home")
        p.get_by_role("link", name="Вопросы").click()
        p.wait_for_url(f"{base}/e/{EVENT}/questions")
        for n in (1, 2):
            p.get_by_role("link", name="+ Добавить вопрос").click()
            p.wait_for_url(f"{base}/e/{EVENT}/questions/new")
            p.fill("textarea[name=question_md]", f"Вопрос участника {login} №{n}")
            p.fill("textarea[name=answer_md]", f"Ответ участника {login} №{n}")
            p.fill("textarea[name=accepted_md]", "зачётный вариант")
            p.fill("textarea[name=comment_md]", "комментарий")
            p.set_input_files("input[name=question_image]", str(image_path))
            p.click("#preview-btn")
            p.wait_for_selector("#preview-frame[srcdoc]")
            frame = p.frame_locator("#preview-frame")
            frame.get_by_text(f"Вопрос участника {login} №{n}").first.wait_for()
            p.click('[data-preview-view="review"]')
            frame.get_by_text(f"Ответ участника {login} №{n}").first.wait_for()
            if login == "p1" and n == 1:
                _shot(p, "04-question-preview")
            p.get_by_role("button", name="Сохранить").click()
            p.wait_for_url(f"{base}/e/{EVENT}/questions")
        member_pages[login] = p

    # --- админ закрывает приём ---
    page.goto(f"{base}/admin/events/{EVENT}?tab=questions")
    _shot(page, "05-admin-questions")
    page.get_by_role("button", name="Остановить приём").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}?tab=questions")
    assert "закрыт" in page.content()
    page.goto(f"{base}/admin/events/{EVENT}/questions-preview")
    page.get_by_role("button", name="Показать вопросы").click()
    page.get_by_role("button", name="Показать", exact=True).click()
    page.wait_for_selector(".preview-card")
    _shot(page, "06-admin-questions-preview")

    # --- все входят в игру, u1 открывает пульт ---
    for _login, p in member_pages.items():
        p.goto(base + "/")
        p.get_by_role("link", name="Играть").click()
        p.wait_for_url(f"{base}/e/{EVENT}/play")
    host = member_pages["p1"]
    host.goto(base + "/")
    host.get_by_role("link", name="Ведущий").click()
    host.wait_for_url(f"{base}/e/{EVENT}/host")

    # --- команды и капитаны ---
    host.get_by_label("Название команды 1").fill("Синие")
    host.locator("form.teams-form").nth(0).get_by_role("button").click()
    host.wait_for_timeout(300)
    host.get_by_label("Название команды 2").fill("Красные")
    host.locator("form.teams-form").nth(1).get_by_role("button").click()
    host.wait_for_timeout(300)
    for login, team in (("p1", "1"), ("p2", "1"), ("p3", "2"), ("p4", "2")):
        row = host.locator("tr", has_text=login).first
        row.locator('select[name="team"]').select_option(team)
        row.get_by_role("button", name="В команду").click()
        host.wait_for_timeout(250)
    for login in ("p1", "p3"):
        row = host.locator("tr", has_text=login).first
        row.get_by_role("button", name="Капитан", exact=False).click()
        host.wait_for_timeout(250)
    _click(host, "Начать игру")

    # --- два раунда ---
    for rnd in (1, 2):
        _click(host, "Начать раунд")
        for i in range(4):
            _click(host, "Пропустить вопрос")
            _click(host, "К следующему вопросу" if i < 3 else "К выбору крота")
        _click(host, "К проверке")
        for _ in range(4):
            marks = host.locator(".team-mark")
            for j in range(marks.count()):
                marks.nth(j).get_by_role("button", name="Верно", exact=True).click()
                host.wait_for_timeout(150)
            _click(host, "Дальше")
        if rnd == 1:
            _click(host, "Следующий раунд")
        else:
            _click(host, "К разбору")

    # --- разбор до итогов и CSV ---
    for _ in range(30):
        if host.get_by_role("link", name="Скачать итоги (CSV)").count():
            break
        btn = host.get_by_role("button", name="Дальше")
        if btn.count():
            btn.first.click()
            host.wait_for_timeout(250)
        else:
            break
    assert host.get_by_role("link", name="Скачать итоги (CSV)").count() == 1
    with host.expect_download() as dl:
        host.get_by_role("link", name="Скачать итоги (CSV)").click()
    csv_path = dl.value.path()
    assert Path(csv_path).is_file()

    # --- выгрузка ZIP и восстановление ---
    page.goto(base + "/admin")
    _shot(page, "09-admin-events-zip")
    page.goto(f"{base}/admin/events/{EVENT}")
    with page.expect_download() as dl:
        page.get_by_role("link", name="Скачать ZIP", exact=True).click()
    zip_path = dl.value.path()
    page.goto(base + "/admin")
    page.locator("#import-zip input[name=file]").set_input_files(zip_path)
    page.locator("#import-zip input[name=id]").fill(EVENT + "-restored")
    page.locator("#import-zip").get_by_role("button", name="Восстановить").click()
    page.wait_for_url(f"{base}/admin/events/{EVENT}-restored")
    assert "восстановлено" in page.content()
    _shot(page, "07-admin-restored")

    context.close()
    for p in member_pages.values():
        p.context.close()


def _admin_client(base):
    import httpx

    client = httpx.Client(base_url=base, follow_redirects=False, timeout=20)
    html = client.get("/admin/login").text
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None, html[:200]
    token = match.group(1)
    r = client.post(
        "/admin/login",
        data={
            "username": "admin",
            "password": "secret",
            "_csrf": token,
            "next": "/admin",
        },
    )
    assert r.status_code in (200, 303)
    return client


def _csrf(client, path):
    html = client.get(path).text
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None, html[:200]
    return match.group(1)


def test_preview_long_text_fits(server, browser_type):
    base = server["base"]
    event = "longtext"
    admin = _admin_client(base)
    token = _csrf(admin, "/admin/new")
    r = admin.post(
        "/admin/new",
        data={
            "name": "Длинный текст",
            "id": event,
            "min_round_size": "2",
            "access_mode": "accounts",
            "_csrf": token,
        },
    )
    assert r.status_code == 303, r.text
    token = _csrf(admin, f"/admin/events/{event}?tab=members")
    r = admin.post(
        f"/admin/events/{event}/members/bulk",
        data={"logins": "long", "min_questions": "0", "max_questions": "1", "_csrf": token},
    )
    assert r.status_code == 200
    match = re.search(r'data-password="([^"]+)"', r.text)
    assert match is not None, r.text[:200]
    password = match.group(1)
    long_question = ("Очень длинный вопрос для проверки переполнения экрана. " * 90)[:3900]
    long_answer = ("Длинный ответ. " * 60)[:950]
    for width, height in ((1280, 720), (1920, 1080)):
        ctx = browser_type.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        page.set_default_timeout(12000)
        _login_user(page, base, "long", password)
        page.get_by_role("link", name="Вопросы").click()
        page.get_by_role("link", name="+ Добавить вопрос").click()
        page.fill("textarea[name=question_md]", long_question)
        page.fill("textarea[name=answer_md]", long_answer)
        page.click("#preview-btn")
        page.wait_for_selector("#preview-frame[srcdoc]")
        frame = page.frame_locator("#preview-frame")
        frame.locator(".stage.question").wait_for()
        for view in ("question", "review"):
            if view == "review":
                page.click('[data-preview-view="review"]')
            frame.locator(f".preview-view[data-view='{view}']").wait_for()
            metrics = frame.locator("body").evaluate(
                "el => ({sw: el.scrollWidth, sh: el.scrollHeight,"
                " cw: el.clientWidth, ch: el.clientHeight})"
            )
            assert metrics["sw"] <= 1921, metrics
            assert metrics["sh"] <= 1081, metrics
        ctx.close()
