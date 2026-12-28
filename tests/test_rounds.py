"""Формирование раундов по min_round_size: все вопросы используются, порядок детерминирован."""

import random
from dataclasses import replace

from app.loader import Question
from app.service import build_rounds


def question(author: str, index: int) -> Question:
    return Question(
        id=f"{author}-{index}",
        author=author,
        index=index,
        question_html="<p>вопрос</p>",
        answer_html="<p>ответ</p>",
    )


def questions(counts: dict[str, int]) -> list[Question]:
    return [question(author, i) for author, n in counts.items() for i in range(1, n + 1)]


def old_rounds(items: list[Question], seed: int) -> list[list[str]]:
    """Прежний алгоритм: раунд k = k-е вопросы всех авторов; для сравнения на равных автора."""
    by_author: dict[str, list[Question]] = {}
    for q in items:
        by_author.setdefault(q.author, []).append(q)
    for lst in by_author.values():
        lst.sort(key=lambda q: q.index)
    n = min(len(lst) for lst in by_author.values())
    rng = random.Random(seed)
    rounds = []
    for k in range(1, n + 1):
        kth = [lst[k - 1] for lst in by_author.values() if len(lst) >= k]
        rng.shuffle(kth)
        rounds.append([q.id for q in kth])
    return rounds


def test_uneven_authors_are_grouped_to_min_round_size():
    items = questions({"alice": 5, "bob": 5, "carol": 5, "dave": 3})
    rounds = build_rounds([replace(q) for q in items], seed=7, min_round_size=4)
    assert [len(r) for r in rounds] == [4, 4, 4, 6]
    assert sum(len(r) for r in rounds) == len(items)
    flat = [q for rnd in rounds for q in rnd]
    assert [q.num for q in flat] == list(range(1, len(items) + 1))
    assert [q.round for q in flat] == [1] * 4 + [2] * 4 + [3] * 4 + [4] * 6
    for rnd in rounds:
        assert [q.pos for q in rnd] == list(range(1, len(rnd) + 1))


def test_min_round_size_is_capped_by_author_count():
    items = questions({"alice": 2, "bob": 2})
    rounds = build_rounds([replace(q) for q in items], seed=1, min_round_size=4)
    assert [len(r) for r in rounds] == [2, 2]


def test_too_few_questions_form_one_round():
    items = questions({"alice": 1, "bob": 1})
    rounds = build_rounds([replace(q) for q in items], seed=1, min_round_size=4)
    assert [len(r) for r in rounds] == [2]


def test_equal_authors_match_legacy_order_and_seed():
    items = questions({"alice": 2, "bob": 2, "carol": 2, "dave": 2})
    for seed in (1, 7, 2027):
        rounds = build_rounds([replace(q) for q in items], seed=seed, min_round_size=4)
        assert [[q.id for q in rnd] for rnd in rounds] == old_rounds(items, seed)


def test_build_rounds_is_deterministic():
    items = questions({"alice": 5, "bob": 5, "carol": 5, "dave": 3})
    first = build_rounds([replace(q) for q in items], seed=99, min_round_size=4)
    second = build_rounds([replace(q) for q in items], seed=99, min_round_size=4)
    assert [[q.id for q in rnd] for rnd in first] == [[q.id for q in rnd] for rnd in second]
