"""Проверки runtime-зависимостей, которые нужны вне dev-окружения."""

import tomllib
from pathlib import Path


def test_python_pptx_is_runtime_dependency():
    data = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    deps = data["project"]["dependencies"]
    assert any("python-pptx" in d for d in deps), deps
    dev = data.get("dependency-groups", {}).get("dev", [])
    assert not any("python-pptx" in d for d in dev), "python-pptx должен быть только в runtime"
