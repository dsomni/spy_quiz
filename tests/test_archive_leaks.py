"""Авторы вопросов не попадают ни в один публичный артефакт.

Распаковываем pptx и xlsx и ищем логины авторов и шаблон `u\\d+-\\d+` (id вопроса)
во всех XML-частях (слайды, заметки, alt-текст, docProps, связи) и в именах частей архива.
Ростер берём с другими логинами (p1…p4), чтобы любое появление u1…u4 было именно
утечкой авторства, а не списком игроков. Единственное исключение — very hidden лист
`_Авторы` в xlsx: там данные авторов и должны жить.
"""

import html
import re
import zipfile
from pathlib import Path

import pytest

from app.db import Database
from app.fallback_pptx import build as build_pptx
from app.fallback_xlsx import build as build_xlsx
from app.service import create_mock_event, event_data, rules_text

AUTHORS = ("u1", "u2", "u3", "u4")
ROSTER = ["p1", "p2", "p3", "p4"]  # игроки, не совпадающие с авторами
ID_RE = re.compile(r"(?<![A-Za-z0-9_])u\d+-\d+(?![A-Za-z0-9_])")
LOGIN_RE = {u: re.compile(rf"(?<![A-Za-z0-9_]){u}(?![A-Za-z0-9_])") for u in AUTHORS}


@pytest.fixture
def mock(tmp_path):
    db = Database(tmp_path / "g.db")
    ev = create_mock_event(db, tmp_path / "events")
    data = event_data(tmp_path / "events", ev)
    return ev, data, rules_text(tmp_path / "events", "mock"), tmp_path


def leaks(text: str) -> list[str]:
    found = [f"id {m.group(0)}" for m in ID_RE.finditer(text)]
    for login, rx in LOGIN_RE.items():
        if rx.search(text):
            found.append(f"login {login}")
    return found


def parts(path: Path) -> tuple[list[str], dict[str, str]]:
    """Имена всех частей архива и текст XML-частей (бинарные картинки не читаем)."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        texts = {
            name: html.unescape(z.read(name).decode("utf-8", errors="replace"))
            for name in names
            if name.endswith((".xml", ".rels"))
        }
    return names, texts


def scan(names: list[str], texts: dict[str, str], skip: str | None = None) -> int:
    """Проверяет все части; skip — единственная часть, где данные авторов разрешены."""
    checked = 0
    for name in names:
        hits = leaks(name)
        if name in texts and name != skip:
            hits += leaks(texts[name])
        assert not hits, f"{name}: {hits}"
        checked += 1
    return checked


def xlsx_sheet_parts(texts: dict[str, str]) -> dict[str, str]:
    """Имя листа -> часть архива (лист «_Авторы» — единственное разрешённое место)."""
    wb = texts["xl/workbook.xml"]
    rels = texts["xl/_rels/workbook.xml.rels"]
    rid_to_target = {}
    for m in re.finditer(r"<Relationship\b([^>]*)/?>", rels):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        if "Id" in attrs and "Target" in attrs:
            rid_to_target[attrs["Id"]] = attrs["Target"]
    out = {}
    for m in re.finditer(r"<sheet\b([^>]*)/?>", wb):
        attrs = dict(re.findall(r'([\w:]+)="([^"]*)"', m.group(1)))
        target = rid_to_target[attrs["r:id"]]
        out[attrs["name"]] = target.lstrip("/") if target.startswith("/xl/") else f"xl/{target}"
    return out


def test_pptx_archive_has_no_authors(mock):
    ev, data, rules, tmp = mock
    path = build_pptx(
        tmp / "fb" / "mock_game.pptx", ev, data, rules, tmp / "events", tmp / "timer_gifs"
    )
    names, texts = parts(path)
    assert scan(names, texts) > 20  # действительно смотрели все части, а не одну


def test_xlsx_archive_has_no_authors_outside_hidden_sheet(mock):
    ev, data, rules, tmp = mock
    path = build_xlsx(tmp / "fb" / "mock_scores.xlsx", ev, data, ROSTER, {1: "К1", 2: "К2"}, rules)
    names, texts = parts(path)
    sheets = xlsx_sheet_parts(texts)
    assert "_Авторы" in sheets
    scan(names, texts, skip=sheets["_Авторы"])  # данные авторов живут только на very hidden листе


def test_xlsx_validations_use_comma_separator(mock):
    ev, data, rules, tmp = mock
    path = build_xlsx(tmp / "fb" / "mock_scores.xlsx", ev, data, ROSTER, {1: "К1", 2: "К2"}, rules)
    _, texts = parts(path)
    sheets_xml = [t for n, t in texts.items() if n.startswith("xl/worksheets/sheet")]
    assert sheets_xml
    joined = "\n".join(sheets_xml)
    assert '"0,1"' in joined and '"А,Б"' in joined and '"да,нет"' in joined
    assert '"0;1"' not in joined and '"А;Б"' not in joined and '"да;нет"' not in joined
