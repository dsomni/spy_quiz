"""Доступ к SQLite (стандартный sqlite3). Одна запись = одно изменение состояния."""

import secrets
import sqlite3
from pathlib import Path

from .models import Accusation, Answer, Claim, Event, Player, Question, Team

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',          -- draft | ready | live | finished
    is_mock INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
    settings TEXT NOT NULL DEFAULT '{}',           -- seed, rounds, warnings (JSON)
    host_token TEXT, host_qr_hidden INTEGER NOT NULL DEFAULT 0);  -- QR ведущего
CREATE TABLE IF NOT EXISTS teams(
    id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, name TEXT NOT NULL, captain_id INTEGER);
CREATE TABLE IF NOT EXISTS players(
    id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, login TEXT NOT NULL,
    team_id INTEGER, has_questions INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',        -- pending | active
    session_token TEXT, UNIQUE(event_id, login));
CREATE TABLE IF NOT EXISTS questions(
    id TEXT NOT NULL, event_id TEXT NOT NULL, author_id INTEGER NOT NULL,
    round INTEGER NOT NULL, pos INTEGER NOT NULL, idx INTEGER NOT NULL,
    question_html TEXT, question_image TEXT, answer_html TEXT, accepted_html TEXT,
    comment_html TEXT, answer_image TEXT, time_sec INTEGER NOT NULL DEFAULT 60,
    PRIMARY KEY(event_id, id));
