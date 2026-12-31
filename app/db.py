"""SQLite (стандартный sqlite3): только изменяемые данные игры — схема раздела 4.2 дизайна v2.1."""

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, name TEXT NOT NULL,
  seed INTEGER NOT NULL, min_round_size INTEGER NOT NULL DEFAULT 4,
  is_mock INTEGER NOT NULL DEFAULT 0, managed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS players(event_id TEXT, login TEXT, team INTEGER,
  is_captain INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
  PRIMARY KEY(event_id, login));
CREATE TABLE IF NOT EXISTS teams(event_id TEXT, idx INTEGER, name TEXT, PRIMARY KEY(event_id, idx));
CREATE TABLE IF NOT EXISTS game(event_id TEXT PRIMARY KEY, phase TEXT NOT NULL, round INTEGER,
  pos INTEGER, step INTEGER, deadline_ts REAL, paused_left REAL, auto_step_ts REAL,
  version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS answers(event_id TEXT, question_id TEXT, team INTEGER, text TEXT,
  PRIMARY KEY(event_id, question_id, team));
CREATE TABLE IF NOT EXISTS marks(event_id TEXT, question_id TEXT, team INTEGER,
  correct INTEGER NOT NULL, PRIMARY KEY(event_id, question_id, team));
CREATE TABLE IF NOT EXISTS accusations(event_id TEXT, round INTEGER, accuser TEXT, question_id TEXT,
  suspect TEXT, PRIMARY KEY(event_id, round, accuser));   -- один жетон на раунд
CREATE TABLE IF NOT EXISTS skips(event_id TEXT, round INTEGER, player TEXT,
  PRIMARY KEY(event_id, round, player));
CREATE TABLE IF NOT EXISTS users(
  login TEXT PRIMARY KEY,
  password_hash TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memberships(
  event_id TEXT NOT NULL,
  login TEXT NOT NULL,
  min_questions INTEGER NOT NULL DEFAULT 0,
  max_questions INTEGER NOT NULL DEFAULT 10,
  PRIMARY KEY(event_id, login)
);
CREATE TABLE IF NOT EXISTS questions(
  event_id TEXT NOT NULL,
  author TEXT NOT NULL,
  idx INTEGER NOT NULL,
  question_md TEXT NOT NULL,
  answer_md TEXT NOT NULL,
  accepted_md TEXT NOT NULL DEFAULT '',
  comment_md TEXT NOT NULL DEFAULT '',
  question_image TEXT,
  answer_image TEXT,
  time_sec INTEGER,
  updated_at REAL NOT NULL,
  PRIMARY KEY(event_id, author, idx)
);
"""

GAME_FIELDS = (
    "phase",
    "round",
    "pos",
    "step",
    "deadline_ts",
    "paused_left",
    "auto_step_ts",
    "version",
)


class Database:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path  # data_dir/game.db: рядом лежат public/<event>/ с публичными картинками
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        # миграция существующих баз: раньше поле min_round_size отсутствовало
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(events)")}
        if "min_round_size" not in cols:
            self.conn.execute(
                "ALTER TABLE events ADD COLUMN min_round_size INTEGER NOT NULL DEFAULT 4"
            )
        if "managed" not in cols:
            self.conn.execute("ALTER TABLE events ADD COLUMN managed INTEGER NOT NULL DEFAULT 0")
        # миграция старых баз: добавляем недостающие колонки
        for name, ddl in (
            ("host_login", "ALTER TABLE events ADD COLUMN host_login TEXT"),
            ("intake_open", "ALTER TABLE events ADD COLUMN intake_open INTEGER NOT NULL DEFAULT 0"),
            (
                "round_mode",
                "ALTER TABLE events ADD COLUMN round_mode TEXT NOT NULL DEFAULT 'by_order'",
            ),
        ):
            if name not in cols:
                self.conn.execute(ddl)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def _rows(self, sql: str, params=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params)]

    def _one(self, sql: str, params=()) -> dict | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    # ---- events ----
    def list_events(self) -> list[dict]:
        return self._rows("SELECT * FROM events ORDER BY rowid")

    def get_event(self, event_id: str) -> dict | None:
        return self._one("SELECT * FROM events WHERE id=?", (event_id,))

    def create_event(
        self,
        event_id: str,
        name: str,
        seed: int,
        min_round_size: int = 4,
        is_mock: bool = False,
        managed: bool = False,
        host_login: str | None = None,
        intake_open: bool = False,
        round_mode: str = "by_order",
        commit: bool = True,
    ) -> dict:
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(events)")}
        if {"host_slug", "access_mode", "min_per_author"} <= cols:
            # старые базы: колонки NOT NULL, пишем значения по умолчанию
            self.conn.execute(
                "INSERT INTO events(id, name, host_slug, seed, min_per_author, min_round_size,"
                " is_mock, managed, access_mode, host_login, intake_open)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    name,
                    "",
                    int(seed),
                    5,
                    int(min_round_size),
                    int(is_mock),
                    int(managed),
                    "accounts",
                    host_login,
                    int(bool(intake_open)),
                ),
            )
        else:
            self.conn.execute(
                "INSERT INTO events(id, name, seed, min_round_size, is_mock, managed,"
                " host_login, intake_open, round_mode)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    name,
                    int(seed),
                    int(min_round_size),
                    int(is_mock),
                    int(managed),
                    host_login,
                    int(bool(intake_open)),
                    round_mode,
                ),
            )
        if commit:
            self.conn.commit()
        ev = self.get_event(event_id)
        assert ev is not None  # строка только что вставлена
        return ev

    def update_event(self, event_id: str, **fields) -> None:
        allowed = {
            "name",
            "seed",
            "min_round_size",
            "is_mock",
            "managed",
            "host_login",
            "intake_open",
            "round_mode",
        }
        if not fields or set(fields) - allowed:
            raise ValueError("bad event fields")
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE events SET {sets} WHERE id=?", (*fields.values(), event_id))
        self.conn.commit()

    def delete_event(self, event_id: str) -> None:
        for table in (
            "skips",
            "accusations",
            "marks",
            "answers",
            "game",
            "teams",
            "players",
            "memberships",
            "questions",
        ):
            self.conn.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
        self.conn.execute("DELETE FROM events WHERE id=?", (event_id,))
        self.conn.commit()

    # ---- players ----
    def list_players(self, event_id: str) -> list[dict]:
        """По алфавиту: INSERT OR REPLACE меняет rowid, порядок «входа» всё равно не сохранить."""
        return self._rows("SELECT * FROM players WHERE event_id=? ORDER BY login", (event_id,))

    def get_player(self, event_id: str, login: str) -> dict | None:
        return self._one("SELECT * FROM players WHERE event_id=? AND login=?", (event_id, login))

    def upsert_player(
        self,
        event_id: str,
        login: str,
        team: int | None = None,
        is_captain: bool = False,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO players(event_id, login, team, is_captain) VALUES(?,?,?,?)",
            (event_id, login, team, int(is_captain)),
        )
        self.conn.commit()

    def delete_player(self, event_id: str, login: str) -> None:
        self.conn.execute("DELETE FROM players WHERE event_id=? AND login=?", (event_id, login))
        self.conn.commit()

    # ---- teams ----
    def list_teams(self, event_id: str) -> dict[int, str]:
        rows = self._rows("SELECT idx, name FROM teams WHERE event_id=? ORDER BY idx", (event_id,))
        return {int(r["idx"]): r["name"] or "" for r in rows}

    def set_team(self, event_id: str, idx: int, name: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO teams(event_id, idx, name) VALUES(?,?,?)", (event_id, idx, name)
        )
        self.conn.commit()

    # ---- game ----
    def load_game(self, event_id: str) -> dict | None:
        return self._one("SELECT * FROM game WHERE event_id=?", (event_id,))

    def save_game(self, event_id: str, **fields) -> None:
        """INSERT OR REPLACE по event_id: поля, не переданные явно, берутся из текущей строки."""
        row = self.load_game(event_id) or {}
        values = {f: fields.get(f, row.get(f)) for f in GAME_FIELDS}
        cols = ",".join(["event_id", *GAME_FIELDS])
        marks = ",".join("?" * (len(GAME_FIELDS) + 1))
        self.conn.execute(
            f"INSERT OR REPLACE INTO game({cols}) VALUES({marks})",
            (event_id, *(values[f] for f in GAME_FIELDS)),
        )
        self.conn.commit()

    def clear_game(self, event_id: str) -> None:
        """Сброс игры: ответы, отметки, обвинения, пропуски и состояние автомата."""
        for table in ("answers", "marks", "accusations", "skips", "game"):
            self.conn.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
        self.conn.commit()

    # ---- answers / marks ----
    def list_answers(self, event_id: str) -> dict[tuple[str, int], str]:
        return {
            (r["question_id"], int(r["team"])): r["text"] or ""
            for r in self._rows("SELECT * FROM answers WHERE event_id=?", (event_id,))
        }

    def set_answer(self, event_id: str, question_id: str, team: int, text: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO answers(event_id, question_id, team, text) VALUES(?,?,?,?)",
            (event_id, question_id, team, text),
        )
        self.conn.commit()

    def list_marks(self, event_id: str) -> dict[tuple[str, int], bool]:
        return {
            (r["question_id"], int(r["team"])): bool(r["correct"])
            for r in self._rows("SELECT * FROM marks WHERE event_id=?", (event_id,))
        }

    def set_mark(self, event_id: str, question_id: str, team: int, correct: bool) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO marks(event_id, question_id, team, correct) VALUES(?,?,?,?)",
            (event_id, question_id, team, int(correct)),
        )
        self.conn.commit()

    # ---- accusations / skips ----
    def list_accusations(self, event_id: str) -> list[dict]:
        return self._rows("SELECT * FROM accusations WHERE event_id=? ORDER BY rowid", (event_id,))

    def add_accusation(
        self, event_id: str, round_no: int, accuser: str, question_id: str, suspect: str
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO accusations(event_id, round, accuser, question_id, suspect)"
            " VALUES(?,?,?,?,?)",
            (event_id, round_no, accuser, question_id, suspect),
        )
        self.conn.execute(
            "DELETE FROM skips WHERE event_id=? AND round=? AND player=?",
            (event_id, round_no, accuser),
        )
        self.conn.commit()

    def list_skips(self, event_id: str) -> set[tuple[int, str]]:
        return {
            (int(r["round"]), r["player"])
            for r in self._rows("SELECT * FROM skips WHERE event_id=?", (event_id,))
        }

    def add_skip(self, event_id: str, round_no: int, player: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO skips(event_id, round, player) VALUES(?,?,?)",
            (event_id, round_no, player),
        )
        self.conn.execute(
            "DELETE FROM accusations WHERE event_id=? AND round=? AND accuser=?",
            (event_id, round_no, player),
        )
        self.conn.commit()

    # ---- users / memberships / questions (режим accounts) ----
    def list_users(self) -> list[dict]:
        return self._rows("SELECT * FROM users ORDER BY login")

    def get_user(self, login: str) -> dict | None:
        return self._one("SELECT * FROM users WHERE login=?", (login,))

    def create_user(self, login: str, password_hash: str) -> None:
        self.conn.execute(
            "INSERT INTO users(login, password_hash, created_at) VALUES(?,?,?)",
            (login, password_hash, time.time()),
        )
        self.conn.commit()

    def delete_user(self, login: str) -> None:
        self.conn.execute("DELETE FROM users WHERE login=?", (login,))
        self.conn.commit()

    def update_user_password(self, login: str, password_hash: str) -> None:
        self.conn.execute("UPDATE users SET password_hash=? WHERE login=?", (password_hash, login))
        self.conn.commit()

    def get_membership(self, event_id: str, login: str) -> dict | None:
        return self._one(
            "SELECT * FROM memberships WHERE event_id=? AND login=?", (event_id, login)
        )

    def list_memberships(self, event_id: str) -> list[dict]:
        return self._rows("SELECT * FROM memberships WHERE event_id=? ORDER BY rowid", (event_id,))

    def list_user_memberships(self, login: str) -> list[dict]:
        return self._rows("SELECT * FROM memberships WHERE login=? ORDER BY rowid", (login,))

    def add_membership(
        self, event_id: str, login: str, min_questions: int = 0, max_questions: int = 10
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO memberships(event_id, login, min_questions, max_questions)"
            " VALUES(?,?,?,?)",
            (event_id, login, int(min_questions), int(max_questions)),
        )
        self.conn.commit()

    def update_membership(self, event_id: str, login: str, **fields) -> None:
        allowed = {"min_questions", "max_questions"}
        if not fields or set(fields) - allowed:
            raise ValueError("bad membership fields")
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(
            f"UPDATE memberships SET {sets} WHERE event_id=? AND login=?",
            (*fields.values(), event_id, login),
        )
        self.conn.commit()

    def delete_membership(self, event_id: str, login: str) -> None:
        self.conn.execute("DELETE FROM memberships WHERE event_id=? AND login=?", (event_id, login))
        self.conn.commit()

    def list_questions(self, event_id: str, author: str | None = None) -> list[dict]:
        if author is None:
            return self._rows(
                "SELECT * FROM questions WHERE event_id=? ORDER BY author, idx", (event_id,)
            )
        return self._rows(
            "SELECT * FROM questions WHERE event_id=? AND author=? ORDER BY idx",
            (event_id, author),
        )

    def get_question(self, event_id: str, author: str, idx: int) -> dict | None:
        return self._one(
            "SELECT * FROM questions WHERE event_id=? AND author=? AND idx=?",
            (event_id, author, int(idx)),
        )

    def question_stats(self, event_id: str) -> dict:
        """Картинки в вопросах мероприятия по текущим данным БД (одним запросом).

        Считается по БД, а не по questions.json — работает и во время сбора вопросов.

        total / with_question_image / with_answer_image — по всем вопросам;
        by_author — [{author, total, with_question_image}] по алфавиту логинов. Пустая строка
        в поле картинки не считается.
        """
        rows = self._rows(
            """
            SELECT author,
                   COUNT(*) AS total,
                   SUM(CASE WHEN question_image IS NOT NULL AND question_image != ''
                            THEN 1 ELSE 0 END) AS with_question_image,
                   SUM(CASE WHEN answer_image IS NOT NULL AND answer_image != ''
                            THEN 1 ELSE 0 END) AS with_answer_image
            FROM questions
            WHERE event_id=?
            GROUP BY author
            ORDER BY author
            """,
            (event_id,),
        )
        return {
            "total": sum(int(r["total"]) for r in rows),
            "with_question_image": sum(int(r["with_question_image"]) for r in rows),
            "with_answer_image": sum(int(r["with_answer_image"]) for r in rows),
            "by_author": [
                {
                    "author": r["author"],
                    "total": int(r["total"]),
                    "with_question_image": int(r["with_question_image"]),
                }
                for r in rows
            ],
        }

    def count_questions(self, event_id: str, author: str | None = None) -> int:
        if author is None:
            row = self._one("SELECT COUNT(*) AS n FROM questions WHERE event_id=?", (event_id,))
        else:
            row = self._one(
                "SELECT COUNT(*) AS n FROM questions WHERE event_id=? AND author=?",
                (event_id, author),
            )
        return int(row["n"]) if row else 0

    def next_question_idx(self, event_id: str, author: str) -> int:
        row = self._one(
            "SELECT COALESCE(MAX(idx), 0) AS m FROM questions WHERE event_id=? AND author=?",
            (event_id, author),
        )
        return int(row["m"]) + 1 if row else 1

    def upsert_question(self, event_id: str, author: str, idx: int, **fields) -> None:
        allowed = {
            "question_md",
            "answer_md",
            "accepted_md",
            "comment_md",
            "question_image",
            "answer_image",
            "time_sec",
        }
        if not fields or set(fields) - allowed:
            raise ValueError("bad question fields")
        cols = ["event_id", "author", "idx", *fields.keys(), "updated_at"]
        marks = ",".join("?" * len(cols))
        self.conn.execute(
            f"INSERT OR REPLACE INTO questions({','.join(cols)}) VALUES({marks})",
            (event_id, author, int(idx), *fields.values(), time.time()),
        )
        self.conn.commit()

    def delete_question(self, event_id: str, author: str, idx: int) -> None:
        self.conn.execute(
            "DELETE FROM questions WHERE event_id=? AND author=? AND idx=?",
            (event_id, author, int(idx)),
        )
        self.conn.commit()

    def move_question(self, event_id: str, author: str, idx: int, direction: str) -> int | None:
        """Меняет вопрос idx с соседним того же автора (direction up/down по списку idx).

        Соседний — ближайший по отсортированному idx (пропуски в нумерации допустимы).
        Обмен через временные отрицательные значения в одной транзакции, чтобы не нарушить
        PRIMARY KEY(event_id, author, idx). Возвращает новый idx или None, если соседа нет.
        """
        if direction not in ("up", "down"):
            raise ValueError("bad direction")
        idxs = sorted(
            int(r["idx"])
            for r in self._rows(
                "SELECT idx FROM questions WHERE event_id=? AND author=?", (event_id, author)
            )
        )
        if idx not in idxs:
            return None
        pos = idxs.index(idx)
        npos = pos - 1 if direction == "up" else pos + 1
        if not 0 <= npos < len(idxs):
            return None
        other = idxs[npos]
        with self.conn:
            self.conn.execute(
                "UPDATE questions SET idx=-? WHERE event_id=? AND author=? AND idx=?",
                (idx, event_id, author, idx),
            )
            self.conn.execute(
                "UPDATE questions SET idx=? WHERE event_id=? AND author=? AND idx=?",
                (idx, event_id, author, other),
            )
            self.conn.execute(
                "UPDATE questions SET idx=? WHERE event_id=? AND author=? AND idx=-?",
                (other, event_id, author, idx),
            )
        return other

    def game_activity(self, event_id: str) -> bool:
        """Начатая игра (ответы, отметки, обвинения, пропуски): вопрос перестраивать нельзя."""
        for table in ("answers", "marks", "accusations", "skips"):
            if self._one(f"SELECT 1 AS x FROM {table} WHERE event_id=? LIMIT 1", (event_id,)):
                return True
        return False

    def shift_questions(self, event_id: str, author: str, from_idx: int) -> None:
        """Сдвигает idx > from_idx на единицу; два шага исключают конфликты PK."""
        self.conn.execute(
            "UPDATE questions SET idx=-idx WHERE event_id=? AND author=? AND idx>?",
            (event_id, author, int(from_idx)),
        )
        self.conn.execute(
            "UPDATE questions SET idx=-idx-1 WHERE event_id=? AND author=? AND idx<0",
            (event_id, author),
        )
        self.conn.commit()

    def delete_questions(self, event_id: str, author: str | None = None) -> None:
        if author is None:
            self.conn.execute("DELETE FROM questions WHERE event_id=?", (event_id,))
        else:
            self.conn.execute(
                "DELETE FROM questions WHERE event_id=? AND author=?", (event_id, author)
            )
        self.conn.commit()
