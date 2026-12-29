import pytest

from app.scoring import Accusation, Player, Question, author_points, compute_scores

TEAMS = [1, 2]
PLAYERS = [Player(1, 1), Player(2, 1), Player(3, 2), Player(4, 2), Player(5, 2)]


@pytest.mark.parametrize(
    "own,enemy,exp", [(True, False, -1), (True, True, -1), (False, True, 2), (False, False, 0)]
)
def test_author_points(own, enemy, exp):
    assert author_points(own, enemy) == exp


def test_basic_round():
    qs = [Question("q1", 1, 1), Question("q2", 3, 1)]
    marks = {("q1", 1): False, ("q1", 2): True, ("q2", 1): True, ("q2", 2): True}
    s = compute_scores(PLAYERS, qs, marks, [], TEAMS)
    assert s.team_total == {1: 1, 2: 2}
    assert s.personal[1] == 2 and s.personal[3] == -1
    assert s.team_by_round[1] == {1: 1, 2: 2}
    assert s.total[1] == 1 + 2 and s.total[2] == 1 and s.total[3] == 2 - 1


def test_unmarked_question_ignored():
    qs = [Question("q1", 1, 1)]
    s = compute_scores(PLAYERS, qs, {("q1", 1): True}, [], TEAMS)
    assert s.team_total == {1: 0, 2: 0} and s.personal[1] == 0


def test_late_joiner_has_no_questions():
    qs = [Question("q1", None, 1)]
    marks = {("q1", 1): True, ("q1", 2): False}
    s = compute_scores(PLAYERS, qs, marks, [], TEAMS)
    assert s.team_total == {1: 1, 2: 0} and all(v == 0 for v in s.personal.values())


def test_accusations():
    qs = [Question("q1", 1, 1)]
    marks = {("q1", 1): False, ("q1", 2): False}
    acc = [Accusation(1, "q1", 2, 1), Accusation(1, "q1", 2, 2)]
    s = compute_scores(PLAYERS, qs, marks, acc, TEAMS)
    assert s.accusation[2] == 3 - 1 and s.accusation[1] == -2
    assert s.total[1] == -2 and s.total[2] == 2


def test_accusation_points_v21():
    """Верное обвинение: +3 обвинителю и −2 автору; неверное: −1; пропуск (нет записи) — 0."""
    qs = [Question("q1", 1, 1), Question("q2", 2, 1)]
    marks = {("q1", 1): False, ("q1", 2): False, ("q2", 1): False, ("q2", 2): False}
    acc = [Accusation(1, "q1", 3, 1), Accusation(1, "q1", 4, 2)]  # u3 прав (автор 1), u4 ошибся
    s = compute_scores(PLAYERS, qs, marks, acc, TEAMS)
    assert s.accusation == {1: -2, 2: 0, 3: 3, 4: -1, 5: 0}
    assert s.total[3] == 3 and s.total[1] == -2 and s.total[5] == 0


def test_question_points_components_and_invariant():
    from app.scoring import question_points

    qs = [Question("q1", 1, 1), Question("q2", 3, 1)]
    marks = {("q1", 1): False, ("q1", 2): True, ("q2", 1): True, ("q2", 2): True}
    acc = [Accusation(1, "q1", 2, 1)]
    s = compute_scores(PLAYERS, qs, marks, acc, TEAMS)
    p1 = question_points(PLAYERS, qs, marks, acc, qs[0])
    # q1: команда 2 ответила -> +1 игрокам 3,4,5; автор 1 не ответил, соперник ответил -> +2;
    # u2 верно обвинил автора 1: +3 u2, -2 u1
    assert p1 == {1: 0, 2: 3, 3: 1, 4: 1, 5: 1}
    sums: dict[int, float] = {p.id: 0 for p in PLAYERS}
    for q in qs:
        for pid, points in question_points(PLAYERS, qs, marks, acc, q).items():
            sums[pid] += points
    assert sums == s.total
