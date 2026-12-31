"""E2E: превью вопроса с GIF показывается; картинка больше 5 МБ — понятная причина."""

import re

import pytest
from PIL import Image

from .conftest import admin_post

pytest.importorskip("playwright", reason="Playwright не установлен")

EVENT = "gifprev"


def _gif(path, animated=True, size=(1200, 900)):
    count = 6 if animated else 1
    frames = [Image.new("RGB", size, (i * 20 % 255, 100, 200)) for i in range(count)]
    frames[0].save(
        path,
        "GIF",
        save_all=animated,
        append_images=frames[1:],
        duration=120,
        loop=0,
    )
    return path


def _login_user(page, base, login, password):
    page.goto(base + "/")
    page.fill("#login", login)
    page.fill("#password", password)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(base + "/")


def test_preview_with_gif_and_oversized_image(server, browser_type, tmp_path):
    import re

    base = server["base"]
    admin_post(server, f"/admin/events/{EVENT}/delete", {"confirm_id": EVENT})
    admin_post(server, "/admin/new", {"name": "GIF превью", "id": EVENT, "min_round_size": "1"})
    r = admin_post(
        server, f"/admin/events/{EVENT}/members/bulk", {"logins": "gifu", "max_questions": "3"}
    )
    match = re.search(r'data-password="(\w+)"', r.text)
    assert match is not None, r.text[:300]
    password = match.group(1)
    ctx = browser_type.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(15000)
    _login_user(page, base, "gifu", password)
    page.goto(f"{base}/e/{EVENT}/questions/new")
    page.fill("textarea[name=question_md]", "GIF вопрос")
    page.fill("textarea[name=answer_md]", "Ответ")
    # анимированный GIF: превью показывает его (первый кадр) в окне вопроса и разбора
    page.set_input_files("input[name=question_image]", str(_gif(tmp_path / "anim.gif")))
    page.click("#preview-btn")
    page.wait_for_selector("#preview-frame[srcdoc]")
    frame = page.frame_locator("#preview-frame")
    img = frame.locator(".preview-view[data-view=question] img.qimg")
    img.wait_for()
    assert img.first.evaluate("i => i.complete && i.naturalWidth > 0")
    assert "Превью не построено" not in page.inner_text("#preview-status")
    page.click('[data-preview-view="review"]')
    frame.locator(".preview-view[data-view=review]").wait_for()
    # картинка больше 5 МБ: причина показывается сразу, без запроса
    big = tmp_path / "big.gif"
    _gif(big, size=(1600, 1200))
    data = bytearray(big.read_bytes())
    data.extend(b"\x00" * (5 * 1024 * 1024 + 10 - len(data)))  # pad beyond the limit
    big.write_bytes(bytes(data))
    page.set_input_files("input[name=answer_image]", str(big))
    page.click("#preview-btn")
    page.wait_for_function(
        "document.querySelector('#preview-status').textContent.includes('больше 5 МБ')"
    )
    assert "big.gif" in page.inner_text("#preview-status")
    ctx.close()


def _admin_client(base):
    import httpx

    client = httpx.Client(base_url=base, follow_redirects=False, timeout=20)
    html = client.get("/").text
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None, html[:200]
    token = match.group(1)
    r = client.post(
        "/login",
        data={
            "login": "admin",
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
