"""Автомат состояний (раздел 7 ТЗ + дополнения).

Все изменения сериализуются блокировкой на мероприятие и сразу пишутся в SQLite.
"""

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from . import scoring
from .db import Database
from .models import Accusation, Answer, Player, Question, RuleError, Team


class Phase(StrEnum):
    SETUP = "SETUP"
    ROUND_INTRO = "ROUND_INTRO"
    Q_DISCUSS = "Q_DISCUSS"
    Q_ANSWER = "Q_ANSWER"
    Q_DONE = "Q_DONE"
    ROUND_END = "ROUND_END"
    MOLE_VOTE = "MOLE_VOTE"
    REVIEW = "REVIEW"
    ROUND_SCORES = "ROUND_SCORES"
    FINAL_RECAP = "FINAL_RECAP"  # пошаговый разбор: вопрос -> автор -> обвинения -> сводка
    FINAL_TOTALS = "FINAL_TOTALS"
    FINAL_WINNER = "FINAL_WINNER"


# (текущая фаза, команда) -> допустимые переходы; всё остальное отклоняется ошибкой
HOST_COMMANDS = {
    "SETUP": {"start_game"},  # нужны 2 команды и 2 капитана
    "ROUND_INTRO": {"start_question"},
    "Q_DISCUSS": {"pause", "resume", "adjust_timer", "skip_question"},
    "Q_ANSWER": set(),  # переход по таймеру
    "Q_DONE": {"next"},  # следующий вопрос или ROUND_END
    "ROUND_END": {"open_mole_vote", "start_review"},
    "MOLE_VOTE": {"close_mole_vote"},  # -> REVIEW
    "REVIEW": {"mark", "review_next", "review_prev"},  # последний вопрос -> ROUND_SCORES
    "ROUND_SCORES": {"next_round", "reopen_round"},  # последний раунд -> FINAL_RECAP
    "FINAL_RECAP": {"final_next", "final_auto"},
    "FINAL_TOTALS": {"final_next"},
    "FINAL_WINNER": set(),
}

TOKENS_PER_ROUND = 1  # один жетон обвинения на каждый раунд (не переносится)
ANSWER_WINDOW = 10.0
FINAL_AUTO_INTERVAL = 5.0
RECAP_SUBSTEPS = 3  # 1) вопрос и ответы, 2) автор, 3) обвинения
MAX_ANSWER_LEN = 300
MAX_TEAM_NAME = 40


def _threading_timer(delay: float, callback: Callable[[], None]):
    timer = threading.Timer(delay, callback)
    timer.daemon = True
    timer.start()
    return timer


def question_ref(q: Question) -> str:
    """Публичная ссылка на вопрос: раунд-позиция.

    Настоящий id (в нём логин автора) наружу не отдаём.
    """

    return f"{q.round}-{q.pos}"


