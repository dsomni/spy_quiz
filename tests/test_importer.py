"""Импорт <login>.pptx → questions.json (замена агента-конвертера, docs/TEMPLATE.md).

Колоды для тестов собираются из настоящего template.pptx: слайд-образец копируется и заполняется
как это сделал бы автор (текст с форматированием, списки, картинки).
"""

import copy
import json
import os
import re
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn
from pptx.util import Inches

from app import importer, service
from app.loader import load_event
from app.sanitize import sanitize_html
from scripts.make_template import build as build_template

pptx = pytest.importorskip("pptx")


@pytest.fixture
def template(tmp_path):
    return build_template(tmp_path / "template.pptx")


def _set(tf, parts, bullet=False):
    """Заполняет text_frame: parts — runs одного абзаца; вложенный список — новый абзац.

    Элемент: строка или (текст, {bold, italic, underline, color, sup, sub}).
    """
    tf.clear()
    # список runs = один абзац; список списков = несколько абзацев
    paragraphs = parts if parts and isinstance(parts[0], list) else [parts]
    for i, runs in enumerate(paragraphs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        if bullet:
            p._p.get_or_add_pPr().append(
                p._p.get_or_add_pPr().makeelement(qn("a:buChar"), {"char": "•"})
            )
        for part in runs:
            text, fmt = (part, {}) if isinstance(part, str) else part
            run = p.add_run()
            run.text = text
            if fmt.get("bold"):
                run.font.bold = True
            if fmt.get("italic"):
                run.font.italic = True
            if fmt.get("underline"):
                run.font.underline = True
            if fmt.get("color"):
                run.font.color.rgb = RGBColor.from_string(fmt["color"])
            if fmt.get("sup"):
                run._r.get_or_add_rPr().set("baseline", "30000")
            if fmt.get("sub"):
                run._r.get_or_add_rPr().set("baseline", "-25000")


def make_deck(path: Path, slides: list[dict], template: Path) -> Path:
    """slides: список слайдов; поле — parts | ("bullets", parts) | ("picture", file) | "delete"."""
    prs = Presentation(str(template))
    sample = prs.slides[1]
    for spec in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for shape in sample.shapes:
            slide.shapes._spTree.insert_element_before(copy.deepcopy(shape._element), "p:extLst")
        by_name = {s.name: s for s in slide.shapes}
        for field, value in spec.items():
            shape = by_name[field]
            if value == "delete":
                shape._element.getparent().remove(shape._element)
            elif isinstance(value, tuple) and value[0] == "picture":
                pic = slide.shapes.add_picture(
                    str(value[1]), Inches(8.2), Inches(1.0), Inches(3), Inches(2)
                )
                pic.name = field
            elif isinstance(value, tuple) and value[0] == "bullets":
                _set(shape.text_frame, value[1], bullet=True)
            else:
                _set(shape.text_frame, value if isinstance(value, list) else [value])
    # слайд-образец автор удаляет (или правит): остаётся титульный и слайды вопросов
    sample_id = list(prs.slides._sldIdLst)[1]  # noqa: SLF001
    prs.part.drop_rel(sample_id.rId)
    prs.slides._sldIdLst.remove(sample_id)  # noqa: SLF001
    prs.save(str(path))
    return path


def png(path: Path, color=(200, 30, 30)) -> Path:
    from PIL import Image

    Image.new("RGB", (32, 24), color).save(path)
    return path


@pytest.fixture
def decks(tmp_path, template):
    folder = tmp_path / "decks"
    folder.mkdir()
    img = png(tmp_path / "q.png", (10, 10, 200))
    img2 = png(tmp_path / "a.png", (10, 200, 10))
    make_deck(
        folder / "alice.pptx",
        [
            {
                "question": [
                    "Сколько ",
                    ("секунд", {"bold": True}),
                    ("2", {"sup": True}),
                    " в часе?",
                ],
                "answer": [("3600", {"bold": True})],
                "accepted": [["3600 секунд"], ["три тысячи шестьсот"]],  # по строке на вариант
                "comment": (
                    "bullets",
                    [["минута — 60 секунд"], [("час — 60 минут", {"italic": True})]],
                ),
                "time": "45",
            },
            {
                "question": [("Что", {"color": "C93B3B", "underline": True}), " изображено?"],
                "question_image": ("picture", img),
                "answer": "Лист",
                "answer_image": ("picture", img2),
                "time": "",
            },
            {"question": "Третий вопрос без времени", "answer": "H₂O"},
        ],
        template,
    )
    make_deck(
        folder / "bob.pptx",
        [{"question": "Вопрос Боба", "answer": "Ответ", "comment": "Заметка", "time": "90"}],
        template,
    )
    return folder


def test_import_two_authors_formatting_lists_and_images(tmp_path, decks):
    res = importer.import_folder(decks)
    assert res.errors == [], res.errors
    assert res.authors == ["alice", "bob"] and [q["id"] for q in res.questions] == [
        "alice-1",
        "alice-2",
        "alice-3",
        "bob-1",
    ]
    q1, q2, q3, qb = res.questions
    assert q1["question_html"] == "<p>Сколько <b>секунд</b><sup>2</sup> в часе?</p>"
    assert q1["answer_html"] == "<p><b>3600</b></p>"
    assert q1["accepted_html"] == "<ul><li>3600 секунд</li><li>три тысячи шестьсот</li></ul>"
    assert (
        q1["comment_html"] == "<ul><li>минута — 60 секунд</li><li><i>час — 60 минут</i></li></ul>"
    )
    assert q1["time_sec"] == 45 and q1["question_image"] is None and q1["answer_image"] is None
    assert q2["question_html"] == '<p><u><span style="color:#C93B3B">Что</span></u> изображено?</p>'
    assert (
        q2["question_image"] == "assets/alice-2-q.png"
        and q2["answer_image"] == "assets/alice-2-a.png"
    )
    assert q2["time_sec"] == 60 and q3["time_sec"] == 60 and qb["time_sec"] == 90
    assert set(res.assets) == {"assets/alice-2-q.png", "assets/alice-2-a.png"}
    assert res.warnings == [], res.warnings
    # все HTML-поля проходят через санитайзер повторно без изменений
    for q in res.questions:
        for f in ("question_html", "answer_html", "accepted_html", "comment_html"):
            assert sanitize_html(q[f]) == q[f], (q["id"], f)


def test_write_event_matches_loader_and_has_no_pptx_metadata(tmp_path, decks):
    res = importer.import_folder(decks)
    path = importer.write_event(tmp_path / "events", "party", res, name="Вечеринка")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"event", "authors", "questions", "warnings"}
    assert data["event"] == "Вечеринка" and data["warnings"] == []
    text = path.read_text(encoding="utf-8")
    assert "python-pptx" not in text and "lastModifiedBy" not in text and "notes" not in text
    assert sorted(p.name for p in (tmp_path / "events" / "party" / "assets").iterdir()) == [
        "alice-2-a.png",
        "alice-2-q.png",
    ]
    assert importer.validate(tmp_path / "events", "party") == []
    loaded = load_event(tmp_path / "events" / "party")
    assert loaded.ok and len(loaded.questions) == 4 and loaded.authors == ["alice", "bob"]
    assert [q.id for q in loaded.questions][:1] == ["alice-1"]  # до build_rounds num = 0
    # картинки перекодированы без метаданных и отличаются от исходных байтов (перекодировка Pillow)
    from PIL import Image

    with Image.open(tmp_path / "events" / "party" / "assets" / "alice-2-q.png") as im:
        assert im.size == (32, 24) and not im.getexif()
    assert importer.validate(tmp_path / "events", "party") == []


