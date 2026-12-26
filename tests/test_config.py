import logging

from app import config
from app.config import Settings


def test_explicit_public_url_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_lan_ip", lambda: "192.168.1.5")
    s = Settings.from_env({"PUBLIC_URL": "http://quiz.example:8080/", "DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://quiz.example:8080"  # без завершающего слэша
    assert s.join_url("mock") == "http://quiz.example:8080/e/mock/join"


def test_public_url_defaults_to_lan_ip(tmp_path, monkeypatch, caplog):
    """Без PUBLIC_URL адрес для QR — адрес в локальной сети, а не localhost."""
    monkeypatch.setattr(config, "_lan_ip", lambda: "192.168.1.5")
    with caplog.at_level(logging.WARNING, logger="spy_quiz"):
        s = Settings.from_env({"DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://192.168.1.5:8000"
    assert "localhost" not in s.public_url
    assert not [r for r in caplog.records if "PUBLIC_URL" in r.getMessage()]


def test_loopback_fallback_warns(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "_lan_ip", lambda: "127.0.0.1")
    with caplog.at_level(logging.WARNING, logger="spy_quiz"):
        s = Settings.from_env({"PORT": "9000", "DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://127.0.0.1:9000"
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("PUBLIC_URL" in m for m in warnings), warnings


def test_generated_host_key_is_persisted(tmp_path):
    s = Settings.from_env({"DATA_DIR": str(tmp_path)})
    key = s.resolve_host_key()
    assert key and s.resolve_host_key() == key and (tmp_path / "host_key").is_file()
    fixed = Settings(port=1, host_key="k", data_dir=tmp_path, events_dir=tmp_path, public_url="u")
    assert fixed.resolve_host_key() == "k"


def test_dotenv_file_is_loaded_and_real_env_wins(tmp_path, monkeypatch):
    """Переменные берутся из .env; уже заданные в окружении не перезаписываются."""
    for key in ("PORT", "PUBLIC_URL", "DATA_DIR", "HOST_KEY"):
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


def test_container_without_public_url_warns_about_docker(monkeypatch, caplog, tmp_path):
    """В контейнере адрес не определяется: localhost + заметное предупреждение задать PUBLIC_URL."""
    monkeypatch.setattr(config, "in_container", lambda: True)
    monkeypatch.setattr(config, "_lan_ip", lambda: "172.17.0.2")
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    with caplog.at_level(logging.WARNING, logger="spy_quiz"):
        s = config.Settings.from_env({"DATA_DIR": str(tmp_path)})
    assert s.public_url == "http://localhost:8000"
    messages = [r.getMessage() for r in caplog.records]
    assert any("Docker" in m and "PUBLIC_URL=http://" in m for m in messages), messages


def test_docker_bridge_warned_only_inside_container(monkeypatch):
    assert not config.warn_if_loopback("http://172.17.0.2:8000")  # обычная сеть 172.x — молча
    assert config.warn_if_loopback("http://172.17.0.2:8000", container=True)


def test_lan_candidates_exclude_loopback_and_survive_no_network(monkeypatch):
    monkeypatch.setattr(config.socket, "gethostname", lambda: "h")
    monkeypatch.setattr(
        config.socket,
        "getaddrinfo",
        lambda *a, **k: [
            (None, None, None, "", ("127.0.0.1", 0)),
            (None, None, None, "", ("192.168.1.5", 0)),
            (None, None, None, "", ("192.168.1.5", 0)),
        ],
    )

    class FakeSocket:
        def __init__(self, *a, **k):
            pass

        def connect(self, addr):
            raise OSError("no route")

        def close(self):
            pass

    monkeypatch.setattr(config.socket, "socket", FakeSocket)
    assert config.lan_candidates() == ["192.168.1.5"]
    monkeypatch.setattr(
        config.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError())
    )
    assert config.lan_candidates() == [] and config._lan_ip() == "127.0.0.1"


def test_startup_lists_several_candidates(monkeypatch, capsys, tmp_path):
    """Несколько IPv4 (VPN и т.п.): при старте печатается список «возможные адреса для QR»."""
    import os

    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(config, "in_container", lambda: False)
    monkeypatch.setattr(config, "lan_candidates", lambda: ["192.168.1.5", "10.9.8.7"])
    monkeypatch.setattr(
        config,
        "settings",
        config.Settings(8000, "K", tmp_path, tmp_path, "http://192.168.1.5:8000"),
    )
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    with TestClient(app):
        out = capsys.readouterr().out
    assert (
        "возможные адреса для qr" in out.lower() and "192.168.1.5" in out and "10.9.8.7" in out
    ), out
    assert os.environ.get("PUBLIC_URL") is None
