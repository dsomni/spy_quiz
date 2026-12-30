"""E2E: превью вопроса с GIF показывается; картинка больше 5 МБ — понятная причина."""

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