def test_missing_required_shape_is_error_per_slide(tmp_path, template):
    folder = tmp_path / "d"
    folder.mkdir()
    make_deck(folder / "carol.pptx", [{"question": "Вопрос", "answer": "delete"}], template)
    res = importer.import_presentation(folder / "carol.pptx")
    assert res.errors == [{"id": "carol-1", "problem": "нет фигуры answer"}]
    assert res.questions == [] and "Вопрос" not in json.dumps(res.errors, ensure_ascii=False)


def test_empty_required_field_is_error(tmp_path, template):
    folder = tmp_path / "d"
    folder.mkdir()
    make_deck(folder / "carol.pptx", [{"question": "   ", "answer": "да"}], template)
    res = importer.import_presentation(folder / "carol.pptx")
    assert res.errors == [{"id": "carol-1", "problem": "пустое поле question"}]


def test_bad_time_gives_60_and_warning(tmp_path, template):
    folder = tmp_path / "d"
    folder.mkdir()
    make_deck(
        folder / "dan.pptx",
        [
            {"question": "1", "answer": "1", "time": "abc"},
            {"question": "2", "answer": "2", "time": "500"},
            {"question": "3", "answer": "3", "time": ""},
        ],
        template,
    )
    res = importer.import_presentation(folder / "dan.pptx")
    assert [q["time_sec"] for q in res.questions] == [60, 60, 60]
    assert [w["id"] for w in res.warnings] == ["dan-1", "dan-2"]