@dataclass
class GameState:
    event_id: str
    event_name: str = ""
    status: str = "draft"  # draft | ready | live | finished
    is_mock: bool = False
    settings: dict = field(default_factory=dict)
    join_url: str = ""
    host_token: str = ""
    host_qr_hidden: bool = False

    phase: Phase = Phase.SETUP
    round: int | None = None
    pos: int | None = None
    review_pos: int | None = None
    final_step: int = 0
    final_auto: bool = False
    deadline_ts: float | None = None
    version: int = 0
    paused_left: float | None = None
    scores_locked_upto: int = 0

    teams: list[Team] = field(default_factory=list)
    players: list[Player] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)  # упорядочены по round, pos
    answers: dict[tuple[str, int], Answer] = field(default_factory=dict)  # (question_id, team_id)
    marks: dict[tuple[str, int], bool] = field(default_factory=dict)
    accusations: list[Accusation] = field(default_factory=list)
    mole_ready: dict[int, set[int]] = field(default_factory=dict)  # round -> готовые/пропустившие
    connected: set[int] = field(default_factory=set)  # игроки с открытым WebSocket

    # Служебное (не сериализуется в views). Критические секции под lock никогда
    # не приостанавливаются (внутри нет await), поэтому threading.RLock сериализует
    # переходы и при нескольких циклах событий/потоках; таймер живёт в своём потоке.
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    db: Database | None = field(default=None, repr=False)
    on_change: Callable[[], None] | None = field(default=None, repr=False)
    on_host_sessions_end: Callable[[], None] | None = field(default=None, repr=False)
    clock: Callable[[], float] = field(default=time.time, repr=False)
    timer_factory: Callable[[float, Callable[[], None]], Any] = field(
        default=_threading_timer, repr=False
    )
    answer_window: float = field(default=ANSWER_WINDOW, repr=False)
    _timer: Any = field(default=None, repr=False)
    _timer_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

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

    # ---------- загрузка / сохранение ----------
    @classmethod
    def load(cls, db: Database, event_id: str) -> "GameState":
        ev = db.get_event(event_id)
        if ev is None:
            raise RuleError("мероприятие не найдено")
        st = cls(
            event_id=event_id,
            event_name=ev.name,
            status=ev.status,
            is_mock=ev.is_mock,
            settings=dict(ev.settings),
            host_token=ev.host_token or "",
            host_qr_hidden=ev.host_qr_hidden,
            db=db,
        )
        st.reload()
        row = db.load_state(event_id)
        if row:
            st.phase = Phase(row["phase"])
            st.round = row["round"]
            st.pos = row["pos"]
            st.review_pos = row["review_pos"]
            st.final_step = row["final_step"] or 0
            st.final_auto = bool(row["final_auto"])
            st.deadline_ts = row["deadline_ts"]
            st.version = row["version"] or 0
            st.paused_left = row["paused_left"]
            st.scores_locked_upto = row["scores_locked_upto"] or 0
        return st

    def reload(self) -> None:
        """Перечитывает из БД всё, кроме скалярного состояния автомата (после import/reset/join)."""
        if self.db is None:
            return
        eid = self.event_id
        self.teams = self.db.list_teams(eid)
        self.players = self.db.list_players(eid)
        self.questions = self.db.list_questions(eid)
        self.answers = {(a.question_id, a.team_id): a for a in self.db.list_answers(eid)}
        self.marks = self.db.list_marks(eid)
        self.accusations = self.db.list_accusations(eid)
        self.mole_ready = self.db.mole_done(eid)
        ev = self.db.get_event(eid)
        if ev is not None:
            self.host_token = ev.host_token or ""
            self.host_qr_hidden = ev.host_qr_hidden

    def state_fields(self) -> dict:
        return {f: getattr(self, f) for f in self.STATE_FIELDS}

    def persist(self) -> None:
        if self.db is not None:
            self.db.save_state(self.event_id, **self.state_fields())

    def commit(self) -> None:
        """После любого изменения: version++, запись в SQLite, перезапуск таймера, рассылка."""
        self.version += 1
        self.persist()
        self.schedule_timer()
        if self.on_change is not None:
            self.on_change()

    def _set_status(self, status: str) -> None:
        self.status = status
        if self.db is not None:
            self.db.update_event(self.event_id, status=status)

    # ---------- справочные ----------
    def rounds_total(self) -> int:
        return int(self.settings.get("rounds") or max((q.round for q in self.questions), default=0))

    def round_questions(self, round_no: int | None = None) -> list[Question]:
        rnd = self.round if round_no is None else round_no
        return [q for q in self.questions if q.round == rnd]

    def question_by_ref(self, ref: str, round_no: int | None = None) -> Question | None:
        for q in self.round_questions(round_no):
            if question_ref(q) == ref:
                return q
        return None

    def current_question(self) -> Question | None:
        if self.round is None or self.pos is None:
            return None
        return next((q for q in self.round_questions() if q.pos == self.pos), None)

    def review_question(self) -> Question | None:
        qs = self.round_questions()
        if self.review_pos is None or not 0 <= self.review_pos < len(qs):
            return None
        return qs[self.review_pos]

    def player(self, player_id: int | None) -> Player | None:
        if player_id is None:
            return None
        return next((p for p in self.players if p.id == player_id), None)

    def team(self, team_id: int | None) -> Team | None:
        return next((t for t in self.teams if t.id == team_id), None)

    def team_name(self, team_id: int | None) -> str:
        t = self.team(team_id)
        return t.name if t else ""

    def is_captain(self, player_id: int | None) -> bool:
        return any(t.captain_id == player_id for t in self.teams)

    def active_players(self) -> list[Player]:
        return [p for p in self.players if p.status == "active"]

    def tokens_left(self, player_id: int, round_no: int | None = None) -> int:
        """Жетоны, доступные игроку в раунде: 1, пока он не обвинил в этом раунде."""
        rnd = self.round if round_no is None else round_no
        used = any(a.accuser_id == player_id and a.round == rnd for a in self.accusations)
        return 0 if used else TOKENS_PER_ROUND

    def question_label(self, question_id: str) -> str:
        q = next((x for x in self.questions if x.id == question_id), None)
        return q.label if q else question_id

    def scoring_inputs(self, rounds_upto: int | None = None) -> tuple[list, list, list, list, list]:
        """Данные для compute_scores: (players, questions, marks, accusations, teams)."""
        team_ids = [t.id for t in self.teams]
        players = [
            scoring.Player(p.id, p.team_id) for p in self.active_players() if p.team_id in team_ids
        ]
        questions = [
            scoring.Question(q.id, q.author_id, q.round)
            for q in self.questions
            if rounds_upto is None or q.round <= rounds_upto
        ]
        qids = {q.id for q in questions}
        accusations = [
            scoring.Accusation(a.round, a.question_id, a.accuser_id, a.suspect_id)
            for a in self.accusations
            if a.question_id in qids
        ]
        return players, questions, self.marks, accusations, team_ids

    def is_mole_ready(self, player_id: int) -> bool:
        """Игрок нажал «Готов» или «Пропустить» в текущем раунде."""
        return player_id in self.mole_ready.get(self.round or 0, set())

    def mole_ready_set(self) -> set[int]:
        return {p.id for p in self.active_players() if self.is_mole_ready(p.id)}

    def recap_steps_total(self) -> int:
        return RECAP_SUBSTEPS * len(self.questions)

    # ---------- таймер ----------
    def schedule_timer(self) -> None:
        """Один таймер на мероприятие: срабатывает в ближайший дедлайн.

        Пересоздаётся при любом изменении таймера.
        """
        with self._timer_lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            if self.deadline_ts is None:
                return
            delay = max(0.0, self.deadline_ts - self.clock())
            self._timer = self.timer_factory(delay, self._on_timer)

    def cancel_timer(self) -> None:
        with self._timer_lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None

    def _on_timer(self) -> None:
        """Дедлайн наступил: Q_DISCUSS -> Q_ANSWER -> Q_DONE или шаг автопрокрутки разбора."""
        with self.lock:
            if self.deadline_ts is None or self.clock() < self.deadline_ts:
                return  # таймер уже перезапланирован
            if self.advance_if_due():
                self.commit()

    def advance_if_due(self, now: float | None = None) -> bool:
        """По дедлайну: Q_DISCUSS -> Q_ANSWER -> Q_DONE; в FINAL_RECAP — шаг автопрокрутки."""
        now = self.clock() if now is None else now
        if self.deadline_ts is None or now < self.deadline_ts:
            return False
        if self.phase is Phase.Q_DISCUSS:
            self.phase = Phase.Q_ANSWER
            self.deadline_ts = now + self.answer_window
            return True
        if self.phase is Phase.Q_ANSWER:
            self._close_answer_window(now)
            self.phase = Phase.Q_DONE
            self.deadline_ts = None
            return True
        if self.phase is Phase.FINAL_RECAP and self.final_auto:
            self._recap_step()
            if self.final_auto:
                self.deadline_ts = now + FINAL_AUTO_INTERVAL
            return True
        self.deadline_ts = None
        return False

    def _close_answer_window(self, now: float) -> None:
        """Забирает последний черновик как ответ, если капитан не успел нажать «Отправить»."""
        q = self.current_question()
        if q is None:
            return
        for key, ans in list(self.answers.items()):
            if key[0] == q.id and ans.submitted_at is None:
                ans.submitted_at = now
                if self.db is not None:
                    self.db.upsert_answer(self.event_id, q.id, ans.team_id, ans.text, now)

    # ---------- команды ведущего ----------
    def host(self, cmd: str, args: dict | None = None) -> None:
        args = dict(args or {})
        handler = _HOST_HANDLERS.get(cmd)
        if handler is None:
            raise RuleError(f"неизвестная команда: {cmd}")
        with self.lock:
            allowed = HOST_COMMANDS.get(self.phase.value)
            if allowed is not None and cmd in _TRANSITION_COMMANDS and cmd not in allowed:
                raise RuleError(f"«{cmd}» недопустимо в фазе {self.phase.value}")
            handler(self, args)
            self.commit()

    @staticmethod
    def _int(args: dict, key: str) -> int:
        try:
            return int(args[key])
        except (KeyError, TypeError, ValueError) as e:
            raise RuleError(f"параметр {key} обязателен") from e

    @staticmethod
    def _str(args: dict, key: str) -> str:
        v = args.get(key)
        return v.strip() if isinstance(v, str) else ""

    def _require_active(self, player_id: int) -> Player:
        p = self.player(player_id)
        if p is None or p.status != "active":
            raise RuleError("игрок не найден или не подтверждён")
        return p

    def _host_start_game(self, args: dict) -> None:
        if len(self.teams) != 2:
            raise RuleError("нужны две команды")
        for t in self.teams:
            if not t.name.strip():
                raise RuleError("введите названия команд")
            if t.captain_id is None or self.player(t.captain_id) is None:
                raise RuleError("в каждой команде нужен капитан")
            if self.player(t.captain_id).team_id != t.id:  # type: ignore[union-attr]
                raise RuleError("капитан должен быть в своей команде")
            if not any(p.team_id == t.id for p in self.active_players()):
                raise RuleError("в команде нет игроков")
        team_ids = {t.id for t in self.teams}
        if any(p.team_id not in team_ids for p in self.active_players()):
            raise RuleError("есть игроки без команды")
        if not self.questions or self.rounds_total() < 1:
            raise RuleError("вопросы не импортированы")
        self.phase = Phase.ROUND_INTRO
        self.round = 1
        self.pos = 0
        self.review_pos = None
        self.final_step = 0
        self.final_auto = False
        self.deadline_ts = None
        self.paused_left = None
        self.scores_locked_upto = 0
        self._set_host_qr_hidden(True)  # QR ведущего скрывается при старте первого раунда
        self._set_status("live")

    def _start_question(self) -> None:
        qs = self.round_questions()
        if self.pos is None:
            self.pos = 0
        if self.pos >= len(qs):
            raise RuleError("в раунде больше нет вопросов")
        self.pos += 1
        self.phase = Phase.Q_DISCUSS
        self.paused_left = None
        self.deadline_ts = self.clock() + self.current_question().time_sec  # type: ignore[union-attr]

    def _host_start_question(self, args: dict) -> None:
        self._start_question()

    def _host_pause(self, args: dict) -> None:
        if self.deadline_ts is None:
            raise RuleError("таймер не запущен")
        self.paused_left = max(0.0, self.deadline_ts - self.clock())
        self.deadline_ts = None

    def _host_resume(self, args: dict) -> None:
        if self.paused_left is None:
            raise RuleError("пауза не установлена")
        self.deadline_ts = self.clock() + self.paused_left
        self.paused_left = None

    def _host_adjust_timer(self, args: dict) -> None:
        try:
            delta = float(args.get("delta", 0))
        except (TypeError, ValueError) as e:
            raise RuleError("delta должно быть числом") from e
        if not -300 <= delta <= 300:
            raise RuleError("delta должно быть в пределах ±300")
        if self.paused_left is not None:
            self.paused_left = max(0.0, self.paused_left + delta)
        elif self.deadline_ts is not None:
            self.deadline_ts = max(self.clock(), self.deadline_ts + delta)
        else:
            raise RuleError("таймер не запущен")

    def _host_skip_question(self, args: dict) -> None:
        """Пропустить обсуждение: сразу открыть окно ответа (10 с)."""
        self.phase = Phase.Q_ANSWER
        self.paused_left = None
        self.deadline_ts = self.clock() + self.answer_window

    def _host_next(self, args: dict) -> None:
        if self.pos is not None and self.pos < len(self.round_questions()):
            self._start_question()
        else:
            self.phase = Phase.ROUND_END

    def _host_open_mole_vote(self, args: dict) -> None:
        self.phase = Phase.MOLE_VOTE

    def _host_start_review(self, args: dict) -> None:
        self.phase = Phase.REVIEW
        self.review_pos = 0

    def _host_close_mole_vote(self, args: dict) -> None:
        """Закрыть голосование: не ответившие считаются пропустившими (без штрафов)."""
        self.phase = Phase.REVIEW
        self.review_pos = 0

    def _resolve_question(self, args: dict) -> Question:
        ref = args.get("question_id") or args.get("ref")
        if ref:
            q = self.question_by_ref(str(ref))
            if q is None:
                raise RuleError("вопрос не из этого раунда")
            return q
        q = self.review_question()
        if q is None:
            raise RuleError("нет текущего вопроса")
        return q

    def _host_mark(self, args: dict) -> None:
        q = self._resolve_question(args)
        team_id = self._int(args, "team_id")
        if self.team(team_id) is None:
            raise RuleError("нет такой команды")
        correct = bool(args.get("correct"))
        self.marks[(q.id, team_id)] = correct
        if self.db is not None:
            self.db.set_mark(self.event_id, q.id, team_id, correct)

    def _host_review_next(self, args: dict) -> None:
        if self.review_pos is None:
            raise RuleError("проверка не начата")
        if self.review_pos < len(self.round_questions()) - 1:
            self.review_pos += 1
        else:
            self.phase = Phase.ROUND_SCORES
            self.scores_locked_upto = self.round or 0

    def _host_review_prev(self, args: dict) -> None:
        if self.review_pos is None or self.review_pos <= 0:
            raise RuleError("это первый вопрос раунда")
        self.review_pos -= 1

    def _host_next_round(self, args: dict) -> None:
        if self.round is None:
            raise RuleError("раунд не начат")
        if self.round < self.rounds_total():
            self.round += 1
            self.pos = 0
            self.review_pos = None
            self.phase = Phase.ROUND_INTRO
        else:
            self.phase = Phase.FINAL_RECAP
            self.final_step = 0
            self.final_auto = False
            self.deadline_ts = None

    def _host_reopen_round(self, args: dict) -> None:
        self.phase = Phase.REVIEW
        self.review_pos = 0
        self.scores_locked_upto = max(0, (self.round or 1) - 1)

    def _recap_step(self) -> None:
        """Один подшаг разбора; после последнего подшага всех вопросов — сводка и стоп."""
        if self.final_step < self.recap_steps_total():
            self.final_step += 1
        if self.final_step >= self.recap_steps_total():
            self.final_auto = False
            self.deadline_ts = None

    def _host_final_next(self, args: dict) -> None:
        if self.phase is Phase.FINAL_RECAP:
            self.final_auto = False
            self.deadline_ts = None
            if self.final_step >= self.recap_steps_total():
                self.phase = Phase.FINAL_TOTALS  # сводка показана — к итоговой таблице
            else:
                self._recap_step()
        elif self.phase is Phase.FINAL_TOTALS:
            self.phase = Phase.FINAL_WINNER
            self._set_status("finished")
        else:
            raise RuleError("финал уже завершён")

    def _host_final_auto(self, args: dict) -> None:
        """Автопрокрутка разбора с интервалом 5 с (включается и выключается ведущим)."""
        on = bool(args.get("on", not self.final_auto))
        if on and self.final_step >= self.recap_steps_total():
            raise RuleError("разбор уже завершён")
        self.final_auto = on
        self.deadline_ts = self.clock() + FINAL_AUTO_INTERVAL if on else None

    # ---------- QR ведущего ----------
    def _set_host_qr_hidden(self, hidden: bool) -> None:
        self.host_qr_hidden = hidden
        if self.db is not None:
            self.db.update_event(self.event_id, host_qr_hidden=hidden)

    def _host_hide_host_qr(self, args: dict) -> None:
        self._set_host_qr_hidden(True)

    def _host_regen_host_token(self, args: dict) -> None:
        """Новый токен: старые QR-ссылки перестают работать, открытые сессии ведущих живут."""
        if self.db is None:
            raise RuleError("нет базы данных")
        import secrets

        self.db.update_event(
            self.event_id, host_token=secrets.token_urlsafe(32), host_qr_hidden=False
        )
        self.host_token = self.db.get_event(self.event_id).host_token  # type: ignore[union-attr]
        self.host_qr_hidden = False

    def _host_end_host_sessions(self, args: dict) -> None:
        """Аннулировать все сессии ведущего (включая текущую)."""
        if self.on_host_sessions_end is not None:
            self.on_host_sessions_end()

    # ---------- команды ведущего: команды и игроки (в любой фазе) ----------
    def _host_create_team(self, args: dict) -> None:
        if len(self.teams) >= 2:
            raise RuleError("команд уже две")
        if self.db is None:
            raise RuleError("нет базы данных")
        name = self._str(args, "name") or f"Команда {len(self.teams) + 1}"
        self.db.add_team(self.event_id, name[:MAX_TEAM_NAME])
        self.teams = self.db.list_teams(self.event_id)

    def _host_set_team_name(self, args: dict) -> None:
        team = self.team(self._int(args, "team_id"))
        name = self._str(args, "name")
        if team is None or not name:
            raise RuleError("укажите команду и название")
        team.name = name[:MAX_TEAM_NAME]
        if self.db is not None:
            self.db.update_team(team.id, name=team.name)

    def _host_set_captain(self, args: dict) -> None:
        team = self.team(self._int(args, "team_id"))
        p = self._require_active(self._int(args, "player_id"))
        if team is None or p.team_id != team.id:
            raise RuleError("капитан должен быть игроком этой команды")
        team.captain_id = p.id
        if self.db is not None:
            self.db.update_team(team.id, captain_id=p.id)

    def _host_assign_team(self, args: dict) -> None:
        p = self._require_active(self._int(args, "player_id"))
        team_id = args.get("team_id")
        team_id = int(team_id) if team_id not in (None, "") else None
        if team_id is not None and self.team(team_id) is None:
            raise RuleError("нет такой команды")
        if team_id is None and self.phase is not Phase.SETUP:
            raise RuleError("во время игры игрока можно только перевести в другую команду")
        p.team_id = team_id
        if self.db is not None:
            self.db.update_player(p.id, team_id=team_id)

    def _host_draw_teams(self, args: dict) -> None:
        """Жеребьёвка: две команды с равным числом игроков (разница не больше 1)."""
        if self.db is None:
            raise RuleError("нет базы данных")
        if len(self.teams) < 2:
            for i in range(len(self.teams), 2):
                self.db.add_team(self.event_id, f"Команда {i + 1}")
            self.teams = self.db.list_teams(self.event_id)
        players = list(self.active_players())
        random.SystemRandom().shuffle(players)
        half = (len(players) + 1) // 2  # при нечётном числе лишний игрок идёт в первую команду
        first, second = self.teams[0], self.teams[1]
        for i, p in enumerate(players):
            p.team_id = first.id if i < half else second.id
            self.db.update_player(p.id, team_id=p.team_id)

    def _host_approve_player(self, args: dict) -> None:
        p = self.player(self._int(args, "player_id"))
        if p is None or p.status != "pending":
            raise RuleError("игрок не ожидает подтверждения")
        p.status = "active"
        if self.db is not None:
            self.db.update_player(p.id, status="active")

    def _host_reject_player(self, args: dict) -> None:
        p = self.player(self._int(args, "player_id"))
        if p is None or p.status != "pending":
            raise RuleError("игрок не ожидает подтверждения")
        self.players.remove(p)
        if self.db is not None:
            self.db.delete_player(p.id)

    def _host_approve_all_pending(self, args: dict) -> None:
        for p in list(self.players):
            if p.status == "pending":
                p.status = "active"
                if self.db is not None:
                    self.db.update_player(p.id, status="active")

    def _claim(self, claim_id: int) -> None:
        if self.db is None:
            raise RuleError("нет базы данных")
        claim = self.db.get_claim(claim_id)
        if claim is None or claim.status != "pending":
            raise RuleError("запрос уже обработан")
        return claim

    def _host_approve_claim(self, args: dict) -> None:
        claim = self._claim(self._int(args, "claim_id"))
        self.db.set_claim_status(claim.id, "approved")  # type: ignore[union-attr]
        p = self.player(claim.player_id)
        if p is not None:
            p.session_token = None  # старая сессия аннулируется, новое устройство войдёт повторно
            self.db.update_player(p.id, session_token=None)  # type: ignore[union-attr]

    def _host_reject_claim(self, args: dict) -> None:
        claim = self._claim(self._int(args, "claim_id"))
        self.db.set_claim_status(claim.id, "rejected")  # type: ignore[union-attr]

    # ---------- команды игроков ----------
    def submit_answer(self, player_id: int, text: str) -> None:
        with self.lock:
            p = self._require_active(player_id)
            if not self.is_captain(p.id):
                raise RuleError("ответ сдаёт капитан команды")
            if self.phase not in (Phase.Q_DISCUSS, Phase.Q_ANSWER):
                raise RuleError("сейчас нельзя сдать ответ")
            text = (text or "").strip()
            if not text:
                raise RuleError("пустой ответ")
            if len(text) > MAX_ANSWER_LEN:
                raise RuleError(f"ответ длиннее {MAX_ANSWER_LEN} символов")
            q = self.current_question()
            if q is None or p.team_id is None:
                raise RuleError("нет текущего вопроса")
            submitted = self.clock() if self.phase is Phase.Q_ANSWER else None
            self.answers[(q.id, p.team_id)] = Answer(q.id, p.team_id, text, submitted)
            if self.db is not None:
                self.db.upsert_answer(self.event_id, q.id, p.team_id, text, submitted)
            self.commit()

    def accuse(self, player_id: int, question_ref_: str, suspect_id: int) -> None:
        with self.lock:
            p = self._require_active(player_id)
            if self.phase is not Phase.MOLE_VOTE:
                raise RuleError("выбор крота сейчас закрыт")
            if self.tokens_left(p.id) <= 0:
                raise RuleError("жетон этого раунда уже использован")
            if self.is_mole_ready(p.id):
                raise RuleError("вы уже отметили готовность")
            suspect = self.player(suspect_id)
            if suspect is None or suspect.status != "active":
                raise RuleError("подозреваемый не найден")
            if suspect.id == p.id:
                raise RuleError("нельзя обвинить себя")
            if p.team_id is None or suspect.team_id != p.team_id:
                raise RuleError("подозреваемый должен быть из вашей команды")
            if not suspect.has_questions:
                raise RuleError("этот игрок не писал вопросы")
            q = self.question_by_ref(str(question_ref_))
            if q is None:
                raise RuleError("вопрос не из этого раунда")
            self.accusations.append(Accusation(self.round or 0, q.id, p.id, suspect.id))
            if self.db is not None:
                self.db.add_accusation(self.event_id, self.accusations[-1])
            self.commit()

    def mole_done(self, player_id: int) -> None:
        """«Готов» или «Пропустить, никого не обвиняю»: игрок отмечается готовым на этот раунд.

        Пропуск не тратит жетон и ничего не стоит; не нажавшие ничего считаются пропустившими.
        """
        with self.lock:
            p = self._require_active(player_id)
            if self.phase is not Phase.MOLE_VOTE:
                raise RuleError("выбор крота сейчас закрыт")
            rnd = self.round or 0
            self.mole_ready.setdefault(rnd, set()).add(p.id)
            if self.db is not None:
                self.db.add_mole_done(self.event_id, rnd, p.id)
            self.commit()


