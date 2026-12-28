"""Автомат игры: переходы, tick с подменой времени, пауза и ±30 с, жетон, пропуск, капитан."""

import pytest

from app.db import Database
from app.game import Game, Player, accuse, host_command, skip, submit_answer
from app.service import RuleError, create_mock_event, delete_event, event_dir, rules_text

T0 = 1_000_000.0


class Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def world(tmp_path):
    db = Database(tmp_path / "data" / "game.db")
    events = tmp_path / "events"
    ev = create_mock_event(db, events)
    return db, events, ev


def load(world) -> Game:
    g = Game.load(world[0], world[1], world[2]["id"])
    g.clock = Clock()
    return g


def started(world) -> Game:
    g = load(world)
    host_command(world[0], g, "start_game", {}, T0)
    host_command(world[0], g, "start_round", {}, T0)
    return g


def to_mole(db, g, skip_first: bool = False) -> None:
    """Быстро доходит до MOLE текущего раунда, пропуская вопросы."""
    for _ in g.round_questions()[(g.pos or 1) - 1 :]:
        g.tick(T0 + 10_000)  # дедлайн обсуждения и окна ответа давно прошёл -> Q_WAIT
        host_command(db, g, "next", {}, T0)


def test_mock_fixture_and_load(world):
    db, events, ev = world
    g = load(world)
    assert g.phase == "SETUP" and g.version == 0 and g.host_qr_visible
    assert g.teams == {1: "Команда 1", 2: "Команда 2"} and g.rounds_total() == 2
    assert {p.login: p.team for p in g.players} == {"u1": 1, "u3": 1, "u2": 2, "u4": 2}
    cap1, cap2 = g.captain_of(1), g.captain_of(2)
    assert cap1 is not None and cap2 is not None
    assert cap1.login == "u1" and cap2.login == "u2"
    assert [q.num for q in g.data.questions] == list(range(1, 9))
    assert all(q.index == q.round for q in g.data.questions)  # k-й вопрос автора в раунде k
    assert all(g.has_questions(p.login) for p in g.players)
    assert ev["min_round_size"] == 4 and len(ev["host_slug"]) >= 24


def test_start_game_validation(world):
    db, events, ev = world
    g = load(world)
    g.teams = {}
    with pytest.raises(RuleError, match="две команды"):
        host_command(db, g, "start_game", {}, T0)
    g = load(world)
    g.players[1].is_captain = False  # у команды 2 нет капитана
    with pytest.raises(RuleError, match="капитан"):
        host_command(db, g, "start_game", {}, T0)
    g = load(world)
    g.players.append(Player("u9", status="pending"))
    with pytest.raises(RuleError, match="неподтвержд"):
        host_command(db, g, "start_game", {}, T0)
    g = load(world)
    with pytest.raises(RuleError, match="недопустимо"):
        host_command(db, g, "start_round", {}, T0)
    with pytest.raises(RuleError, match="неизвестная"):
        host_command(db, g, "blow_up", {}, T0)
    host_command(db, g, "start_game", {}, T0)
    assert g.phase == "READY" and g.round == 1 and g.version == 1 and g.host_qr_visible


