"""Игровая логика (раздел 6 дизайна v2.1): фазы, переходы, ленивый tick, команды.

Все команды идут под глобальным LOCK: tick(now) -> проверка фазы -> изменение -> version += 1.
Фоновых задач нет: фазы двигаются по deadline_ts при любом запросе.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import scoring
from .db import Database
from .loader import LOGIN_RE, Question
from .sanitize import text_of
from .service import EventData, RuleError, event_data, publish_images, rules_text

LOCK = threading.RLock()
ANSWER_WINDOW = 10.0
ANSWER_GRACE = 2.0
RECAP_AUTO_INTERVAL = 5.0
MAX_ANSWER_LEN = 300
MAX_TEAM_NAME = 40
TEAM_COUNT = 2


@dataclass
class Player:
    login: str
    team: int | None = None
    is_captain: bool = False
    status: str = "active"  # active | pending


@dataclass
class Accusation:
    round: int
    accuser: str
    question_id: str
    suspect: str


@dataclass
class Game:
    event: dict
    data: EventData
    rules: str
    phase: str = "SETUP"
    round: int | None = None
    pos: int | None = None
    step: int = 0
    deadline_ts: float | None = None
    paused_left: float | None = None
    auto_step_ts: float | None = None
    host_qr_visible: bool = True
    version: int = 0
    teams: dict[int, str] = field(default_factory=dict)
    players: list[Player] = field(default_factory=list)
    answers: dict[tuple[str, int], str] = field(default_factory=dict)
    marks: dict[tuple[str, int], bool] = field(default_factory=dict)
    accusations: list[Accusation] = field(default_factory=list)
    skips: set[tuple[int, str]] = field(default_factory=set)
    clock: Callable[[], float] = field(default=time.time, repr=False)
    public_images: dict[str, str] = field(
        default_factory=dict
    )  # assets/… -> /public/<id>/<token>.<ext>

    # ---------- загрузка / сохранение ----------
    @classmethod
    def load(cls, db: Database, events_dir: Path, event_id: str) -> "Game":
        ev = db.get_event(event_id)
        if ev is None:
            raise RuleError("мероприятие не найдено")
        g = cls(event=ev, data=event_data(events_dir, ev), rules=rules_text(events_dir, event_id))
        # публичные копии картинок (токены вместо имён с логинами) — один раз на мероприятие
        g.public_images, image_warnings = publish_images(
            events_dir, db.path.parent, event_id, g.data
        )
        g.data.warnings.extend(image_warnings)
        g.teams = db.list_teams(event_id)
        g.players = [
            Player(p["login"], p["team"], bool(p["is_captain"]), p["status"])
            for p in db.list_players(event_id)
        ]
        g.answers = db.list_answers(event_id)
        g.marks = db.list_marks(event_id)
        g.accusations = [
            Accusation(a["round"], a["accuser"], a["question_id"], a["suspect"])
            for a in db.list_accusations(event_id)
        ]
        g.skips = db.list_skips(event_id)
        row = db.load_game(event_id)
        if row:
            g.phase = row["phase"]
            g.round = row["round"]
            g.pos = row["pos"]
            g.step = row["step"] or 0
            g.deadline_ts = row["deadline_ts"]
            g.paused_left = row["paused_left"]
            g.auto_step_ts = row["auto_step_ts"]
            g.host_qr_visible = bool(row["host_qr_visible"])
            g.version = row["version"] or 0
        return g

    def save(self, db: Database, bump: bool = True) -> None:
        """Записывает состояние автомата; version растёт только на видимых другим изменениях.

        version монотонна и не сбрасывается: по ней клиенты получают 304 на опросе, и возврат к 0
        выдал бы 304 на устаревшее состояние после сброса игры.
        """
        if bump:
            self.version += 1
        db.save_game(
            self.event["id"],
            phase=self.phase,
            round=self.round,
            pos=self.pos,
            step=self.step,
            deadline_ts=self.deadline_ts,
            paused_left=self.paused_left,
            auto_step_ts=self.auto_step_ts,
            host_qr_visible=int(self.host_qr_visible),
            version=self.version,
        )

    def reset(self, db: Database) -> None:
        """Сброс игры: состояние автомата, ответы, отметки, обвинения и пропуски."""
        self.phase, self.round, self.pos, self.step = "SETUP", None, None, 0
        self.deadline_ts = self.paused_left = self.auto_step_ts = None
        self.answers, self.marks, self.accusations, self.skips = {}, {}, [], set()
        self.host_qr_visible = True
        db.clear_game(self.event["id"])

    # ---------- справочные ----------
    def player(self, login: str | None) -> Player | None:
        return next((p for p in self.players if p.login == login), None)

    def has_questions(self, login: str) -> bool:
        return login in self.data.authors

    def active_players(self) -> list[Player]:
        return [p for p in self.players if p.status == "active"]

    def pending_players(self) -> list[Player]:
        return [p for p in self.players if p.status == "pending"]

    def team_players(self, idx: int) -> list[Player]:
        return [p for p in self.active_players() if p.team == idx]

    def captain_of(self, idx: int) -> Player | None:
        return next((p for p in self.team_players(idx) if p.is_captain), None)

    def rounds_total(self) -> int:
        return len(self.data.rounds)

    def round_questions(self) -> list[Question]:
        if not self.round:
            return []
        return self.data.rounds[self.round - 1] if self.round <= len(self.data.rounds) else []

    def current_question(self) -> Question | None:
        return next((q for q in self.round_questions() if q.pos == self.pos), None)

    def review_question(self) -> Question | None:
        qs = self.round_questions()
        return qs[self.step] if 0 <= self.step < len(qs) else None

    def recap_steps_total(self) -> int:
        # на вопрос: результат, затем автор и обвинения; последний шаг — сводка обвинений отдельным
        # экраном (иначе на ТВ она обрезается вместе с вопросом)
        return 2 * len(self.data.questions) + 1

    def question_title(self, q: Question) -> str:
        title = text_of(q.question_html) or f"Вопрос {q.num}"
        return title if len(title) <= 70 else title[:70].rstrip() + "…"

    def accused_this_round(self, login: str) -> Accusation | None:
        return next(
            (a for a in self.accusations if a.round == self.round and a.accuser == login), None
        )

    def skipped_this_round(self, login: str) -> bool:
        return (self.round, login) in self.skips

    def token_left(self, login: str) -> int:
        """Жетон раунда: 1, пока игрок не обвинил в текущем раунде."""
        return 0 if self.accused_this_round(login) else 1

    def mole_counts(self) -> tuple[int, int]:
        eligible = [p for p in self.active_players() if p.team is not None]
        ready = [
            p
            for p in eligible
            if self.accused_this_round(p.login) or self.skipped_this_round(p.login)
        ]
        return len(ready), len(eligible)

    def scores(self) -> scoring.Scores:
        idx = {
            p.login: i for i, p in enumerate(self.active_players(), start=1) if p.team is not None
        }
        players = [
            scoring.Player(i, p.team)
            for p in self.active_players()
            if p.team is not None
            for i in [idx[p.login]]
        ]
        author_idx = {
            login: i
            for i, p in enumerate(self.active_players(), start=1)
            if p.team is not None
            for login in [p.login]
        }
        questions = [
            scoring.Question(q.id, author_idx.get(q.author), q.round) for q in self.data.questions
        ]
        accusations = [
            scoring.Accusation(a.round, a.question_id, idx[a.accuser], idx[a.suspect])
            for a in self.accusations
            if a.accuser in idx and a.suspect in idx
        ]
        return scoring.compute_scores(players, questions, self.marks, accusations, list(self.teams))

    # ---------- tick ----------
    def tick(self, now: float | None = None) -> bool:
        """Ленивое продвижение фазы по дедлайну; возвращает True, если состояние изменилось."""
        now = self.clock() if now is None else now
        changed = False
        if (
            self.phase == "Q_DISCUSS"
            and self.paused_left is None
            and self.deadline_ts
            and now >= self.deadline_ts
        ):
            self.phase = "Q_ANSWER"
            self.deadline_ts = self.deadline_ts + ANSWER_WINDOW
            changed = True
        # окно ответа держится ещё ANSWER_GRACE после дедлайна: автоотправка в браузере срабатывает
        # на дедлайне, и без запаса запрос приходит уже в Q_WAIT
        if self.phase == "Q_ANSWER" and self.deadline_ts and now >= self.deadline_ts + ANSWER_GRACE:
            self.phase = "Q_WAIT"
            self.deadline_ts = None
            changed = True
        if self.phase == "RECAP" and self.auto_step_ts and now >= self.auto_step_ts:
            changed = self.advance_recap(now) or changed
        if changed:
            self.version += 1
        return changed

    def advance_recap(self, now: float) -> bool:
        if self.step < self.recap_steps_total():
            self.step += 1
            self.auto_step_ts = (
                now + RECAP_AUTO_INTERVAL if self.step < self.recap_steps_total() else None
            )
            return True
        self.auto_step_ts = None
        return False

    # ---------- игроки ----------
    def join(self, db: Database, login: str) -> Player:
        login = (login or "").strip().lower()
        if not LOGIN_RE.match(login) or len(login) > 40:
            raise RuleError("логин: латинские буквы, цифры, точка, дефис, подчёркивание")
        p = self.player(login)
        if p is not None:
            return p
        p = Player(login, status="active" if self.has_questions(login) else "pending")
        self.players.append(p)
        db.upsert_player(self.event["id"], login, status=p.status)
        self.save(db)
        return p


# ---------- команды ----------
def _team_exists(g: Game, idx: int) -> None:
    if idx not in g.teams:
        raise RuleError("нет такой команды")


def host_command(db: Database, g: Game, cmd: str, args: dict, now: float | None = None) -> None:
    """Команда ведущего: проверка фазы, изменение, сохранение с ростом версии."""
    now = g.clock() if now is None else now
    handler = _HOST.get(cmd)
    if handler is None:
        raise RuleError(f"неизвестная команда: {cmd}")
    if g.event.get("access_mode") == "accounts" and cmd in (
        "add_player",
        "approve_player",
        "reject_player",
    ):
        raise RuleError("в этом режиме игроков добавляет администратор")
    allowed = _HOST_PHASES.get(cmd)
    if allowed is not None and g.phase not in allowed:
        raise RuleError(f"«{cmd}» недопустимо в фазе {g.phase}")
    handler(db, g, args, now)
    g.save(db)  # версия монотонна: растёт и на сбросе (клиент со старым v не получит 304)


def _int(args: dict, key: str) -> int:
    try:
        return int(args[key])
    except (KeyError, TypeError, ValueError) as e:
        raise RuleError(f"параметр {key} обязателен") from e


def _login(args: dict, key: str = "login") -> str:
    v = args.get(key)
    return v.strip().lower() if isinstance(v, str) else ""


def _require_active(g: Game, login: str) -> Player:
    p = g.player(login)
    if p is None or p.status != "active":
        raise RuleError("игрок не найден или не подтверждён")
    return p


# --- SETUP ---
def _set_team_name(db: Database, g: Game, args: dict, now: float) -> None:
    idx = _int(args, "team")
    if idx not in (1, TEAM_COUNT):
        raise RuleError("номер команды: 1 или 2")
    name = (args.get("name") or "").strip()[:MAX_TEAM_NAME]
    if not name:
        raise RuleError("введите название команды")
    g.teams[idx] = name
    db.set_team(g.event["id"], idx, name)


def _assign_team(db: Database, g: Game, args: dict, now: float) -> None:
    p = _require_active(g, _login(args))
    team = args.get("team")
    team = int(team) if team not in (None, "") else None
    if team is not None:
        _team_exists(g, team)
    p.team = team
    if team is None:
        p.is_captain = False
    db.upsert_player(g.event["id"], p.login, p.team, p.is_captain, p.status)


def _set_captain(db: Database, g: Game, args: dict, now: float) -> None:
    p = _require_active(g, _login(args))
    if p.team is None:
        raise RuleError("сначала распределите игрока по команде")
    if args.get("captain", "1") in ("0", "false", "no", ""):
        p.is_captain = False
    else:
        for other in g.players:
            if other.team == p.team and other.is_captain and other.login != p.login:
                other.is_captain = False  # капитан в команде один
                db.upsert_player(g.event["id"], other.login, other.team, False, other.status)
        p.is_captain = True
    db.upsert_player(g.event["id"], p.login, p.team, p.is_captain, p.status)


def _draw_teams(db: Database, g: Game, args: dict, now: float) -> None:
    import random

    players = list(g.active_players())
    random.SystemRandom().shuffle(players)
    for idx in (1, 2):
        if idx not in g.teams:
            g.teams[idx] = f"Команда {idx}"
            db.set_team(g.event["id"], idx, g.teams[idx])
    half = (len(players) + 1) // 2
    for i, p in enumerate(players):
        p.team = 1 if i < half else 2
        p.is_captain = False
        db.upsert_player(g.event["id"], p.login, p.team, False, p.status)


def _approve_player(db: Database, g: Game, args: dict, now: float) -> None:
    p = g.player(_login(args))
    if p is None or p.status != "pending":
        raise RuleError("игрок не ожидает подтверждения")
    p.status = "active"
    db.upsert_player(g.event["id"], p.login, p.team, p.is_captain, "active")


def _reject_player(db: Database, g: Game, args: dict, now: float) -> None:
    p = g.player(_login(args))
    if p is None or p.status != "pending":
        raise RuleError("игрок не ожидает подтверждения")
    g.players.remove(p)
    db.delete_player(g.event["id"], p.login)


def _add_player(db: Database, g: Game, args: dict, now: float) -> None:
    g.join(db, _login(args))


def _start_game(db: Database, g: Game, args: dict, now: float) -> None:
    if set(g.teams) != {1, 2} or any(not n.strip() for n in g.teams.values()):
        raise RuleError("нужны две команды с названиями")
    for idx in (1, 2):
        if g.captain_of(idx) is None:
            raise RuleError(f"в команде {idx} нет капитана")
        if not g.team_players(idx):
            raise RuleError(f"в команде {idx} нет игроков")
    if any(p.team not in (1, 2) for p in g.active_players()):
        raise RuleError("есть игроки без команды")
    if g.rounds_total() < 1:
        raise RuleError("вопросы не загружены")
    if g.pending_players():
        raise RuleError("есть неподтверждённые игроки")
    g.phase, g.round, g.pos, g.step = "READY", 1, None, 0
    g.deadline_ts = g.paused_left = g.auto_step_ts = None


def _hide_qr(db: Database, g: Game, args: dict, now: float) -> None:
    g.host_qr_visible = False


def _regen_slug(db: Database, g: Game, args: dict, now: float) -> None:
    from .service import regen_host_slug

    g.event["host_slug"] = regen_host_slug(db, g.event["id"])


def _reset(db: Database, g: Game, args: dict, now: float) -> None:
    g.reset(db)


# --- раунд ---
def _start_round(db: Database, g: Game, args: dict, now: float) -> None:
    if not g.round_questions():
        raise RuleError("в раунде нет вопросов")
    g.pos = 1
    g.phase = "Q_DISCUSS"
    g.paused_left = None
    g.deadline_ts = now + g.round_questions()[0].time_sec
    if g.round == 1:
        g.host_qr_visible = False  # QR ведущего скрывается при старте первого раунда


def _pause(db: Database, g: Game, args: dict, now: float) -> None:
    if g.paused_left is not None or g.deadline_ts is None:
        raise RuleError("таймер не запущен")
    g.paused_left = max(0.0, g.deadline_ts - now)
    g.deadline_ts = None


def _resume(db: Database, g: Game, args: dict, now: float) -> None:
    if g.paused_left is None:
        raise RuleError("пауза не установлена")
    g.deadline_ts = now + g.paused_left
    g.paused_left = None


def _adjust(db: Database, g: Game, args: dict, now: float) -> None:
    try:
        delta = float(args.get("delta", 0))
    except (TypeError, ValueError) as e:
        raise RuleError("delta должно быть числом") from e
    if not -300 <= delta <= 300:
        raise RuleError("delta должно быть в пределах ±300")
    if g.paused_left is not None:
        g.paused_left = max(0.0, g.paused_left + delta)
    elif g.deadline_ts is not None:
        g.deadline_ts = max(now, g.deadline_ts + delta)
    else:
        raise RuleError("таймер не запущен")


def _skip_question(db: Database, g: Game, args: dict, now: float) -> None:
    g.phase, g.deadline_ts, g.paused_left = "Q_WAIT", None, None


def _next(db: Database, g: Game, args: dict, now: float) -> None:
    qs = g.round_questions()
    if g.pos is not None and g.pos < len(qs):
        g.pos += 1
        g.phase = "Q_DISCUSS"
        g.deadline_ts = now + qs[g.pos - 1].time_sec
    else:
        g.phase, g.deadline_ts = "MOLE", None


def _to_review(db: Database, g: Game, args: dict, now: float) -> None:
    g.phase, g.step = "REVIEW", 0  # не ответившие считаются пропустившими


# --- проверка и счёт ---
def _mark(db: Database, g: Game, args: dict, now: float) -> None:
    q = g.review_question()
    team = _int(args, "team")
    _team_exists(g, team)
    if q is None:
        raise RuleError("нет текущего вопроса")
    correct = str(args.get("correct", "1")).lower() not in ("0", "false", "no", "")
    g.marks[(q.id, team)] = correct
    db.set_mark(g.event["id"], q.id, team, correct)


def _review_next(db: Database, g: Game, args: dict, now: float) -> None:
    if g.step < len(g.round_questions()) - 1:
        g.step += 1
    else:
        g.phase = "SCORES"


def _review_prev(db: Database, g: Game, args: dict, now: float) -> None:
    if g.step <= 0:
        raise RuleError("это первый вопрос раунда")
    g.step -= 1


def _next_round(db: Database, g: Game, args: dict, now: float) -> None:
    if g.round is not None and g.round < g.rounds_total():  # SCORES — раунд всегда задан
        g.round += 1
        g.pos, g.step, g.phase = None, 0, "READY"
    else:
        g.phase, g.step, g.auto_step_ts = "RECAP", 0, None


def _reopen_round(db: Database, g: Game, args: dict, now: float) -> None:
    g.phase, g.step = "REVIEW", 0


def _recap_next(db: Database, g: Game, args: dict, now: float) -> None:
    g.auto_step_ts = None
    if g.step < g.recap_steps_total():
        g.step += 1
    else:
        g.phase = "TOTALS"


def _recap_auto(db: Database, g: Game, args: dict, now: float) -> None:
    on = str(args.get("on", "1")).lower() not in ("0", "false", "no", "")
    if on and g.step >= g.recap_steps_total():
        raise RuleError("разбор уже завершён")
    g.auto_step_ts = now + RECAP_AUTO_INTERVAL if on else None


_HOST_PHASES: dict[str, set[str] | None] = {
    "set_team_name": {"SETUP"},
    "assign_team": None,
    "set_captain": None,
    "draw_teams": {"SETUP"},
    "approve_player": None,
    "reject_player": None,
    "add_player": None,
    "start_game": {"SETUP"},
    "hide_qr": None,
    "regen_slug": None,
    "reset": None,
    "start_round": {"READY"},
    "pause": {"Q_DISCUSS"},
    "resume": {"Q_DISCUSS"},
    "adjust": {"Q_DISCUSS"},
    "skip_question": {"Q_DISCUSS", "Q_ANSWER"},
    "next": {"Q_WAIT"},
    "to_review": {"MOLE"},
    "mark": {"REVIEW"},
    "review_next": {"REVIEW"},
    "review_prev": {"REVIEW"},
    "next_round": {"SCORES"},
    "reopen_round": {"SCORES"},
    "recap_next": {"RECAP"},
    "recap_auto": {"RECAP"},
}
_HOST: dict[str, Callable[[Database, Game, dict, float], None]] = {
    "set_team_name": _set_team_name,
    "assign_team": _assign_team,
    "set_captain": _set_captain,
    "draw_teams": _draw_teams,
    "approve_player": _approve_player,
    "reject_player": _reject_player,
    "add_player": _add_player,
    "start_game": _start_game,
    "hide_qr": _hide_qr,
    "regen_slug": _regen_slug,
    "reset": _reset,
    "start_round": _start_round,
    "pause": _pause,
    "resume": _resume,
    "adjust": _adjust,
    "skip_question": _skip_question,
    "next": _next,
    "to_review": _to_review,
    "mark": _mark,
    "review_next": _review_next,
    "review_prev": _review_prev,
    "next_round": _next_round,
    "reopen_round": _reopen_round,
    "recap_next": _recap_next,
    "recap_auto": _recap_auto,
}


# ---------- команды игроков ----------
def submit_answer(db: Database, g: Game, login: str, text: str, now: float | None = None) -> None:
    """Ответ капитана: в Q_DISCUSS и Q_ANSWER, не позже deadline_ts + 2 с. Версию не меняет."""
    now = g.clock() if now is None else now
    p = g.player(login)
    if p is None or p.status != "active" or not p.is_captain or p.team is None:
        raise RuleError("ответ сдаёт капитан команды")
    if g.phase not in ("Q_DISCUSS", "Q_ANSWER"):
        raise RuleError("сейчас нельзя сдать ответ")
    limit = (g.deadline_ts or now) + ANSWER_GRACE
    if g.paused_left is None and g.deadline_ts is not None and now > limit:
        raise RuleError("время на ответ истекло")
    text = (text or "").strip()[:MAX_ANSWER_LEN]
    if not text:
        raise RuleError("пустой ответ")
    q = g.current_question()
    if q is None:
        raise RuleError("нет текущего вопроса")
    g.answers[(q.id, p.team)] = text
    db.set_answer(g.event["id"], q.id, p.team, text)
    g.save(db, bump=False)


def accuse(db: Database, g: Game, login: str, question_num: int, suspect: str) -> None:
    p = g.player(login)
    if p is None or p.status != "active" or p.team is None:
        raise RuleError("вы не в игре")
    if g.phase != "MOLE":
        raise RuleError("выбор крота закрыт")
    if g.accused_this_round(login):
        raise RuleError("жетон этого раунда уже использован")
    if g.skipped_this_round(login):
        raise RuleError("вы уже пропустили")
    s = g.player((suspect or "").strip().lower())
    if s is None or s.status != "active":
        raise RuleError("подозреваемый не найден")
    if s.login == login:
        raise RuleError("нельзя обвинить себя")
    if s.team != p.team:
        raise RuleError("подозреваемый должен быть из вашей команды")
    if not g.has_questions(s.login):
        raise RuleError("этот игрок не писал вопросы")
    rnd = g.round
    if rnd is None:  # MOLE всегда внутри раунда
        raise RuleError("выбор крота закрыт")
    q = g.data.by_num(question_num)
    if q is None or q.round != rnd:
        raise RuleError("вопрос не из этого раунда")
    g.accusations.append(Accusation(rnd, login, q.id, s.login))
    db.add_accusation(g.event["id"], rnd, login, q.id, s.login)
    g.save(db)


def skip(db: Database, g: Game, login: str) -> None:
    p = g.player(login)
    if p is None or p.status != "active" or p.team is None:
        raise RuleError("вы не в игре")
    if g.phase != "MOLE":
        raise RuleError("выбор крота закрыт")
    if g.accused_this_round(login):
        raise RuleError("вы уже обвинили в этом раунде")
    if g.skipped_this_round(login):
        raise RuleError("вы уже пропустили")
    rnd = g.round
    if rnd is None:  # MOLE всегда внутри раунда
        raise RuleError("выбор крота закрыт")
    g.skips.add((rnd, login))
    db.add_skip(g.event["id"], rnd, login)
    g.save(db)