_TRANSITION_COMMANDS = {c for cmds in HOST_COMMANDS.values() for c in cmds}

_HOST_HANDLERS: dict[str, Callable[[GameState, dict], None]] = {
    "start_game": GameState._host_start_game,
    "start_question": GameState._host_start_question,
    "pause": GameState._host_pause,
    "resume": GameState._host_resume,
    "adjust_timer": GameState._host_adjust_timer,
    "skip_question": GameState._host_skip_question,
    "next": GameState._host_next,
    "open_mole_vote": GameState._host_open_mole_vote,
    "start_review": GameState._host_start_review,
    "close_mole_vote": GameState._host_close_mole_vote,
    "mark": GameState._host_mark,
    "review_next": GameState._host_review_next,
    "review_prev": GameState._host_review_prev,
    "next_round": GameState._host_next_round,
    "reopen_round": GameState._host_reopen_round,
    "final_next": GameState._host_final_next,
    "final_auto": GameState._host_final_auto,
    "hide_host_qr": GameState._host_hide_host_qr,
    "regen_host_token": GameState._host_regen_host_token,
    "end_host_sessions": GameState._host_end_host_sessions,
    "create_team": GameState._host_create_team,
    "set_team_name": GameState._host_set_team_name,
    "set_captain": GameState._host_set_captain,
    "assign_team": GameState._host_assign_team,
    "draw_teams": GameState._host_draw_teams,
    "approve_player": GameState._host_approve_player,
    "reject_player": GameState._host_reject_player,
    "approve_all_pending": GameState._host_approve_all_pending,
    "approve_claim": GameState._host_approve_claim,
    "reject_claim": GameState._host_reject_claim,
}
