"""E2E в настоящем браузере: приложение под uvicorn во временном каталоге, мок через админку.

Скриншоты — в artifacts/e2e/ (в .gitignore). Если Playwright или браузеры не установлены — skip.
"""

import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright", reason="Playwright не установлен (uv sync --dev)")

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / "artifacts" / "e2e"
KEY = "e2ekey"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def current_slug(server) -> str:
    """Актуальный slug ведущего (меняется командой «Перевыпустить QR ведущего»)."""
    import urllib.request

    html = urllib.request.urlopen(f"{server['base']}/admin/{server['key']}", timeout=10).read()
    m = re.search(r'href="/e/mock/h/([A-Za-z0-9_-]+)"', html.decode())
    assert m is not None, "на странице админки нет ссылки ведущего"
    return m.group(1)


def _browsers_ready() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            b = p.chromium.launch()
            b.close()
            return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    if not _browsers_ready():
        pytest.skip("браузеры Playwright не установлены: uv run playwright install chromium")
    tmp = tmp_path_factory.mktemp("e2e")
    port = _free_port()
    env = {
        **os.environ,
        "PORT": str(port),
        "HOST_KEY": KEY,
        "DATA_DIR": str(tmp / "data"),
        "EVENTS_DIR": str(tmp / "events"),
        "PUBLIC_URL": f"http://127.0.0.1:{port}",
        "LOG_LEVEL": "DEBUG",
    }
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    log_file = open(ARTIFACTS / "server.log", "a", encoding="utf-8")  # noqa: SIM115 — закрывается в finally
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--port",
            str(port),
            "--host",
            "127.0.0.1",
        ],
        cwd=ROOT,
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        import urllib.request

        for _ in range(100):
            try:
                with urllib.request.urlopen(f"{base}/admin/{KEY}", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("сервер не поднялся")
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            req = p.request.new_context(base_url=base)
            r = req.post(f"/admin/{KEY}/mock", form={"id": "mock"}, max_redirects=0)
            assert r.status in (200, 303), r.status
            page = req.get(f"/admin/{KEY}").text()
            req.dispose()
        m = re.search(r'href="/e/mock/h/([A-Za-z0-9_-]+)"', page)
        assert m is not None, page[:200]
        slug = m.group(1)
        yield {"base": base, "slug": slug, "key": KEY}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


@pytest.fixture
def browser_name(request):
    """Имя браузера; переопределяется через indirect-параметризацию (browser_name)."""
    return getattr(request, "param", "chromium")


@pytest.fixture
def browser_type(browser_name):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = getattr(p, browser_name).launch()
        yield browser
        browser.close()


def shot(page, name: str) -> Path:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    path = ARTIFACTS / f"{name}.png"
    page.screenshot(path=str(path), full_page=False)
    return path
