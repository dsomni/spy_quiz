"""Резервный комплект — один HTML: самодостаточный файл, данные без авторов, интеграция."""

import base64
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import Settings
from app.db import Database
from app.fallback import ensure_fallback
from app.fallback_html import Roster, build
from app.service import create_mock_event, event_data, rules_text

ROOT = Path(__file__).resolve().parents[1]
ID_RE = re.compile(r"(?<![A-Za-z0-9_])u\d+-\d+(?![A-Za-z0-9_])")


def admin_login(client):
    page = client.get("/")
    token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
    r = client.post(
        "/login",
        data={"login": "admin", "password": "secret", "_csrf": token, "next": "/admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def admin_csrf(client):
    page = client.get("/admin")
    assert page.status_code == 200, page.text
    return re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]


@pytest.fixture
def mock(tmp_path):
    db = Database(tmp_path / "g.db")
    settings = SimpleNamespace(events_dir=tmp_path / "events", data_dir=tmp_path / "data")
    ev = create_mock_event(settings, db)
    data = event_data(tmp_path / "events", ev)
    return ev, data, rules_text(tmp_path / "events", "mock"), tmp_path, db


def public_view_of(path: Path) -> tuple[dict, dict]:
    """(#pub, #sec) из собранного файла — помощник для тестов."""
    text = Path(path).read_text(encoding="utf-8")
    pub_m = re.search(r'<script id="pub" type="application/json">(.*?)</script>', text, re.S)
    sec_m = re.search(r'<script id="sec" type="application/json">(.*?)</script>', text, re.S)
    assert pub_m is not None and sec_m is not None, "в файле нет блоков #pub/#sec"
    pub = json.loads(pub_m.group(1))
    sec = json.loads(base64.b64decode(sec_m.group(1).strip()).decode("utf-8"))
    return pub, sec


def kit_file(tmp_path, ev, data, rules, roster=None):
    return build(
        tmp_path / "fb" / "mock_game.html",
        ev,
        data,
        rules,
        tmp_path / "events",
        roster or Roster.from_db(None, "mock", data),
    )


def all_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from all_strings(k)
            yield from all_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from all_strings(v)


def test_file_is_self_contained_and_small(mock):
    ev, data, rules, tmp, db = mock
    path = kit_file(tmp, ev, data, rules, Roster.from_db(db, "mock", data))
    text = path.read_text(encoding="utf-8")
    assert path.stat().st_size < 2 * 1024 * 1024, path.stat().st_size
    assert "<script src" not in text and "<link " not in text and "@import" not in text
    assert "@font-face" not in text and "url(" not in text.replace("data:", "")
    urls = re.findall(r"https?://[^\s\"'<>]+", text)
    assert [u for u in urls if not u.startswith("http://www.w3.org/")] == [], urls  # только xmlns
    assert text.count('id="pub"') == 1 and text.count('id="sec"') == 1
    for name in ("scoring.js", "engine.js", "views_tv.js", "views_host.js", "fallback.css"):
        assert (ROOT / "app" / "fallback_tpl" / name).stat().st_size > 0
    assert "Scoring.compute" in text and "publicView" in text and "BroadcastChannel" in text


def test_authors_only_in_secret_block_and_roster(mock):
    ev, data, rules, tmp, db = mock
    path = kit_file(tmp, ev, data, rules, Roster.from_db(db, "mock", data))
    pub, sec = public_view_of(path)
    assert set(sec["authors"]) == {f"q{q.num}" for q in data.questions}
    assert sorted(set(sec["authors"].values())) == sorted(data.authors)
    for login in data.authors:
        pat = re.compile(rf"(?<![A-Za-z0-9_]){login}(?![A-Za-z0-9_])")
        # в pub логин встречается только как логин игрока в ростере
        others = [
            s for s in all_strings({k: v for k, v in pub.items() if k != "roster"}) if pat.search(s)
        ]
        assert others == [], (login, others[:3])
        roster_hits = [p for p in pub["roster"] if pat.search(p["login"])]
        assert all(p["login"] == login for p in roster_hits)
    text = path.read_text(encoding="utf-8")
    assert not ID_RE.search(text), "id вопроса с логином автора встречается в файле"
    # без ростера (никто не входил) — игроки берутся из авторов, но без авторства
    pub2, _ = public_view_of(kit_file(tmp, ev, data, rules))
    assert [p["login"] for p in pub2["roster"]] == list(data.authors)
    assert all(p["team"] is None and not p["captain"] for p in pub2["roster"])


def text_count_data_uris(pub):
    return sum(
        1
        for q in (x for rnd in pub["rounds"] for x in rnd)
        for k in ("question_image", "answer_image")
        if q[k]
    )


def test_questions_have_opaque_keys_and_images(mock):
    ev, data, rules, tmp, db = mock
    pub, sec = public_view_of(kit_file(tmp, ev, data, rules))
    flat = [q for rnd in pub["rounds"] for q in rnd]
    assert [q["num"] for q in flat] == [q.num for q in data.questions]
    assert all(re.fullmatch(r"q\d+", q["key"]) for q in flat)
    assert all("id" not in q and "author" not in q for q in flat)
    images = [q["question_image"] for q in flat if q["question_image"]]
    images += [q["answer_image"] for q in flat if q["answer_image"]]
    assert len(images) == 3
    assert all(uri.startswith("data:image/png;base64,") for uri in images)
    assert pub["team_names"] == ["Команда 1", "Команда 2"] and len(pub["rounds"]) == 2
    assert "<h2>Правила</h2>" in pub["rules_html"]


def test_kit_via_app_and_downloads(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
        admin_username="admin",
        admin_password="secret",
    )
    monkeypatch.setattr(config, "settings", settings)
    from app.main import app

    with TestClient(app) as client:
        admin_login(client)
        assert client.post(
            "/admin/mock",
            data={"id": "mock", "_csrf": admin_csrf(client)},
            follow_redirects=False,
        ).status_code in (200, 303)
        page = client.get("/admin").text
        assert "Мероприятия" in page and "pptx" not in page and "xlsx" not in page
        r = client.get("/admin/events/mock/fallback/game.html")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert 'id="pub"' in r.text and 'id="sec"' in r.text
        assert client.get("/e/mock/host/fallback/game.html").status_code == 200
        host = client.get("/e/mock/host").text
        assert "Резервный комплект (HTML)" in host and "game.html" in host
        # повторная генерация берёт состав из БД
        db = app.state.db
        db.upsert_player("mock", "u5", team=2, is_captain=False)
        db.set_team("mock", 1, "Синие")
        token = admin_csrf(client)
        r = client.post(
            "/e/mock/host/fallback",
            headers={"X-CSRF-Token": token},
            follow_redirects=False,
        )
        assert r.status_code == 303
        pub, _ = public_view_of(settings.events_dir / "mock" / "fallback" / "mock_game.html")
        assert pub["team_names"][0] == "Синие"
        assert {p["login"]: p["team"] for p in pub["roster"]}["u5"] == 2
        assert (
            client.post(
                "/admin/events/mock/fallback",
                data={"_csrf": admin_csrf(client)},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert client.get("/admin/events/mock/fallback/notes.txt").status_code == 404
        assert client.get("/admin/events/mock/fallback/game.pptx").status_code == 404  # легаси нет
        assert (
            client.post(
                "/admin/events/mock/fallback",
                data={"_csrf": admin_csrf(client)},
                follow_redirects=False,
            ).status_code
            == 303
        )
        r = client.post(
            "/admin/events/mock/delete",
            data={"_csrf": admin_csrf(client), "confirm_id": "mock"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and db.get_event("mock") is None


def test_ensure_fallback_creates_only_html(tmp_path):
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
    )
    db = Database(settings.data_dir / "game.db")
    ev = create_mock_event(settings, db)
    path = ensure_fallback(settings, ev, db)
    assert path.is_file() and path.name == "mock_game.html"
    assert [p.name for p in path.parent.iterdir()] == ["mock_game.html"]


def test_make_fallback_script(tmp_path):
    events, data_dir = tmp_path / "events", tmp_path / "data"
    db = Database(data_dir / "game.db")
    create_mock_event(SimpleNamespace(events_dir=events, data_dir=tmp_path / "data"), db)
    db.close()
    env = {"EVENTS_DIR": str(events), "DATA_DIR": str(data_dir), "PATH": "/usr/bin:/bin"}
    import os

    env = {**os.environ, **env}
    run = lambda *extra: subprocess.run(  # noqa: E731
        [sys.executable, str(ROOT / "scripts" / "make_fallback.py"), "mock", *extra],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=120,
    )
    r = run()
    assert r.returncode == 0, r.stderr
    assert "game.html" in r.stdout and "pptx" not in r.stdout
    out = events / "mock" / "fallback"
    assert (out / "mock_game.html").is_file() and not (out / "mock_game.pptx").exists()
    r = run()
    assert r.returncode == 0, r.stderr and (out / "mock_game.html").is_file()
    assert sorted(p.name for p in out.iterdir()) == ["mock_game.html"]
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_fallback.py"), "nope"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=120,
    )
    assert r.returncode == 1 and "не найдено" in r.stdout
    text = (out / "mock_game.html").read_text(encoding="utf-8")
    assert not ID_RE.search(text)


def test_kit_images_have_no_exif(tmp_path, mock):
    """Картинки в data: URI перекодируются как публичные копии: без EXIF и метаданных автора."""
    import base64
    import io

    from PIL import Image

    from app.service import image_data_uri as _data_uri

    ev, data, rules, tmp, db = mock
    src = tmp / "events" / "mock" / "assets" / "u1-1-q.jpg"
    exif = Image.Exif()
    exif[0x010E] = "Автор вопроса u1"
    Image.new("RGB", (64, 48), (10, 200, 10)).save(src, "JPEG", exif=exif.tobytes())
    assert Image.open(src).getexif()  # в исходнике EXIF есть
    uri = _data_uri(src)
    assert uri.startswith("data:image/jpeg;base64,")
    raw = base64.b64decode(uri.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as copy:
        assert copy.size == (64, 48) and not copy.getexif()
    # анимированный GIF перекодируется в статичный GIF
    gif = src.with_name("anim.gif")
    frames = [Image.new("RGB", (16, 16), (i * 50, 0, 0)) for i in range(2)]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=100)
    assert _data_uri(gif).startswith("data:image/gif;base64,")


def _pub_of(text: str) -> dict:
    m = re.search(r'<script id="pub" type="application/json">(.*?)</script>', text, re.S)
    assert m is not None, "в файле нет блока #pub"
    return json.loads(m.group(1))


def test_download_rebuilds_kit_with_current_roster(tmp_path, monkeypatch):
    """Скачивание всегда пересобирает комплект: состав и капитаны актуальные, есть generated_at."""
    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
        admin_username="admin",
        admin_password="secret",
    )
    monkeypatch.setattr(config, "settings", settings)
    from app.main import app

    with TestClient(app) as client:
        admin_login(client)
        client.post(
            "/admin/mock",
            data={"id": "mock", "_csrf": admin_csrf(client)},
            follow_redirects=False,
        )
        db = app.state.db
        first = client.get("/e/mock/host/fallback/game.html").text
        pub = _pub_of(first)
        assert {p["login"]: p["team"] for p in pub["roster"]} == {
            "u1": 1,
            "u2": 2,
            "u3": 1,
            "u4": 2,
        }
        assert pub["generated_at"]
        db.upsert_player("mock", "u3", team=2, is_captain=False)  # смена команды
        db.set_team("mock", 1, "Синие")
        second = client.get("/e/mock/host/fallback/game.html").text
        pub2 = _pub_of(second)
        assert {p["login"]: p["team"] for p in pub2["roster"]}["u3"] == 2
        assert pub2["team_names"][0] == "Синие" and "Синие" in second
        # игрок без команды тоже входит в ростер
        db.upsert_player("mock", "u5", team=None, is_captain=False)
        third = client.get("/admin/events/mock/fallback/game.html").text
        roster = _pub_of(third)["roster"]
        assert "u5" in {p["login"] for p in roster} and len(roster) == 5
        assert "Сгенерирован:" in third


def test_kit_uses_sub_class_for_login_team_pairs(mock):
    """В резервном комплекте пара «логин / команда» — .sub (блок под логином)."""
    ev, data, rules, tmp_path, _db = mock
    html = kit_file(tmp_path, ev, data, rules).read_text(encoding="utf-8")
    assert ".sub { display:block" in html and "<small>" not in html
    assert '<span class="sub">' in html


def test_draft_kit_during_intake_without_questions_json(tmp_path):
    """Черновик комплекта во время сбора: из БД, без questions.json/assets/data/public."""
    from types import SimpleNamespace

    from app.fallback import draft_path, ensure_fallback, is_draft_mode, read_draft_info
    from app.service import RuleError

    settings = SimpleNamespace(
        events_dir=tmp_path / "events", data_dir=tmp_path / "data", admin_username=None
    )
    settings.events_dir.mkdir(parents=True)
    (settings.events_dir / "ev").mkdir()
    (settings.events_dir / "ev" / "rules.md").write_text("# Правила", encoding="utf-8")
    db = Database(tmp_path / "g.db")
    db.create_event("ev", "Черновик", seed=3, min_round_size=2, managed=True, intake_open=True)
    for i in range(1, 4):
        db.create_user(f"u{i}", "x")
        db.add_membership("ev", f"u{i}", 0, 5)
        for j in (1, 2):
            db.upsert_question(
                "ev", f"u{i}", j, question_md=f"В{i}{j}", answer_md=f"О{i}{j}", time_sec=60
            )
    public_dir = settings.data_dir / "public" / "ev"
    public_dir.mkdir(parents=True)
    (public_dir / "keep.png").write_bytes(b"png")
    ev = db.get_event("ev")
    assert ev is not None and is_draft_mode(settings, ev)

    path = ensure_fallback(settings, ev, db)
    html = path.read_text(encoding="utf-8")
    assert '"draft":{"questions":6,"authors":3,' in html  # данные плашки в #pub
    assert "draft-badge" in html and "ЧЕРНОВИК: " in html  # плашка в views_tv/views_host
    assert not (settings.events_dir / "ev" / "questions.json").exists()
    assert not (settings.events_dir / "ev" / "assets").exists()
    assert (public_dir / "keep.png").read_bytes() == b"png"  # data/public не тронут
    assert sorted(p.name for p in (settings.events_dir / "ev" / "fallback").iterdir()) == [
        "ev_draft.json",
        "ev_game.html",
    ]
    info = read_draft_info(settings.events_dir, "ev")
    assert info is not None
    assert info["questions"] == 6 and info["authors"] == 3 and info["generated_at"]
    # невалидный вопрос пропускается с предупреждением, остальные — в комплекте
    db.upsert_question("ev", "u1", 3, question_md="Без ответа", answer_md="", time_sec=60)
    path = ensure_fallback(settings, ev, db)
    html = path.read_text(encoding="utf-8")
    assert '"draft":{"questions":6,"authors":3,"skipped":[{"id":"u1-3"' in html
    info = read_draft_info(settings.events_dir, "ev")
    assert info is not None and info["skipped"] == 1
    # все вопросы невалидны — RuleError
    for i in range(1, 4):
        db.delete_questions("ev", f"u{i}")
    db.upsert_question("ev", "u1", 1, question_md="Пусто", answer_md="", time_sec=60)
    with pytest.raises(RuleError, match="нет ни одного готового вопроса"):
        ensure_fallback(settings, ev, db)
    assert draft_path(settings.events_dir, "ev").is_file()  # прежний черновик остался


def test_draft_is_replaced_by_clean_kit_after_intake_close(tmp_path):
    """После закрытия приёма — чистовой комплект без плашки, _draft.json удалён; после
    возобновления приёма комплект снова черновик из новых вопросов, а не из старого среза."""
    from app import service
    from app.config import Settings
    from app.fallback import draft_path, ensure_fallback, read_draft_info

    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
    )
    settings.events_dir.mkdir(parents=True)
    db = Database(tmp_path / "g.db")
    db.create_event("ev", "Срез", seed=3, min_round_size=2, managed=True, intake_open=True)
    db.create_user("u1", "x")
    db.add_membership("ev", "u1", 0, 5)
    db.upsert_question("ev", "u1", 1, question_md="Старый вопрос", answer_md="О", time_sec=60)
    ev = db.get_event("ev")
    assert ev is not None
    ensure_fallback(settings, ev, db)
    assert draft_path(settings.events_dir, "ev").is_file()
    report = service.build_questions_from_db(settings, db, "ev")
    assert report["ok"], report
    assert not draft_path(settings.events_dir, "ev").exists()
    html = (settings.events_dir / "ev" / "fallback" / "ev_game.html").read_text(encoding="utf-8")
    assert '"draft":null' in html and "Старый вопрос" in html
    # возобновили приём и добавили вопрос: комплект — черновик с новым вопросом
    db.update_event("ev", intake_open=1)
    db.upsert_question("ev", "u1", 2, question_md="Новый вопрос", answer_md="О2", time_sec=60)
    ev = db.get_event("ev")
    assert ev is not None
    ensure_fallback(settings, ev, db)
    html = (settings.events_dir / "ev" / "fallback" / "ev_game.html").read_text(encoding="utf-8")
    assert '"draft":{"questions":2,' in html and "Новый вопрос" in html
    qjson = (settings.events_dir / "ev" / "questions.json").read_text(encoding="utf-8")
    assert qjson.count("Старый вопрос") == 1  # старый срез не тронут
    info = read_draft_info(settings.events_dir, "ev")
    assert info is not None and info["questions"] == 2
