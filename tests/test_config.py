from app import config
from app.config import Settings


def test_explicit_public_url_is_kept(tmp_path):
    s = Settings.from_env({"PUBLIC_URL": "http://quiz.example:8080/", "DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://quiz.example:8080"  # без завершающего слэша
    assert s.join_url("mock") == "http://quiz.example:8080/e/mock/join"


def test_public_url_defaults_to_localhost(tmp_path):
    s = Settings.from_env({"PORT": "9000", "DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://localhost:9000"


def test_warn_if_loopback():
    assert config.warn_if_loopback("http://localhost:8000")
    assert config.warn_if_loopback("http://127.0.0.1:8000")
    assert not config.warn_if_loopback("http://192.168.1.5:8000")


def test_from_env_does_not_touch_network(monkeypatch):
    import socket

    def boom(*args, **kwargs):
        raise AssertionError("from_env не должен обращаться к сети")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    s = Settings.from_env({"PORT": "9000"})
    assert s.public_url == "http://localhost:9000"


def test_from_env_and_dataclasses_replace(tmp_path):
    from dataclasses import replace

    base = Settings.from_env({"PORT": "9000"})
    s = replace(base, data_dir=tmp_path / "data", events_dir=tmp_path / "events")
    assert s.port == 9000
    assert s.data_dir == tmp_path / "data" and s.events_dir == tmp_path / "events"


def test_dotenv_file_is_loaded_and_real_env_wins(tmp_path, monkeypatch):
    """Переменные берутся из .env; уже заданные в окружении не перезаписываются."""
    for key in ("PORT", "PUBLIC_URL", "DATA_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PORT", "7000")  # окружение важнее файла
    monkeypatch.setenv("EVENTS_DIR", str(tmp_path / "ev"))
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# комментарий\nPORT=9001\nPUBLIC_URL="http://from-dotenv:9001"\nDATA_DIR=./tmpdata\n',
        encoding="utf-8",
    )
    assert config.load_env(env_file) is True
    s = Settings.from_env()
    assert s.port == 7000  # из окружения
    assert s.public_url == "http://from-dotenv:9001"
    assert str(s.data_dir) == "tmpdata"
    assert config.load_env(tmp_path / "missing.env") is False


def test_startup_warns_about_loopback(monkeypatch, caplog, tmp_path):
    import logging

    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(
        config,
        "settings",
        config.Settings(8000, tmp_path, tmp_path, "http://localhost:8000"),
    )
    with caplog.at_level(logging.WARNING, logger="spy_quiz"), TestClient(app):
        pass
    assert "ВНИМАНИЕ" in caplog.text and "PUBLIC_URL" in caplog.text


def test_healthz_without_database(tmp_path, monkeypatch):
    """/healthz отвечает 200 ok без БД — для Docker HEALTHCHECK."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
    )
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(create_app()) as client:
        r = client.get("/healthz")
        assert r.status_code == 200 and r.text == "ok"
        assert r.headers["content-type"].startswith("text/plain")
