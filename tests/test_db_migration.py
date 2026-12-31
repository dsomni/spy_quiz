"""Миграция существующей базы: round_mode добавляется, данные и раунды не меняются."""

import sqlite3

from app.db import SCHEMA, Database


def test_old_database_gets_round_mode_without_losing_data(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    # SCHEMA без round_mode — так выглядит база до обновления (колонку добавит миграция)
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    assert "round_mode" not in cols
    conn.execute(
        "INSERT INTO events(id, name, seed, min_round_size, is_mock, managed)"
        " VALUES('ev','Старое',5,2,0,1)"
    )
    conn.execute("INSERT INTO players(event_id, login, team, is_captain) VALUES('ev','u1',1,1)")
    conn.execute("INSERT INTO teams VALUES('ev',1,'Старые')")
    conn.execute(
        "INSERT INTO questions(event_id,author,idx,question_md,answer_md,accepted_md,"
        " comment_md,updated_at) VALUES('ev','u1',1,'В','О','','',0)"
    )
    conn.execute("INSERT INTO answers VALUES('ev','u1-1',1,'ответ')")
    conn.commit()
    conn.close()
    db = Database(path)
    ev = db.get_event("ev")
    assert ev is not None
    assert ev["round_mode"] == "by_order"
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(events)")}
    assert "round_mode" in cols
    assert db.list_players("ev")[0]["login"] == "u1"
    assert db.list_teams("ev") == {1: "Старые"}
    assert db.list_answers("ev") == {("u1-1", 1): "ответ"}
    assert db.count_questions("ev") == 1
    # повторное открытие идемпотентно
    db.close()
    db2 = Database(path)
    ev2 = db2.get_event("ev")
    assert ev2 is not None and ev2["round_mode"] == "by_order"
    db2.close()