def test_round_flow_tick_pause_adjust(world):
    db, events, ev = world
    g = started(world)
    q = g.current_question()
    assert q is not None
    assert g.phase == "Q_DISCUSS" and g.pos == 1 and g.deadline_ts == T0 + q.time_sec
    assert g.version == 2 and not g.host_qr_visible  # QR ведущего скрыт при старте раунда
    host_command(db, g, "pause", {}, T0 + 20)
    assert g.paused_left == q.time_sec - 20 and g.deadline_ts is None and g.version == 3
    assert not g.tick(T0 + 500)  # на паузе фаза не меняется
    host_command(db, g, "adjust", {"delta": 30}, T0 + 500)
    assert g.paused_left == q.time_sec + 10
    host_command(db, g, "resume", {}, T0 + 500)
    assert g.deadline_ts == T0 + 500 + q.time_sec - 20 + 30 and g.paused_left is None
    host_command(db, g, "adjust", {"delta": -30}, T0 + 500)
    assert g.deadline_ts == T0 + 500 + q.time_sec - 20
    with pytest.raises(RuleError, match="±300"):
        host_command(db, g, "adjust", {"delta": 1000}, T0 + 500)
    assert not g.tick(T0 + 500 + q.time_sec - 20 - 1)
    assert g.tick(T0 + 500 + q.time_sec - 20) and g.phase == "Q_ANSWER"
    assert g.deadline_ts == T0 + 500 + q.time_sec - 20 + 10
    assert not g.tick(T0 + 500 + q.time_sec - 10 + 1.9)  # запас 2 с для автоотправки
    assert g.tick(T0 + 500 + q.time_sec - 10 + 2) and g.phase == "Q_WAIT"
    assert g.deadline_ts is None
    with pytest.raises(RuleError, match="недопустимо"):
        host_command(db, g, "pause", {}, T0)  # окно ответа закрывается только таймером
    host_command(db, g, "next", {}, T0)
    assert g.phase == "Q_DISCUSS" and g.pos == 2
    host_command(db, g, "skip_question", {}, T0)  # пропуск вопроса -> Q_WAIT без ответов
    assert g.phase == "Q_WAIT"
    host_command(db, g, "next", {}, T0)
    assert g.pos == 3
    g.tick(T0 + 5000)
    host_command(db, g, "next", {}, T0)
    assert g.pos == 4
    g.tick(T0 + 5000)
    host_command(db, g, "next", {}, T0)
    assert g.phase == "MOLE" and g.pos == 4
    g2 = Game.load(db, events, ev["id"])  # состояние восстановлено из SQLite
    assert (g2.phase, g2.round, g2.pos, g2.version, g2.host_qr_visible) == (
        "MOLE",
        1,
        4,
        g.version,
        False,
    )


def test_captain_answer_rules(world):
    db, events, ev = world
    g = started(world)
    with pytest.raises(RuleError, match="капитан"):
        submit_answer(db, g, "u3", "ответ", T0)
    with pytest.raises(RuleError, match="пустой"):
        submit_answer(db, g, "u1", "  ", T0)
    v = g.version
    submit_answer(db, g, "u1", "черновик", T0 + 5)
    assert g.version == v  # ответ не меняет версию — поле ввода не перерисовывается
    submit_answer(db, g, "u1", "ответ-1", T0 + 6)  # считается последний вариант
    current = g.current_question()
    assert current is not None
    assert g.answers[(current.id, 1)] == "ответ-1"
    g.tick(T0 + 60)
    with pytest.raises(RuleError, match="истекло"):
        submit_answer(db, g, "u2", "поздно", T0 + 60 + 10 + 3)
    submit_answer(db, g, "u2", "вовремя", T0 + 60 + 10 + 1)  # не позже deadline + 2 с
    assert not g.tick(T0 + 70) and g.phase == "Q_ANSWER"  # фаза держится ещё запас
    g.tick(T0 + 72)
    assert g.phase == "Q_WAIT"
    with pytest.raises(RuleError, match="нельзя"):
        submit_answer(db, g, "u2", "x", T0 + 73)


