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
