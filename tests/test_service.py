import json
from pathlib import Path

import pytest

from app import mock, service
from app.db import Database
from app.models import RuleError


def make_db(tmp_path):
    return Database(tmp_path / "data" / "chgk.sqlite"), tmp_path / "events"


def write_event(root: Path, authors: dict[str, list[dict]], event: str = "t") -> None:
    (root / "assets").mkdir(parents=True, exist_ok=True)
    questions = [q for qs in authors.values() for q in qs]
    (root / "questions.json").write_text(
        json.dumps({"event": event, "authors": list(authors), "questions": questions}),
        encoding="utf-8",
    )


def q(a, i, **kw):
    d = {
        "id": f"{a}-{i}",
        "author": a,
        "index": i,
        "question_html": f"<p>Q {a}{i}</p>",
        "answer_html": f"<p>A {a}{i}</p>",
    }
    d.update(kw)
    return d


def test_mock_event_shape(tmp_path):
    db, events = make_db(tmp_path)
    report = service.create_mock_event(db, events)
    assert report.ok and report.rounds == 2 and report.questions == 8
    ev = db.get_event("mock")
    assert ev.is_mock and ev.status == "ready"
    assert ev.settings["min_per_author"] == 2 and ev.settings["seed"] == mock.MOCK_SEED
    players = db.list_players("mock")
    assert [p.login for p in players] == ["u1", "u2", "u3", "u4"]
    assert all(p.has_questions and p.status == "active" for p in players)
    teams = db.list_teams("mock")
    assert [t.name for t in teams] == list(mock.MOCK_TEAM_NAMES)
    by_login = {p.login: p for p in players}
    assert {teams[0].captain_id, teams[1].captain_id} == {by_login["u1"].id, by_login["u2"].id}
    team_of = {p.login: p.team_id for p in players}
    assert team_of["u1"] == team_of["u3"] == teams[0].id
    assert team_of["u2"] == team_of["u4"] == teams[1].id
    qs = db.list_questions("mock")
    for rnd in (1, 2):
        authors = {x.author_id for x in qs if x.round == rnd}
        assert len(authors) == 4 and {x.pos for x in qs if x.round == rnd} == {1, 2, 3, 4}
    # по одному k-му вопросу каждого автора в раунде k
    for x in qs:
        assert x.idx == x.round


def test_mock_seed_is_fixed(tmp_path):
    db, events = make_db(tmp_path)
    service.create_mock_event(db, events)
    first = [x.id for x in db.list_questions("mock")]
    service.create_mock_event(db, events)
    assert [x.id for x in db.list_questions("mock")] == first
    assert first != [f"u{a}-{r}" for r in (1, 2) for a in range(1, 5)]


def test_mock_content_requirements(tmp_path):
    db, events = make_db(tmp_path)
    service.create_mock_event(db, events)
    qs = {x.id: x for x in db.list_questions("mock")}
    assert sum(1 for x in qs.values() if x.question_image) >= 2
    assert [x.id for x in qs.values() if x.time_sec == 30] == ["u2-1"]
    assert sum(1 for x in qs.values() if x.time_sec == 60) == 7
    assert all(
        (events / "mock" / x.question_image).is_file() for x in qs.values() if x.question_image
    )
    fmt = qs["u4-1"]
    assert "<b>" in fmt.question_html and "<ul>" in fmt.question_html
    assert "<b>" in fmt.comment_html and "<ul>" in fmt.comment_html
    raw = json.loads((events / "mock" / "questions.json").read_text(encoding="utf-8"))
    assert "time_sec" in raw["questions"][2] and sum("time_sec" in x for x in raw["questions"]) == 1
    assert (events / "mock" / "rules.md").is_file()


def test_regular_event_needs_five_per_author(tmp_path):
    db, events = make_db(tmp_path)
    write_event(events / "ny", {"a": [q("a", i) for i in range(1, 3)]})
    service.create_event(db, events, "ny")
    report = service.import_event(db, events, "ny")
    assert not report.ok and any("need 5" in e["problem"] for e in report.errors)
    assert db.get_event("ny").status == "draft"
    assert "A a1" not in json.dumps(report.errors)


