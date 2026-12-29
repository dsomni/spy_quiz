"""Публичные копии картинок: токены вместо имён с логинами авторов, без EXIF, стабильные токены."""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config
from app.config import Settings
from app.db import Database
from app.game import Game, host_command
from app.main import app
from app.render import build_view, templates
from app.service import PublishError, _publish_copy

TOKEN_RE = re.compile(r"^/public/ev/[0-9a-f]{16}\.(jpg|png|gif|webp)$")
T0 = 1_000_000.0


def _jpeg_with_exif(path: Path) -> None:
    exif = Image.Exif()
    exif[0x010E] = "Автор вопроса u1"
    exif[0x013B] = "u1"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(path, "JPEG", exif=exif.tobytes(), quality=95)


def _animated_gif_with_comment(path: Path) -> None:
    frames = [Image.new("RGB", (32, 32), (i * 60, 0, 0)) for i in range(3)]
    frames[0].save(
        path, save_all=True, append_images=frames[1:], duration=100, loop=0, comment=b"author u2"
    )


def write_event(events: Path) -> None:
    folder = events / "ev"
    (folder / "assets").mkdir(parents=True)
    questions = []
    for a in ("u1", "u2"):
        for i in (1, 2):
            qid = f"{a}-{i}"
            _jpeg_with_exif(folder / "assets" / f"{qid}-q.jpg")
            Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(folder / "assets" / f"{qid}-a.png")
            if (a, i) == ("u2", 1):
                _animated_gif_with_comment(folder / "assets" / f"{qid}-q.gif")
                image = f"assets/{qid}-q.gif"
            else:
                image = f"assets/{qid}-q.jpg"
            questions.append(
                {
                    "id": qid,
                    "author": a,
                    "index": i,
                    "question_html": f'<p>Текст вопроса</p><img src="{image}">',
                    "answer_html": f'<p>Текст ответа</p><img src="assets/{qid}-a.png">',
                    "question_image": image,
                    "answer_image": f"assets/{qid}-a.png",
                    "time_sec": 60,
                }
            )
    (folder / "questions.json").write_text(
        json.dumps({"event": "ev", "authors": ["u1", "u2"], "questions": questions}),
        encoding="utf-8",
    )


@pytest.fixture
def world(tmp_path):
    data_dir, events = tmp_path / "data", tmp_path / "events"
    write_event(events)
    db = Database(data_dir / "game.db")
    db.create_event("ev", "ev", seed=1, min_round_size=2, managed=True, intake_open=False)
    for i in range(1, 5):
        db.upsert_player("ev", f"u{i}", team=1 if i % 2 else 2, is_captain=(i in (1, 2)))
    db.set_team("ev", 1, "Синие")
    db.set_team("ev", 2, "Красные")
    settings = Settings(
        port=8000,
        data_dir=data_dir,
        events_dir=events,
        public_url="http://t",
    )
    return db, events, settings


def test_public_copies_tokens_exif_and_stability(world):
    db, events, settings = world
    g = Game.load(db, events, "ev")
    urls = g.public_images
    assert urls and all(TOKEN_RE.match(u) for u in urls.values()), urls
    expected = {f"assets/u{a}-{i}-a.png" for a in (1, 2) for i in (1, 2)}
    expected |= {f"assets/u{a}-{i}-q.jpg" for a in (1, 2) for i in (1, 2)} - {"assets/u2-1-q.jpg"}
    expected.add("assets/u2-1-q.gif")
    assert set(urls) == expected, urls
    # исходник с EXIF, публичная копия — без него
    with Image.open(events / "ev" / "assets" / "u1-1-q.jpg") as src:
        assert src.getexif()
    public = settings.data_dir / "public" / "ev"
    jpg = public / urls["assets/u1-1-q.jpg"].rsplit("/", 1)[-1]
    with Image.open(jpg) as copy:
        assert not copy.getexif()
        assert copy.size == (64, 48)
    map1 = (public / "map.json").read_text(encoding="utf-8")
    assert json.loads(map1) == urls
    # анимированный GIF перекодирован в статичный GIF
    assert "assets/u2-1-q.gif" in urls
    assert list(public.glob("*.gif"))
    # токены стабильны между загрузками
    g2 = Game.load(db, events, "ev")
    assert g2.public_images == urls
    assert (public / "map.json").read_text(encoding="utf-8") == map1
    assert len(list(public.glob("*.jpg"))) == 3 and len(list(public.glob("*.png"))) == 4


def test_html_uses_public_urls_without_author_names(world):
    db, events, settings = world
    g = Game.load(db, events, "ev")
    g.clock = lambda: T0
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    tv, player = (
        templates.env.get_template("_app_tv.html"),
        templates.env.get_template("player.html"),
    )
    srcs: list[str] = []
    for _ in (1, 2):  # оба вопроса раунда: с картинкой и с отклонённым GIF
        html = tv.render(v=build_view(g, "tv", settings))
        assert not re.search(r"\bu\d-\d\b", html) and "assets/" not in html
        assert 'alt=">' not in html  # sanitize: атрибут alt всегда закрыт
        srcs += re.findall(r'src="(/public/[^"]+)"', html)
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    assert len(srcs) >= 2 and all(TOKEN_RE.match(s) for s in srcs), srcs
    host_command(db, g, "to_review", {}, T0)  # REVIEW: вопрос, эталон и картинки ответа
    html = player.render(v=build_view(g, "player", settings, login="u1"))
    review_srcs = re.findall(r'src="(/public/[^"]+)"', html)
    assert review_srcs and all(TOKEN_RE.match(s) for s in review_srcs), review_srcs
    assert not re.search(r"\bu\d-\d\b", html) and "assets/" not in html


def test_public_route_serves_files_and_old_routes_gone(world, monkeypatch):
    db, events, settings = world
    monkeypatch.setattr(config, "settings", settings)
    g = Game.load(db, events, "ev")
    url = g.public_images["assets/u1-1-q.jpg"]
    with TestClient(app) as client:
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert r.content[:2] == b"\xff\xd8"
        assert client.get("/e/ev/img/1/q").status_code == 404
        assert client.get("/e/ev/assets/u1-1-q.jpg").status_code == 404
        assert client.get("/public/ev/map.json").status_code == 200  # карта адресов публична


def test_svg_is_not_supported(tmp_path):
    clean = tmp_path / "clean.svg"
    clean.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>')
    with pytest.raises(PublishError, match="SVG"):
        _publish_copy(clean, tmp_path / "pub", "a" * 16)


def test_palette_png_transparency_is_preserved(tmp_path):
    import io

    from PIL import Image

    from app.service import clean_image_data

    img = Image.new("P", (4, 4), 0)
    buf = io.BytesIO()
    img.save(buf, "PNG", transparency=0)
    data, ext = clean_image_data(buf.getvalue(), ".png")
    assert ext == ".png"
    with Image.open(io.BytesIO(data)) as copy:
        assert "transparency" in copy.info
        assert not copy.getexif()