def test_mole_token_per_round_and_skip(world):
    db, events, ev = world
    g = started(world)
    with pytest.raises(RuleError, match="закрыт"):
        accuse(db, g, "u1", 1, "u3")
    to_mole(db, g)
    assert g.phase == "MOLE" and g.mole_counts() == (0, 4)
    q_num = g.round_questions()[1].num
    with pytest.raises(RuleError, match="себя"):
        accuse(db, g, "u1", q_num, "u1")
    with pytest.raises(RuleError, match="вашей команды"):
        accuse(db, g, "u1", q_num, "u2")
    with pytest.raises(RuleError, match="не из этого раунда"):
        accuse(db, g, "u1", 5, "u3")  # №5 — второй раунд
    g.join(db, "u9")  # поздний игрок без вопросов
    g.players[-1].team, g.players[-1].status = 1, "active"
    with pytest.raises(RuleError, match="не писал вопросы"):
        accuse(db, g, "u1", q_num, "u9")
    accuse(db, g, "u1", q_num, "u3")
    assert g.token_left("u1") == 0 and g.mole_counts() == (1, 5)
    with pytest.raises(RuleError, match="уже использован"):
        accuse(db, g, "u1", q_num, "u3")
    with pytest.raises(RuleError, match="уже обвинили"):
        skip(db, g, "u1")  # обвинение и пропуск взаимоисключающие
    skip(db, g, "u2")
    with pytest.raises(RuleError, match="уже пропустили"):
        skip(db, g, "u2")
    with pytest.raises(RuleError, match="уже пропустили"):
        accuse(db, g, "u2", q_num, "u4")
    skip(db, g, "u3")
    assert g.mole_counts() == (3, 5) and g.token_left("u3") == 1  # пропуск не тратит жетон
    host_command(db, g, "to_review", {}, T0)
    assert g.phase == "REVIEW" and g.step == 0  # u4 не нажал — считается пропустившим
    for _ in range(4):
        host_command(db, g, "review_next", {}, T0)
    host_command(db, g, "next_round", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    to_mole(db, g)
    assert g.phase == "MOLE" and g.round == 2
    assert g.token_left("u1") == 1 and g.mole_counts() == (0, 5)  # в новом раунде жетон снова есть
    accuse(db, g, "u1", 5, "u3")
    assert g.token_left("u1") == 0


def test_review_scores_and_recap(world):
    db, events, ev = world
    g = started(world)
    to_mole(db, g)
    host_command(db, g, "to_review", {}, T0)
    host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
    host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
    with pytest.raises(RuleError, match="первый"):
        host_command(db, g, "review_prev", {}, T0)
    for _ in range(4):
        host_command(db, g, "review_next", {}, T0)
    assert g.phase == "SCORES" and g.scores().team_total == {1: 1, 2: 0}
    with pytest.raises(RuleError, match="недопустимо"):
        host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)
    host_command(db, g, "reopen_round", {}, T0)  # открыть раунд заново
    assert g.phase == "REVIEW" and g.step == 0
    host_command(db, g, "mark", {"team": 1, "correct": "0"}, T0)
    for _ in range(4):
        host_command(db, g, "review_next", {}, T0)
    assert g.scores().team_total == {1: 0, 2: 0}
    host_command(db, g, "next_round", {}, T0)
    assert g.phase == "READY" and g.round == 2
    host_command(db, g, "start_round", {}, T0)
    to_mole(db, g)
    host_command(db, g, "to_review", {}, T0)
    for _ in range(4):
        host_command(db, g, "mark", {"team": 1, "correct": "0"}, T0)
        host_command(db, g, "mark", {"team": 2, "correct": "1"}, T0)
        host_command(db, g, "review_next", {}, T0)
    assert g.phase == "SCORES" and g.scores().team_total == {1: 0, 2: 4}
    host_command(db, g, "next_round", {}, T0)
    assert g.phase == "RECAP" and g.step == 0 and g.recap_steps_total() == 17  # + сводка
    host_command(db, g, "recap_auto", {"on": "1"}, T0)
    assert g.auto_step_ts == T0 + 5
    assert g.tick(T0 + 4) is False and g.tick(T0 + 5) and g.step == 1
    assert g.auto_step_ts == T0 + 10
    host_command(db, g, "recap_auto", {"on": "0"}, T0 + 6)
    assert g.auto_step_ts is None and not g.tick(T0 + 100)
    for _ in range(16):
        host_command(db, g, "recap_next", {}, T0)
    assert g.step == 17
    with pytest.raises(RuleError, match="завершён"):
        host_command(db, g, "recap_auto", {"on": "1"}, T0)
    host_command(db, g, "recap_next", {}, T0)
    assert g.phase == "TOTALS"
    with pytest.raises(RuleError, match="недопустимо"):
        host_command(db, g, "recap_next", {}, T0)
    # автопрокрутка до конца останавливается на сводке
    host_command(db, g, "reset", {}, T0)
    g = started(world)
    for _ in range(2):  # два раунда без отметок
        to_mole(db, g)
        host_command(db, g, "to_review", {}, T0)
        for _ in range(4):
            host_command(db, g, "review_next", {}, T0)
        host_command(db, g, "next_round", {}, T0)
        host_command(db, g, "start_round", {}, T0) if g.phase == "READY" else None
    assert g.phase == "RECAP"
    host_command(db, g, "recap_auto", {"on": "1"}, T0)
    for i in range(1, 40):
        g.tick(T0 + 5 * i)
    assert g.step == 17 and g.auto_step_ts is None and g.phase == "RECAP"  # остановился на сводке


