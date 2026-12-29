"""Скрипты запуска: dev.sh не должен подменять адрес для QR (по умолчанию localhost:$PORT)."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_prefix(script: str, marker: str, env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """Начало скрипта (до marker) идёт из временной копии: без .env и uv, в чистом окружении."""
    (tmp_path / "scripts").mkdir()
    head = (ROOT / script).read_text(encoding="utf-8").split(marker, 1)[0]
    (tmp_path / "scripts" / "dev.sh").write_text(head, encoding="utf-8")
    code = 'source "$0"; env | grep -E "^(PORT|PUBLIC_URL)=" || true'
    res = subprocess.run(
        ["bash", "-c", code, "scripts/dev.sh"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    return dict(line.split("=", 1) for line in res.stdout.splitlines() if "=" in line)


def test_dev_sh_does_not_force_public_url_to_localhost(tmp_path):
    """Без PUBLIC_URL в окружении dev.sh не экспортирует его: приложение возьмёт localhost:$PORT."""
    exported = _run_prefix("scripts/dev.sh", "command -v uv", {"PATH": "/usr/bin:/bin"}, tmp_path)
    assert exported["PORT"] == "8000"
    assert "PUBLIC_URL" not in exported, exported


def test_dev_sh_keeps_explicit_public_url_and_port(tmp_path):
    exported = _run_prefix(
        "scripts/dev.sh",
        "command -v uv",
        {"PATH": "/usr/bin:/bin", "PUBLIC_URL": "http://q:1", "PORT": "9000"},
        tmp_path,
    )
    assert exported == {"PORT": "9000", "PUBLIC_URL": "http://q:1"}


def test_docker_scripts_warn_about_localhost():
    """В контейнере адрес не определить: дефолт localhost допустим, но скрипты предупреждают."""
    text = (ROOT / "scripts" / "docker-up.sh").read_text(encoding="utf-8")
    assert "ВНИМАНИЕ" in text and "PUBLIC_URL=http://" in text  # подсказка задать адрес хоста
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "PUBLIC_URL" in compose  # переменная передаётся в контейнер


def test_build_files_pin_uv_and_default_public_url():
    """Dockerfile: uv закреплён и HEALTHCHECK; compose: PUBLIC_URL с PORT по умолчанию."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ghcr.io/astral-sh/uv:" in dockerfile and ":latest" not in dockerfile
    assert "HEALTHCHECK" in dockerfile and "/healthz" in dockerfile
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "PUBLIC_URL:-http://localhost:${PORT:-8000}" in compose
