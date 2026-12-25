"""Подсчёт очков. Чистые функции, без доступа к БД: всё считается из входных данных."""

from collections import defaultdict
from dataclasses import dataclass, field

CORRECT_ACCUSATION_ACCUSER = 3
CORRECT_ACCUSATION_AUTHOR = -2
WRONG_ACCUSATION_ACCUSER = -1


@dataclass(frozen=True)
class Player:
    id: int
    team_id: int


@dataclass(frozen=True)
class Question:
    id: str
    author_id: int | None
    round: int


@dataclass(frozen=True)
class Accusation:
    round: int
    question_id: str
    accuser_id: int
    suspect_id: int


@dataclass
class Scores:
    team_by_round: dict[int, dict[int, int]] = field(default_factory=dict)
    team_total: dict[int, int] = field(default_factory=dict)
    personal: dict[int, float] = field(default_factory=dict)
    accusation: dict[int, float] = field(default_factory=dict)
    total: dict[int, float] = field(default_factory=dict)


def author_points(own_correct: bool, enemy_correct: bool) -> int:
    """Личные очки автора за вопрос."""
    if own_correct:
        return -1
    return 2 if enemy_correct else 0


def compute_scores(players, questions, marks, accusations, teams) -> Scores:
    """marks: {(question_id, team_id): bool}. Вопрос учитывается, если отмечены обе команды."""
    team_of = {p.id: p.team_id for p in players}
    s = Scores()
    s.team_total = {t: 0 for t in teams}
    s.personal = {p.id: 0 for p in players}
    s.accusation = {p.id: 0 for p in players}
    by_round = defaultdict(lambda: {t: 0 for t in teams})
    author_of = {q.id: q.author_id for q in questions}
    for q in questions:
        if not all((q.id, t) in marks for t in teams):
            continue
        for t in teams:
            if marks[(q.id, t)]:
                by_round[q.round][t] += 1
                s.team_total[t] += 1
        if q.author_id is not None and q.author_id in team_of:
            own = team_of[q.author_id]
            enemy = next(t for t in teams if t != own)
            s.personal[q.author_id] += author_points(marks[(q.id, own)], marks[(q.id, enemy)])
    for a in accusations:
        if a.question_id not in author_of:
            continue
        if author_of[a.question_id] == a.suspect_id:
            s.accusation[a.accuser_id] += CORRECT_ACCUSATION_ACCUSER
            s.accusation[a.suspect_id] += CORRECT_ACCUSATION_AUTHOR
        else:
            s.accusation[a.accuser_id] += WRONG_ACCUSATION_ACCUSER
    s.team_by_round = dict(by_round)
    for p in players:
        s.total[p.id] = s.team_total[p.team_id] + s.personal[p.id] + s.accusation[p.id]
    return s