def test_bad_login_filename_is_error_without_questions(tmp_path, template):
    folder = tmp_path / "d"
    folder.mkdir()
    make_deck(folder / "Bad Name.pptx", [{"question": "q", "answer": "a"}], template)
    res = importer.import_folder(folder)
    assert res.errors == [
        {"id": "Bad Name", "problem": "имя файла не является логином (латиница, цифры, . _ -)"}
    ]
    assert res.questions == [] and res.authors == []
    (folder / "~$tmp.pptx").write_bytes(b"x")  # временный файл PowerPoint игнорируется
    assert importer.import_folder(folder).errors[0]["id"] == "Bad Name"


def test_untouched_placeholder_means_no_image(tmp_path, template):
    folder = tmp_path / "d"
    folder.mkdir()
    make_deck(folder / "eve.pptx", [{"question": "q", "answer": "a"}], template)
    res = importer.import_presentation(folder / "eve.pptx")
    assert res.questions[0]["question_image"] is None and res.assets == {}
    assert res.warnings == []


def test_empty_folder_is_error(tmp_path):
    (tmp_path / "empty").mkdir()
    res = importer.import_folder(tmp_path / "empty")
    assert res.errors == [{"id": "empty", "problem": "в папке нет файлов <login>.pptx"}]


def test_service_clean_image_data_matches_file_version(tmp_path):
    src = png(tmp_path / "x.png")
    assert service.clean_image_bytes(src) == service.clean_image_data(src.read_bytes(), ".png")


def test_import_script_writes_validates_and_creates(tmp_path, decks, monkeypatch):
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    events, data = tmp_path / "events", tmp_path / "data"
    env = {
        **os.environ,
        "EVENTS_DIR": str(events),
        "DATA_DIR": str(data),
        "PUBLIC_URL": "http://q:8000",
    }

    def run(*extra):
        return subprocess.run(
            [sys.executable, str(root / "scripts" / "import_pptx.py"), str(decks), "party", *extra],
            capture_output=True,
            text=True,
            env=env,
            cwd=root,
            timeout=120,
        )

    r = run("--name", "Вечеринка", "--min-round-size", "1", "--create")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Записано:" in r.stdout and "авторы: alice, bob" in r.stdout
    assert "Вход ведущего" in r.stdout and "http://q:8000/e/party/h/" in r.stdout
    assert (events / "party" / "questions.json").is_file()
    assert (events / "party" / "fallback" / "party_game.html").is_file()
    from app.db import Database

    created = Database(data / "game.db").get_event("party")
    assert created is not None and created["name"] == "Вечеринка"
    r = run("--min-round-size", "5")  # минимум ограничен числом авторов, вопросы валидны
    assert r.returncode == 0 and "Записано:" in r.stdout
    assert "3600" not in r.stdout  # тексты вопросов в вывод не попадают
    r = subprocess.run(
        [sys.executable, str(root / "scripts" / "import_pptx.py"), str(tmp_path / "nope"), "x"],
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=120,
    )
    assert r.returncode == 1 and "нет файлов" in r.stdout


def test_rebuild_event_from_sources_is_atomic_and_clears_assets(tmp_path, decks):
    """Пересборка из source/<login>.pptx пишет questions.json и чистит старые assets."""
    import shutil
    from types import SimpleNamespace

    events = tmp_path / "events"
    root = events / "ev"
    (root / "source").mkdir(parents=True)
    for path in decks.glob("*.pptx"):
        shutil.copy2(path, root / "source" / path.name)
    (root / "assets").mkdir()
    (root / "assets" / "old.png").write_bytes(b"old")
    settings = SimpleNamespace(events_dir=events, data_dir=tmp_path / "data")
    report = service.rebuild_event_from_sources(settings, "ev", name="Тест")
    assert report["ok"], report
    assert report["questions"] == 4 and set(report["authors"]) == {"alice", "bob"}
    assert (root / "questions.json").is_file()
    assert (root / "assets").is_dir() and not (root / "assets" / "old.png").exists()
    assert not list((root / "assets").glob("old*"))


