from app.config import Settings


def test_defaults_and_urls(tmp_path):
    s = Settings.from_env({"DATA_DIR": str(tmp_path / "d"), "EVENTS_DIR": str(tmp_path / "e")})
    assert s.port == 8000 and s.host_key is None
    assert s.public_url == "http://localhost:8000"
    assert s.join_url("mock") == "http://localhost:8000/e/mock/join"
    assert s.join_url("mock").count("/e/mock/join") == 1


def test_generated_host_key_is_persisted(tmp_path):
    s = Settings.from_env({"DATA_DIR": str(tmp_path)})
    key = s.resolve_host_key()
    assert key and s.resolve_host_key() == key and (tmp_path / "host_key").is_file()
    fixed = Settings(port=1, host_key="k", data_dir=tmp_path, events_dir=tmp_path, public_url="u")
    assert fixed.resolve_host_key() == "k"