def test_import_rounds_and_unused(tmp_path):
    db, events = make_db(tmp_path)
    write_event(
        events / "ny",
        {
            "alice": [q("alice", i) for i in range(1, 4)],  # лишний третий вопрос
            "bob": [q("bob", 2), q("bob", 1), q("bob", 5)],  # индексы с пропуском
            "carol": [q("carol", i) for i in range(1, 6)],
            "dave": [q("dave", i) for i in range(1, 6)],
            "erin": [q("erin", i) for i in range(1, 6)],
        },
    )
    service.create_event(db, events, "ny", "Новый год")
    db.update_event("ny", settings={"min_per_author": 3})  # порог из настроек мероприятия
    report = service.import_event(db, events, "ny")
    assert report.ok and report.rounds == 3 and report.questions == 15
    assert db.get_event("ny").settings["min_per_author"] == 3
    assert {e["id"] for e in report.warnings} == {
        "carol-4",
        "carol-5",
        "dave-4",
        "dave-5",
        "erin-4",
        "erin-5",
    }
    qs = db.list_questions("ny")
    by_login = {p.login: p.id for p in db.list_players("ny")}
    assert set(by_login) == {"alice", "bob", "carol", "dave", "erin"}
    assert all(p.status == "active" and p.has_questions for p in db.list_players("ny"))
    bob = {x.idx: x.round for x in qs if x.author_id == by_login["bob"]}
    assert bob == {1: 1, 2: 2, 5: 3}  # k-й по порядку, а не по значению индекса
    assert db.get_event("ny").status == "ready" and db.get_event("ny").settings["rounds"] == 3


def test_import_twice_keeps_players_and_rejects_when_live(tmp_path):
    db, events = make_db(tmp_path)
    write_event(events / "ny", {a: [q(a, i) for i in range(1, 6)] for a in ("a", "b")})
    service.create_event(db, events, "ny")
    assert service.import_event(db, events, "ny").ok
    pid = db.list_players("ny")[0].id
    assert service.import_event(db, events, "ny").ok
    assert len(db.list_players("ny")) == 2 and db.list_players("ny")[0].id == pid
    db.update_event("ny", status="live")
    with pytest.raises(RuleError):
        service.import_event(db, events, "ny")


def test_reset_and_delete(tmp_path):
    db, events = make_db(tmp_path)
    service.create_mock_event(db, events)
    db.update_event("mock", status="live")
    db.save_state("mock", phase="Q_DISCUSS", round=1, pos=1, version=3)
    db.upsert_answer("mock", "u1-1", 1, "x", 1.0)
    service.reset_game(db, "mock")
    assert db.get_event("mock").status == "ready"
    assert db.load_state("mock") is None and db.list_answers("mock") == []
    assert len(db.list_questions("mock")) == 8 and len(db.list_players("mock")) == 4
    assert len(db.list_teams("mock")) == 2
    service.delete_event(db, events, "mock")
    assert db.get_event("mock") is None and not (events / "mock").exists()
    with pytest.raises(RuleError):
        service.reset_game(db, "mock")


def test_event_id_validation(tmp_path):
    db, events = make_db(tmp_path)
    for bad in ("", "../x", "A", "a b", "x/y", ".."):
        with pytest.raises(RuleError):
            service.event_dir(events, bad)
    with pytest.raises(RuleError):
        service.create_event(db, events, "nope")  # папки нет
    (events / "ok").mkdir(parents=True)
    service.create_event(db, events, "ok")
    with pytest.raises(RuleError):
        service.create_event(db, events, "ok")
    assert (
        service.asset_path(events, "ok", "assets/a.png")
        == (events / "ok" / "assets" / "a.png").resolve()
    )
    assert service.asset_path(events, "ok", "assets/../questions.json") is None
    assert service.asset_path(events, "ok", "/etc/passwd") is None


def test_rules_text_fallback(tmp_path):
    assert "Правила" in service.rules_text(tmp_path, "x")
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "rules.md").write_text("свои правила", encoding="utf-8")
    assert service.rules_text(tmp_path, "x") == "свои правила"