def test_admin_creates_event_from_uploaded_pptx(tmp_path, template, monkeypatch):
    """Мастер: загрузка pptx, пересборка, создание мероприятия с managed=1."""
    from fastapi.testclient import TestClient

    from app import config
    from app.config import Settings
    from app.main import app

    settings = Settings(
        port=8000,
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://t",
        admin_username="admin",
        admin_password="secret",
    )
    monkeypatch.setattr(config, "settings", settings)
    deck = make_deck(
        tmp_path / "alice.pptx",
        [{"question": "Вопрос", "answer": "Ответ"}],
        template,
    )
    with TestClient(app) as client:
        page = client.get("/admin/login")
        token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
        assert (
            client.post(
                "/admin/login",
                data={
                    "username": "admin",
                    "password": "secret",
                    "_csrf": token,
                    "next": "/admin",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        page = client.get("/admin/new")
        token = re.findall(r'name="_csrf" value="([^"]+)"', page.text)[0]
        r = client.post(
            "/admin/new",
            data={
                "name": "Тест",
                "id": "new",
                "min_round_size": "1",
                "access_mode": "open",
                "_csrf": token,
            },
            files=[
                (
                    "files",
                    (
                        "alice.pptx",
                        deck.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    ),
                )
            ],
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        assert client.get("/admin/new", follow_redirects=False).status_code == 200
        db = app.state.db
        assert db.get_event("new") is not None
        assert db.get_event("new")["managed"] == 1
        assert (settings.events_dir / "new" / "questions.json").is_file()
        assert (settings.events_dir / "new" / "source" / "alice.pptx").is_file()


def test_apply_source_change_replace_delete_and_last_author(tmp_path, decks, template):
    """Замена/удаление транзакционны; удаление последнего автора отклоняется."""
    import shutil
    from types import SimpleNamespace

    events = tmp_path / "events"
    source = events / "ev" / "source"
    source.mkdir(parents=True)
    for path in decks.glob("*.pptx"):
        shutil.copy2(path, source / path.name)
    settings = SimpleNamespace(events_dir=events, data_dir=tmp_path / "data")
    ev = {"id": "ev", "name": "Тест"}
    report = service.rebuild_event_from_sources(settings, "ev", name="Тест")
    assert report["ok"], report
    data = json.loads((events / "ev" / "questions.json").read_text(encoding="utf-8"))
    assert data["event"] == "Тест" and set(data["authors"]) == {"alice", "bob"}

    new_alice = make_deck(
        tmp_path / "alice2.pptx",
        [{"question": "Новый вопрос Алисы", "answer": "Новый ответ"}],
        template,
    ).read_bytes()
    report = service.apply_source_change(settings, "ev", ev, upload={"alice": new_alice})
    assert report["ok"], report
    data = json.loads((events / "ev" / "questions.json").read_text(encoding="utf-8"))
    assert "Новый вопрос Алисы" in json.dumps(data, ensure_ascii=False)
    assert not (settings.data_dir / "public" / "ev").exists()

    report = service.apply_source_change(settings, "ev", ev, remove={"bob"})
    assert report["ok"], report
    assert not (source / "bob.pptx").exists()
    data = json.loads((events / "ev" / "questions.json").read_text(encoding="utf-8"))
    assert data["authors"] == ["alice"]

    before = (events / "ev" / "questions.json").read_bytes()
    report = service.apply_source_change(settings, "ev", ev, remove={"alice"})
    assert not report["ok"]
    assert (source / "alice.pptx").exists()
    assert (events / "ev" / "questions.json").read_bytes() == before


def test_apply_source_change_invalid_upload_changes_nothing(tmp_path, decks, template):
    import shutil
    from types import SimpleNamespace

    events = tmp_path / "events"
    source = events / "ev" / "source"
    source.mkdir(parents=True)
    for path in decks.glob("*.pptx"):
        shutil.copy2(path, source / path.name)
    settings = SimpleNamespace(events_dir=events, data_dir=tmp_path / "data")
    ev = {"id": "ev", "name": "Тест"}
    assert service.rebuild_event_from_sources(settings, "ev", name="Тест")["ok"]
    before_q = (events / "ev" / "questions.json").read_bytes()
    before_src = {p.name: p.read_bytes() for p in source.glob("*.pptx")}
    report = service.apply_source_change(settings, "ev", ev, upload={"alice": b"not a pptx"})
    assert not report["ok"]
    assert (events / "ev" / "questions.json").read_bytes() == before_q
    assert {p.name: p.read_bytes() for p in source.glob("*.pptx")} == before_src
