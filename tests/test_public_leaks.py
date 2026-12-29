"""Авторы вопросов не попадают ни в один публичный артефакт.

Резервный HTML: логины авторов и шаблон `u\\d+-\\d+` (id вопроса) встречаются только в ростере
(там это игроки) и в закодированном блоке #sec. Ростер берём с другими логинами (p1…p4), чтобы любое
появление u1…u4 вне #sec было именно утечкой авторства.
"""

import base64
import json
import re
from types import SimpleNamespace

import pytest

from app.db import Database
from app.fallback_html import Roster, build
from app.service import create_mock_event, event_data, rules_text

AUTHORS = ("u1", "u2", "u3", "u4")
ROSTER = [
    {"login": f"p{i}", "team": 1 if i % 2 else 2, "is_captain": i in (1, 2)} for i in range(1, 5)
]
ID_RE = re.compile(r"(?<![A-Za-z0-9_])u\d+-\d+(?![A-Za-z0-9_])")
LOGIN_RE = {u: re.compile(rf"(?<![A-Za-z0-9_]){u}(?![A-Za-z0-9_])") for u in AUTHORS}


@pytest.fixture
def mock(tmp_path):
    db = Database(tmp_path / "g.db")
    events = tmp_path / "events"
    settings = SimpleNamespace(events_dir=events, data_dir=tmp_path / "data")
    ev = create_mock_event(settings, db)
    data = event_data(tmp_path / "events", ev)
    return ev, data, rules_text(tmp_path / "events", "mock"), tmp_path


def leaks(text: str) -> list[str]:
    found = [f"id {m.group(0)}" for m in ID_RE.finditer(text)]
    for login, rx in LOGIN_RE.items():
        if rx.search(text):
            found.append(f"login {login}")
    return found


def test_html_kit_has_no_authors_outside_secret_block(mock):
    ev, data, rules, tmp = mock
    path = build(
        tmp / "fb" / "mock_game.html",
        ev,
        data,
        rules,
        tmp / "events",
        Roster(ROSTER, {1: "К", 2: "Б"}, []),
    )
    text = path.read_text(encoding="utf-8")
    m = re.search(r'<script id="sec" type="application/json">(.*?)</script>', text, re.S)
    assert m is not None
    sec = json.loads(base64.b64decode(m.group(1).strip()).decode("utf-8"))
    assert sorted(set(sec["authors"].values())) == sorted(AUTHORS)
    rest = text.replace(m.group(0), "")
    assert not leaks(rest), leaks(rest)  # всё вне #sec — без логинов авторов и id вопросов
    # сами данные #pub тоже чистые
    pub_m = re.search(r'<script id="pub" type="application/json">(.*?)</script>', text, re.S)
    assert pub_m is not None
    pub = json.loads(pub_m.group(1))
    assert not ID_RE.search(json.dumps(pub, ensure_ascii=False))
    for key in pub:
        if key != "roster":
            assert not any(
                rx.search(json.dumps(pub[key], ensure_ascii=False)) for rx in LOGIN_RE.values()
            ), key