CREATE TABLE IF NOT EXISTS game_state(
    event_id TEXT PRIMARY KEY, phase TEXT NOT NULL, round INTEGER, pos INTEGER,
    review_pos INTEGER, final_step INTEGER, final_auto INTEGER NOT NULL DEFAULT 0,
    deadline_ts REAL, version INTEGER NOT NULL DEFAULT 0,
    paused_left REAL, scores_locked_upto INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS answers(
    event_id TEXT, question_id TEXT, team_id INTEGER, text TEXT, submitted_at REAL,
    PRIMARY KEY(event_id, question_id, team_id));   -- submitted_at NULL = черновик
CREATE TABLE IF NOT EXISTS marks(
    event_id TEXT, question_id TEXT, team_id INTEGER, correct INTEGER NOT NULL,
    PRIMARY KEY(event_id, question_id, team_id));
CREATE TABLE IF NOT EXISTS accusations(
    id INTEGER PRIMARY KEY, event_id TEXT, round INTEGER, question_id TEXT,
    accuser_id INTEGER, suspect_id INTEGER,
    UNIQUE(event_id, accuser_id, round));              -- один жетон на раунд
CREATE TABLE IF NOT EXISTS mole_done(event_id TEXT, round INTEGER, player_id INTEGER,
    PRIMARY KEY(event_id, round, player_id));
CREATE TABLE IF NOT EXISTS claims(                  -- вход со второго устройства
    id INTEGER PRIMARY KEY, event_id TEXT, player_id INTEGER, token TEXT,
    status TEXT NOT NULL DEFAULT 'pending', created_at REAL);
"""

STATE_FIELDS = (
    "phase",
    "round",
    "pos",
    "review_pos",
    "final_step",
    "final_auto",
    "deadline_ts",
    "version",
    "paused_left",
    "scores_locked_upto",
)


class Database:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def _rows(self, sql: str, params=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params)]

    def _one(self, sql: str, params=()) -> dict | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    # ---- events ----
    def list_events(self) -> list[Event]:
        return [_event(r) for r in self._rows("SELECT * FROM events ORDER BY created_at, id")]

    def get_event(self, event_id: str) -> Event | None:
        row = self._one("SELECT * FROM events WHERE id=?", (event_id,))
        return _event(row) if row else None

    def create_event(
        self, event_id: str, name: str, is_mock: bool = False, host_token: str | None = None
    ) -> Event:
        if host_token is None:
            host_token = secrets.token_urlsafe(32)
        self.conn.execute(
            "INSERT INTO events(id, name, status, is_mock, created_at, host_token)"
            " VALUES(?,?, 'draft', ?, ?, ?)",
            (event_id, name, int(is_mock), _now(), host_token),
        )
        self.conn.commit()
        return self.get_event(event_id)

    def update_event(self, event_id: str, **fields) -> None:
        allowed = {"name", "status", "is_mock", "settings", "host_token", "host_qr_hidden"}
        if not fields or set(fields) - allowed:
            raise ValueError("bad event fields")
        if "settings" in fields:
            fields["settings"] = _json(fields["settings"])
        if "host_qr_hidden" in fields:
            fields["host_qr_hidden"] = int(bool(fields["host_qr_hidden"]))
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE events SET {sets} WHERE id=?", (*fields.values(), event_id))
        self.conn.commit()

    def delete_event(self, event_id: str) -> None:
        for table in (
            "claims",
            "mole_done",
            "accusations",
            "marks",
            "answers",
            "game_state",
            "questions",
            "players",
            "teams",
        ):
            self.conn.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
        self.conn.execute("DELETE FROM events WHERE id=?", (event_id,))
        self.conn.commit()

    # ---- teams ----
    def list_teams(self, event_id: str) -> list[Team]:
        rows = self._rows("SELECT * FROM teams WHERE event_id=? ORDER BY id", (event_id,))
        return [
            Team(id=r["id"], event_id=r["event_id"], name=r["name"], captain_id=r["captain_id"])
            for r in rows
        ]

    def add_team(self, event_id: str, name: str = "", captain_id: int | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO teams(event_id, name, captain_id) VALUES(?,?,?)",
            (event_id, name, captain_id),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_team(
        self, team_id: int, name: str | None = None, captain_id: int | None = None
    ) -> None:
        if name is not None:
            self.conn.execute("UPDATE teams SET name=? WHERE id=?", (name, team_id))
        if captain_id is not None:
            self.conn.execute("UPDATE teams SET captain_id=? WHERE id=?", (captain_id, team_id))
        self.conn.commit()

    # ---- players ----
    def list_players(self, event_id: str) -> list[Player]:
        rows = self._rows("SELECT * FROM players WHERE event_id=? ORDER BY id", (event_id,))
        return [
            Player(
                id=r["id"],
                event_id=r["event_id"],
                login=r["login"],
                team_id=r["team_id"],
                has_questions=bool(r["has_questions"]),
                status=r["status"],
                session_token=r["session_token"],
            )
            for r in rows
        ]

    def add_player(
        self, event_id: str, login: str, has_questions: bool = True, status: str = "active"
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO players(event_id, login, has_questions, status) VALUES(?,?,?,?)",
            (event_id, login, int(has_questions), status),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_player(self, player_id: int, **fields) -> None:
        allowed = {"team_id", "status", "session_token", "has_questions"}
        if not fields or set(fields) - allowed:
            raise ValueError("bad player fields")
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE players SET {sets} WHERE id=?", (*fields.values(), player_id))
        self.conn.commit()

    def player_by_token(self, event_id: str, token: str) -> Player | None:
        row = self._one(
            "SELECT * FROM players WHERE event_id=? AND session_token=?", (event_id, token)
        )
        if not row:
            return None
        return Player(
            id=row["id"],
            event_id=row["event_id"],
            login=row["login"],
            team_id=row["team_id"],
            has_questions=bool(row["has_questions"]),
            status=row["status"],
            session_token=row["session_token"],
        )

    def delete_player(self, player_id: int) -> None:
        self.conn.execute("DELETE FROM players WHERE id=?", (player_id,))
        self.conn.commit()

    def clear_teams(self, event_id: str) -> None:
        """Удаляет команды мероприятия и отвязывает от них игроков."""
        self.conn.execute("UPDATE players SET team_id=NULL WHERE event_id=?", (event_id,))
        self.conn.execute("DELETE FROM teams WHERE event_id=?", (event_id,))
        self.conn.commit()

    # ---- questions ----
    def replace_questions(self, event_id: str, questions: list[Question]) -> None:
        self.conn.execute("DELETE FROM questions WHERE event_id=?", (event_id,))
        self.conn.executemany(
            "INSERT INTO questions(id, event_id, author_id, round, pos, idx, question_html,"
            " question_image, answer_html, accepted_html, comment_html, answer_image, time_sec)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    q.id,
                    event_id,
                    q.author_id,
                    q.round,
                    q.pos,
                    q.idx,
                    q.question_html,
                    q.question_image,
                    q.answer_html,
                    q.accepted_html,
                    q.comment_html,
                    q.answer_image,
                    q.time_sec,
                )
                for q in questions
            ],
        )
        self.conn.commit()

    def list_questions(self, event_id: str) -> list[Question]:
        rows = self._rows(
            "SELECT * FROM questions WHERE event_id=? ORDER BY round, pos", (event_id,)
        )
        return [
            Question(
                id=r["id"],
                author_id=r["author_id"],
                round=r["round"],
                pos=r["pos"],
                idx=r["idx"],
                question_html=r["question_html"] or "",
                answer_html=r["answer_html"] or "",
                accepted_html=r["accepted_html"] or "",
                comment_html=r["comment_html"] or "",
                question_image=r["question_image"],
                answer_image=r["answer_image"],
                time_sec=r["time_sec"],
            )
            for r in rows
        ]

    # ---- game_state ----
    def load_state(self, event_id: str) -> dict | None:
        return self._one("SELECT * FROM game_state WHERE event_id=?", (event_id,))

    def save_state(self, event_id: str, **state) -> None:
        cols = ["event_id", *STATE_FIELDS]
        vals = [state.get(f) for f in STATE_FIELDS]
        marks = ",".join("?" * len(cols))
        self.conn.execute(
            f"INSERT OR REPLACE INTO game_state({','.join(cols)}) VALUES({marks})",
            (event_id, *vals),
        )
        self.conn.commit()

    def delete_state(self, event_id: str) -> None:
        self.conn.execute("DELETE FROM game_state WHERE event_id=?", (event_id,))
        self.conn.commit()

    # ---- answers / marks ----
    def list_answers(self, event_id: str) -> list[Answer]:
        rows = self._rows("SELECT * FROM answers WHERE event_id=?", (event_id,))
        return [
            Answer(r["question_id"], r["team_id"], r["text"] or "", r["submitted_at"]) for r in rows
        ]

    def upsert_answer(
        self, event_id: str, question_id: str, team_id: int, text: str, submitted_at: float | None
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO answers(event_id, question_id, team_id, text, submitted_at)"
            " VALUES(?,?,?,?,?)",
            (event_id, question_id, team_id, text, submitted_at),
        )
        self.conn.commit()

    def list_marks(self, event_id: str) -> dict[tuple[str, int], bool]:
        return {
            (r["question_id"], r["team_id"]): bool(r["correct"])
            for r in self._rows("SELECT * FROM marks WHERE event_id=?", (event_id,))
        }

    def set_mark(self, event_id: str, question_id: str, team_id: int, correct: bool) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO marks(event_id, question_id, team_id, correct) VALUES(?,?,?,?)",
            (event_id, question_id, team_id, int(correct)),
        )
        self.conn.commit()

    # ---- accusations / mole_done ----
    def list_accusations(self, event_id: str) -> list[Accusation]:
        rows = self._rows("SELECT * FROM accusations WHERE event_id=? ORDER BY id", (event_id,))
        return [
            Accusation(r["round"], r["question_id"], r["accuser_id"], r["suspect_id"]) for r in rows
        ]

    def add_accusation(self, event_id: str, a: Accusation) -> None:
        self.conn.execute(
            "INSERT INTO accusations(event_id, round, question_id, accuser_id, suspect_id)"
            " VALUES(?,?,?,?,?)",
            (event_id, a.round, a.question_id, a.accuser_id, a.suspect_id),
        )
        self.conn.commit()

    def mole_done(self, event_id: str) -> dict[int, set[int]]:
        out: dict[int, set[int]] = {}
        for r in self._rows("SELECT * FROM mole_done WHERE event_id=?", (event_id,)):
            out.setdefault(r["round"], set()).add(r["player_id"])
        return out

    def add_mole_done(self, event_id: str, round_no: int, player_id: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO mole_done(event_id, round, player_id) VALUES(?,?,?)",
            (event_id, round_no, player_id),
        )
        self.conn.commit()

    # ---- claims ----
    def list_claims(self, event_id: str, statuses: tuple[str, ...] = ("pending",)) -> list[Claim]:
        marks = ",".join("?" * len(statuses))
        rows = self._rows(
            f"SELECT * FROM claims WHERE event_id=? AND status IN ({marks}) ORDER BY id",
            (event_id, *statuses),
        )
        return [
            Claim(r["id"], r["player_id"], r["token"], r["status"], r["created_at"] or 0.0)
            for r in rows
        ]

    def get_claim(self, claim_id: int) -> Claim | None:
        r = self._one("SELECT * FROM claims WHERE id=?", (claim_id,))
        return (
            Claim(r["id"], r["player_id"], r["token"], r["status"], r["created_at"] or 0.0)
            if r
            else None
        )

    def add_claim(self, event_id: str, player_id: int, token: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO claims(event_id, player_id, token, created_at) VALUES(?,?,?,?)",
            (event_id, player_id, token, _now()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def set_claim_status(self, claim_id: int, status: str) -> None:
        self.conn.execute("UPDATE claims SET status=? WHERE id=?", (status, claim_id))
        self.conn.commit()

    # ---- сброс игры ----
    def clear_game(self, event_id: str) -> None:
        """Удаляет ответы, отметки, обвинения, готовность, запросы входа и состояние автомата."""
        for table in ("answers", "marks", "accusations", "mole_done", "claims", "game_state"):
            self.conn.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
        self.conn.commit()


def _event(row: dict) -> Event:
    return Event(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        is_mock=bool(row["is_mock"]),
        created_at=row["created_at"],
        settings=_unjson(row["settings"]),
        host_token=row["host_token"] or "",
        host_qr_hidden=bool(row["host_qr_hidden"]),
    )


def _json(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def _unjson(value: str | None) -> dict:
    import json

    try:
        data = json.loads(value or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds")
