"""Обие фикстуры тестов: маркеры, дешёвый scrypt, сессионные браузеры Playwright.

Маркеры: tests/e2e → e2e + browser; tests/test_fallback_html.py → browser. Firefox запускается
только тестами с маркером firefox (по умолчанию deselect через addopts).
"""

import os
from pathlib import Path

import pytest

from app import accounts as A


def pytest_collection_modifyitems(config, items):
    root = config.rootpath
    for item in items:
        path = item.path
        rel = path.relative_to(root) if path.is_relative_to(root) else path
        parts = rel.parts
        if "e2e" in parts:
            item.add_marker(pytest.mark.e2e)
            item.add_marker(pytest.mark.browser)
        elif path.name == "test_fallback_html.py":
            item.add_marker(pytest.mark.browser)


@pytest.fixture(scope="session", autouse=True)
def cheap_scrypt():
    """Тесты хэшируют пароли с N=16 (verify_password берёт параметры из строки хэша)."""
    old = A.SCRYPT_N
    A.SCRYPT_N = 2**4
    yield
    A.SCRYPT_N = old


@pytest.fixture(scope="session")
def playwright():
    """Один Playwright на процесс (воркер xdist); skip, если браузеры не установлены."""
    try:
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Playwright не установлен: {e}")
    yield pw
    pw.stop()


def _launch(pw, name):
    try:
        return getattr(pw, name).launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"браузеры Playwright не установлены ({name}): {e}")


@pytest.fixture(scope="session")
def browser(playwright):
    """Chromium: один браузер на сессию/воркер; на тест создаётся только context."""
    b = _launch(playwright, "chromium")
    yield b
    b.close()


@pytest.fixture(scope="session")
def browser_firefox(playwright):
    """Firefox: лениво, только для тестов с маркером firefox."""
    b = _launch(playwright, "firefox")
    yield b
    b.close()


def settle(page):
    """Два кадра вместо фиксированной паузы: morph/fitStage синхронны, но кадр нужен для layout."""
    page.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")


def artifacts_dir() -> Path:
    """Каталог артефактов e2e (логи сервера и пр.) — отдельный на воркер xdist."""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    path = Path(__file__).resolve().parents[1] / "artifacts" / "e2e" / worker
    path.mkdir(parents=True, exist_ok=True)
    return path