def test_pending_player_join_and_setup_commands(world):
    db, events, ev = world
    g = load(world)
    assert g.join(db, "U1").status == "active"  # известный автор
    v = g.version
    p = g.join(db, " Newbie ")
    assert p.login == "newbie" and p.status == "pending" and not g.has_questions("newbie")
    assert g.version == v + 1 and g.pending_players()[0].login == "newbie"
    with pytest.raises(RuleError, match="логин"):
        g.join(db, "bad login!")
    with pytest.raises(RuleError, match="не подтверждён"):
        host_command(db, g, "assign_team", {"login": "newbie", "team": 1}, T0)
    host_command(db, g, "approve_player", {"login": "newbie"}, T0)
    host_command(db, g, "assign_team", {"login": "newbie", "team": 1}, T0)
    newbie = g.player("newbie")
    assert newbie is not None and newbie.team == 1 and newbie.status == "active"
    host_command(db, g, "add_player", {"login": "guest"}, T0)
    guest = g.player("guest")
    assert guest is not None and guest.status == "pending"
    host_command(db, g, "reject_player", {"login": "guest"}, T0)
    assert g.player("guest") is None
    host_command(db, g, "set_captain", {"login": "u3", "captain": "1"}, T0)
    cap, u1 = g.captain_of(1), g.player("u1")
    assert cap is not None and u1 is not None
    assert cap.login == "u3" and not u1.is_captain
    host_command(db, g, "draw_teams", {}, T0)
    assert len(g.team_players(1)) == 3 and len(g.team_players(2)) == 2
    assert not any(p.is_captain for p in g.players)
    host_command(db, g, "set_team_name", {"team": 1, "name": "Синие"}, T0)
    assert g.teams[1] == "Синие" and db.list_teams("mock")[1] == "Синие"
    host_command(db, g, "hide_qr", {}, T0)
    assert not g.host_qr_visible and not Game.load(db, events, "mock").host_qr_visible
    old = g.event["host_slug"]
    host_command(db, g, "regen_slug", {}, T0)
    assert g.event["host_slug"] != old and db.get_event("mock")["host_slug"] == g.event["host_slug"]
    before = g.version
    host_command(db, g, "reset", {}, T0)
    assert g.phase == "SETUP" and g.version == before + 1 and g.host_qr_visible  # версия монотонна
    assert Game.load(db, events, "mock").phase == "SETUP"


def test_rules_and_delete(world):
    db, events, ev = world
    assert "жетон на раунд" in rules_text(events, "mock")
    delete_event(db, events, "mock")
    assert db.get_event("mock") is None and not (events / "mock").exists()
    with pytest.raises(RuleError):
        delete_event(db, events, "mock")
    with pytest.raises(RuleError):
        event_dir(events, "../x")


