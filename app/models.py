"""Структуры данных, повторяющие таблицы SQLite (раздел 4 ТЗ)."""

from dataclasses import dataclass, field

from .sanitize import text_of


class RuleError(Exception):
    """Нарушение правил игры/переходов: сообщение показывается ведущему или игроку."""


@dataclass
class Event:
    id: str
    name: str
    status: str = "draft"  # draft | ready | live | finished
    is_mock: bool = False
    created_at: str = ""
    settings: dict = field(default_factory=dict)  # seed, rounds, warnings
    host_token: str = ""  # токен QR ведущего (постоянный, до перевыпуска)
    host_qr_hidden: bool = False


@dataclass
class Team:
    id: int
    event_id: str
    name: str = ""
    captain_id: int | None = None


@dataclass
class Player:
    id: int
    event_id: str
    login: str
    team_id: int | None = None
    has_questions: bool = True
    status: str = "pending"  # pending | active
    session_token: str | None = None


@dataclass
class Question:
    """Вопрос, привязанный к мероприятию: раунд/позиция и автор (id игрока)."""

    id: str
    author_id: int
    round: int
    pos: int
    idx: int
    question_html: str
    answer_html: str
    accepted_html: str = ""
    comment_html: str = ""
    question_image: str | None = None
    answer_image: str | None = None
    time_sec: int = 60

    @property
    def label(self) -> str:
        """Нейтральное описание для списков: «№3. Первые слова вопроса» (без автора)."""
        head = text_of(self.question_html) or f"Вопрос {self.pos}"
        if len(head) > 48:
            head = head[:48].rstrip() + "…"
        return f"№{self.pos}. {head}"


@dataclass
class Answer:
    question_id: str
    team_id: int
    text: str
    submitted_at: float | None  # None = черновик капитана, ещё не отправленный


@dataclass
class Accusation:
    round: int
    question_id: str
    accuser_id: int
    suspect_id: int


@dataclass
class Claim:
    id: int
    player_id: int
    token: str
    status: str = "pending"  # pending | approved | rejected
    created_at: float = 0.0
