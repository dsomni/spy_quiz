"""Резервный комплект (раздел 10): xlsx после пересчёта LibreOffice равен compute_scores; pptx — 36 слайдов."""  # noqa: E501

import random
import shutil
import subprocess
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import scoring
from app.db import Database
from app.fallback_xlsx import build as build_xlsx
from app.service import create_mock_event, event_data, rules_text

pytest.importorskip("openpyxl")

RECALC_PROFILE = """<?xml version='1.0' encoding='UTF-8'?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load">
<prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>"""


def soffice_available() -> bool:
    return shutil.which("soffice") is not None


def docker_available() -> bool:
    try:
        out = subprocess.run(
            ["docker", "image", "ls", "-q", "lo-calc"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(out.stdout.strip())


def _write_profile(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(RECALC_PROFILE, encoding="utf-8")


def _recalc_docker(path: Path, out_dir: Path) -> bool:
    if not docker_available():
        return False
    _write_profile(path.parent / "lo" / "user" / "registrymodifications.xcu")
    cmd = (
        "soffice --headless -env:UserInstallation=file:///w/lo/user --convert-to xlsx"
        " --outdir /w/out /w/in.xlsx"
    )
    res = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{path.parent}:/w", "lo-calc", "sh", "-c", cmd],
        capture_output=True,
        text=True,
        timeout=600,
    )
    return res.returncode == 0 and (out_dir / "in.xlsx").is_file()


def _recalc_local(path: Path, out_dir: Path) -> bool:
    if not soffice_available():
        return False
    profile = path.parent / "lo_local"
    _write_profile(profile / "registrymodifications.xcu")
    res = subprocess.run(
        [
            "soffice",
            "--headless",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to",
            "xlsx",
            "--outdir",
            str(out_dir),
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    return res.returncode == 0 and (out_dir / "in.xlsx").is_file()


def recalc(path: Path) -> Path:
    """Пересчитывает книгу LibreOffice: образ lo-calc (если есть) или локальный soffice."""
    out_dir = path.parent / "out"
    out_dir.mkdir(exist_ok=True)
    if not (_recalc_docker(path, out_dir) or _recalc_local(path, out_dir)):
        pytest.skip("LibreOffice Calc недоступен (soffice или образ lo-calc)")
    return out_dir / "in.xlsx"


@pytest.fixture
def mock(tmp_path):
    db = Database(tmp_path / "g.db")
    ev = create_mock_event(db, tmp_path / "events")
    data = event_data(tmp_path / "events", ev)
    return ev, data, rules_text(tmp_path / "events", "mock"), tmp_path


def fill_workbook(path: Path, ev, data, seed: int = 7):
    """Случайные, но допустимые исходы: команды, капитаны, отметки, обвинения по одному на раунд."""
    rng = random.Random(seed)
    wb = load_workbook(path)
    logins = ["u1", "u2", "u3", "u4"]
    teams = {"u1": "А", "u3": "А", "u2": "Б", "u4": "Б"}
    ws = wb["Команды"]
    for i, login in enumerate(logins, start=3):
        ws[f"B{i}"] = teams[login]
        ws[f"C{i}"] = "да" if login in ("u1", "u2") else "нет"
    marks: dict[tuple[str, int], bool] = {}
    for r, qs in enumerate(data.rounds, start=1):
        ws = wb[f"Р{r}"]
        for i, q in enumerate(qs, start=3):
            a, b = rng.randint(0, 1), rng.randint(0, 1)
            ws[f"C{i}"], ws[f"D{i}"] = a, b
            marks[(q.id, 1)], marks[(q.id, 2)] = bool(a), bool(b)
    accusations = []  # (round, accuser, question, suspect)
    ws = wb["Обвинения"]
    row = 3
    acc_rows = []
    for r, qs in enumerate(data.rounds, start=1):
        for accuser in logins:
            mates = [x for x in logins if teams[x] == teams[accuser] and x != accuser]
            suspect = rng.choice(mates)
            q = rng.choice(qs)
            accusations.append((r, accuser, q.id, suspect))
            acc_rows.append((r, accuser, q.num, suspect))
    bad = 0
    for r, accuser, num, suspect in acc_rows:
        if rng.random() < 0.85:
            ws[f"A{row}"], ws[f"B{row}"], ws[f"C{row}"], ws[f"D{row}"] = r, accuser, num, suspect
        else:
            bad += 1  # недопустимая строка: подозреваемый из чужой команды
            other = rng.choice([x for x in logins if teams[x] != teams[accuser]])
            ws[f"A{row}"], ws[f"B{row}"], ws[f"C{row}"], ws[f"D{row}"] = r, accuser, num, other
        row += 1
    wb["Управление"]["B5"] = 1
    wb["Разбор"]["B2"] = len(data.questions)
    wb.save(path)
    return teams, marks, accusations


def expected_scores(data, teams, marks, accusations):
    idx = {"u1": 1, "u2": 2, "u3": 3, "u4": 4}
    players = [scoring.Player(idx[u], 1 if teams[u] == "А" else 2) for u in idx]
    questions = [scoring.Question(q.id, idx[q.author], q.round) for q in data.questions]
    acc = [scoring.Accusation(r, qid, idx[a], idx[s]) for r, a, qid, s in accusations]
    return scoring.compute_scores(players, questions, marks, acc, [1, 2])


def test_xlsx_structure(mock):
    ev, data, rules, tmp = mock
    logins, names_ = ["u1", "u2", "u3", "u4"], {1: "К1", 2: "К2"}
    path = build_xlsx(tmp / "fb" / "mock_scores.xlsx", ev, data, logins, names_, rules)
    wb = load_workbook(path)
    names = wb.sheetnames
    required = (
        "Управление",
        "Команды",
        "Р1",
        "Р2",
        "Обвинения",
        "Очки команд",
        "Личные",
        "Разбор",
        "Правила",
    )
    for name in required:
        assert name in names, name
    assert wb["_Авторы"].sheet_state == "veryHidden" and wb["_Расчёт"].sheet_state == "hidden"
    assert wb["Управление"].protection.sheet and wb["Команды"].protection.sheet
    assert wb["Команды"]["A3"].protection.locked is False
    assert wb["Р1"]["C3"].protection.locked is False
    assert wb["Управление"]["B8"].value.startswith("=COUNTIF")
    assert wb["Обвинения"]["G3"].value.endswith('IF(F3="верно",3,-1))')


def test_xlsx_recalculated_matches_compute_scores(mock):
    ev, data, rules, tmp = mock
    path = tmp / "in.xlsx"
    build_xlsx(path, ev, data, ["u1", "u2", "u3", "u4"], {1: "К1", 2: "К2"}, rules)
    teams, marks, accusations = fill_workbook(path, ev, data)
    result = recalc(path)
    wb = load_workbook(result, data_only=True)
    s = expected_scores(data, teams, marks, accusations)
    idx = {"u1": 1, "u2": 2, "u3": 3, "u4": 4}
    rows = {wb["Личные"][f"A{i}"].value: i for i in range(3, 7)}
    for login, i in idx.items():
        r = rows[login]
        assert wb["Личные"][f"C{r}"].value == s.team_total[1 if teams[login] == "А" else 2], login
        assert wb["Личные"][f"D{r}"].value == s.personal[i], login
        assert wb["Личные"][f"E{r}"].value == s.accusation[i], login
        assert wb["Личные"][f"F{r}"].value == s.total[i], login
    total_row = 4 + len(data.rounds)
    assert wb["Очки команд"][f"B{total_row}"].value == s.team_total[1]
    assert wb["Очки команд"][f"C{total_row}"].value == s.team_total[2]
    assert wb["Управление"]["B13"].value in ("OK", "ПРОВЕРЬТЕ")
    verdicts = [wb["Обвинения"][f"E{i}"].value for i in range(3, 3 + 8)]
    assert set(verdicts) <= {"OK", "ОШИБКА"} and wb["Управление"]["B12"].value == verdicts.count(
        "ОШИБКА"
    )
    # разбор показывает автора только при включённом переключателе
    assert wb["Разбор"]["B5"].value in ("u1", "u2", "u3", "u4")


def test_pptx_mock_slides_and_no_authors(mock):
    from pptx import Presentation

    from app.fallback_pptx import build as build_pptx
    from app.fallback_pptx import slide_texts

    ev, data, rules, tmp = mock
    gif_dir = tmp / "timer_gifs"
    path = build_pptx(tmp / "fb" / "mock_game.pptx", ev, data, rules, tmp / "events", gif_dir)
    prs = Presentation(str(path))
    assert len(prs.slides) == 36  # 3 вводных + 2 раунда по 15 + 3 финальных
    titles = [
        s.shapes[0].text_frame.text for s in prs.slides if s.shapes and s.shapes[0].has_text_frame
    ]
    assert titles[:3] == [ev["name"], "Правила", "Команды"]
    assert "Раунд 1" in titles and "Выбор крота" in titles and "Победитель" in titles
    texts = slide_texts(path)
    joined = "\n".join(texts)
    for login in ("u1", "u2", "u3", "u4"):
        assert login not in joined, f"автор {login} найден в презентации"
        assert login not in (prs.core_properties.author or "")
    assert prs.core_properties.last_modified_by in (None, "")
    for q in data.questions:
        assert f"Вопрос №{q.num}" in joined and f"Ответ на №{q.num}" in joined
    # автопереходы: у слайда вопроса time_sec, у записи ответов — 10 с
    ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
    adv = []
    for slide in prs.slides:
        tr = slide._element.find("p:transition", ns)  # noqa: SLF001
        adv.append(int(tr.get("advTm")) / 1000 if tr is not None else None)
    question_slides = [a for a in adv if a is not None]
    assert len(question_slides) == 16  # 8 вопросов × 2 слайда
    assert adv.count(10.0) == 8
    assert sorted(set(a for a in question_slides if a != 10.0)) == sorted(
        {q.time_sec for q in data.questions}
    )
    # GIF-таймеры кэшируются по длительности (timer2_ — крупный шрифт, Pillow >= 10.1)
    gifs = sorted(p.name for p in gif_dir.glob("timer*.gif"))
    assert "timer2_10.gif" in gifs and "timer2_30.gif" in gifs and "timer2_60.gif" in gifs
    from PIL import Image

    with Image.open(gif_dir / "timer2_10.gif") as im:
        assert im.n_frames == 11  # 10, 9, …, 0 — один кадр в секунду


def test_kit_via_app_and_downloads(mock, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import config
    from app.config import Settings
    from app.main import app

    ev, data, rules, tmp = mock
    settings = Settings(
        port=8000,
        host_key="K",
        data_dir=tmp / "data2",
        events_dir=tmp / "events",
        public_url="http://t",
    )
    monkeypatch.setattr(config, "settings", settings)
    # копируем мероприятие в новую базу (у TestClient своя data_dir)
    from app.db import Database as Db
    from app.service import create_mock_event

    db = Db(settings.data_dir / "game.db")
    create_mock_event(db, settings.events_dir, "mock2")
    with TestClient(app) as client:
        assert client.get("/admin/K").status_code == 200
        page = client.get("/admin/K").text
        assert "mock2" in page
        r = client.get("/admin/K/mock2/fallback/game.pptx")
        assert r.status_code == 200 and r.content[:2] == b"PK"
        r = client.get("/admin/K/mock2/fallback/scores.xlsx")
        assert r.status_code == 200 and r.content[:2] == b"PK"
        slug = db.get_event("mock2")["host_slug"]
        assert client.get(f"/e/mock2/h/{slug}/fallback/game.pptx").status_code == 200
        assert client.get("/e/mock2/h/wrong/fallback/game.pptx").status_code == 403
        assert client.post(f"/e/mock2/h/{slug}/fallback", follow_redirects=False).status_code == 303
        assert client.post("/admin/K/mock2/fallback", follow_redirects=False).status_code == 303
        host = client.get(f"/e/mock2/h/{slug}").text
        assert "Резервный комплект" in host