def test_delete_event_cleans_public_copies(world):
    """Публичные копии картинок удаляются вместе с мероприятием."""
    db, events, ev = world
    load(world)  # публикует картинки в data/public/mock
    data_dir = db.path.parent
    assert (data_dir / "public" / "mock").is_dir()
    delete_event(db, events, "mock", data_dir)
    assert not (data_dir / "public" / "mock").exists()
    assert db.get_event("mock") is None


def test_delete_managed_event_removes_whole_folder(world):
    db, events, ev = world
    db.conn.execute("UPDATE events SET is_mock=0, managed=1 WHERE id='mock'")
    db.conn.commit()
    delete_event(db, events, "mock")
    assert not (events / "mock").exists()
    assert db.get_event("mock") is None


def test_delete_non_mock_event_keeps_manual_files(world):
    """У вручную созданной папки удаляется только fallback; исходники остаются."""
    db, events, ev = world
    db.conn.execute("UPDATE events SET is_mock=0, managed=0 WHERE id='mock'")
    db.conn.commit()
    fallback = events / "mock" / "fallback"
    fallback.mkdir(parents=True)
    (fallback / "mock_game.html").write_text("generated", encoding="utf-8")
    (fallback / "mock_state.json").write_text("{}", encoding="utf-8")
    questions, rules, assets = (
        events / "mock" / "questions.json",
        events / "mock" / "rules.md",
        events / "mock" / "assets",
    )
    source = events / "mock" / "source"
    source.mkdir()
    (source / "u1.pptx").write_bytes(b"pptx")
    assert questions.is_file() and rules.is_file() and assets.is_dir()
    delete_event(db, events, "mock")
    assert rules.is_file() and (events / "mock").is_dir()  # папка и правила остаются
    assert questions.is_file() and assets.is_dir() and source.is_dir()
    assert not fallback.exists()
    assert db.get_event("mock") is None
    with pytest.raises(RuleError):
        delete_event(db, events, "../x")


def test_answer_window_has_grace_after_deadline(world):
    """Автоотправка приходит после дедлайна: запас 2 с, в течение которых фаза ещё Q_ANSWER."""
    db, events, ev = world
    g = started(world)
    g.tick(T0 + 60)
    deadline = g.deadline_ts
    assert deadline is not None
    assert g.phase == "Q_ANSWER" and deadline == T0 + 70
    assert not g.tick(deadline + 1.5) and g.phase == "Q_ANSWER"
    submit_answer(db, g, "u2", "за полторы секунды после дедлайна", deadline + 1.5)
    current = g.current_question()
    assert current is not None
    assert g.answers[(current.id, 2)] == "за полторы секунды после дедлайна"
    assert g.tick(deadline + 2) and g.phase == "Q_WAIT"
    with pytest.raises(RuleError, match="нельзя"):
        submit_answer(db, g, "u2", "поздно", deadline + 2.5)


def test_reset_keeps_version_monotonic(world):
    """После сброса версия растёт: клиент со старым v не получит 304 на неактуальное состояние."""
    db, events, ev = world
    g = started(world)
    first_game = {g.version}
    for _ in range(3):
        g.tick(T0 + 10_000)
        host_command(db, g, "next", {}, T0)
        first_game.add(g.version)
    before = g.version
    host_command(db, g, "reset", {}, T0)
    assert g.phase == "SETUP" and g.version == before + 1 and g.host_qr_visible
    assert Game.load(db, events, "mock").version == before + 1
    second_game = {g.version}
    host_command(db, g, "start_game", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    second_game |= {g.version}
    assert second_game.isdisjoint(first_game) and min(second_game) > max(first_game)
    # сброс из админки (Game.reset + save): строка игры сохраняется с version + 1
    v = Game.load(db, events, "mock").version
    admin_game = Game.load(db, events, "mock")
    admin_game.reset(db)
    admin_game.save(db)
    row = db.load_game("mock")
    assert row["phase"] == "SETUP" and row["version"] == v + 1 and row["host_qr_visible"] == 1
    assert Game.load(db, events, "mock").host_qr_visible


def test_write_snapshot_matches_kit_keys_and_is_atomic(world):
    """Снимок: ключи «q<num>|<team>» как в #pub kit, активные игроки, атомарная запись без .tmp."""
    import json
    import os

    from app.snapshot import snapshot_data, write_snapshot

    db, events, ev = world
    from app.config import Settings

    settings = Settings(
        port=8000,
        data_dir=events.parent / "data",
        events_dir=events,
        public_url="http://t",
    )
    g = started(world)
    q = g.current_question()
    assert q is not None
    submit_answer(db, g, "u1", "ответ", T0 + 1)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    host_command(db, g, "to_review", {}, T0)
    host_command(db, g, "mark", {"team": 1, "correct": "1"}, T0)  # вопрос q, team 1
    host_command(db, g, "mark", {"team": 2, "correct": "0"}, T0)
    for _ in g.round_questions():
        host_command(db, g, "review_next", {}, T0)
    host_command(db, g, "next_round", {}, T0)
    host_command(db, g, "start_round", {}, T0)
    for _ in g.round_questions():
        host_command(db, g, "skip_question", {}, T0)
        host_command(db, g, "next", {}, T0)
    accuse(db, g, "u1", g.round_questions()[0].num, "u3")
    skip(db, g, "u2")
    g.join(db, "newbie")  # pending — не в снимке
    data = snapshot_data(g)
    assert data["event_id"] == "mock" and data["phase"] == "MOLE" and data["round"] == 2
    assert data["marks"] == {f"q{q.num}|1": True, f"q{q.num}|2": False}
    first_num = g.round_questions()[0].num
    assert data["slips"] == {"2|u1": {"q": first_num, "suspect": "u3"}, "2|u2": {"skip": True}}
    assert [p["login"] for p in data["players"]] == ["u1", "u2", "u3", "u4"]
    assert {p["login"]: p["captain"] for p in data["players"]} == {
        "u1": True,
        "u2": True,
        "u3": False,
        "u4": False,
    }
    path = write_snapshot(settings, g)
    assert path and json.loads(path.read_text(encoding="utf-8")) == data
    assert [p.name for p in path.parent.iterdir() if p.suffix == ".tmp"] == []
    assert os.access(path, os.R_OK)


def test_managed_migration_from_old_db(tmp_path):
    """Старая БД без managed и с файлом .managed мигрирует в managed=1; файл удаляется."""
    import sqlite3
    from types import SimpleNamespace

    from app.service import migrate_managed

    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE events(id TEXT PRIMARY KEY, name TEXT NOT NULL, host_slug TEXT NOT NULL,
          seed INTEGER NOT NULL, min_per_author INTEGER NOT NULL DEFAULT 5,
          is_mock INTEGER NOT NULL DEFAULT 0);
        INSERT INTO events(id,name,host_slug,seed,min_per_author,is_mock)
          VALUES('old','Old','slug',1,5,0);
        INSERT INTO events(id,name,host_slug,seed,min_per_author,is_mock)
          VALUES('demo','Demo','slug2',1,5,1);
        """
    )
    conn.commit()
    conn.close()
    db = Database(db_path)
    events = tmp_path / "events"
    (events / "old").mkdir(parents=True)
    (events / "old" / ".managed").write_text("x", encoding="utf-8")
    migrate_managed(SimpleNamespace(events_dir=events, data_dir=tmp_path), db)
    old = db.get_event("old")
    demo = db.get_event("demo")
    assert old is not None and old["managed"] == 1
    assert demo is not None and demo["managed"] == 1
    assert not (events / "old" / ".managed").exists()
