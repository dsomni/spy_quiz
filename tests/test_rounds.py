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


def _questions(authors: dict[str, int]):
    from app.loader import Question

    out = []
    for author, n in authors.items():
        for i in range(1, n + 1):
            out.append(
                Question(
                    f"{author}-{i}",
                    author,
                    i,
                    question_html=f"<p>Q {author} {i}</p>",
                    answer_html="<p>A</p>",
                )
            )
    return out


def test_build_rounds_by_order_regression_and_shuffle():
    from app.service import build_rounds

    qs = _questions({"a": 5, "b": 5, "c": 5, "d": 3})
    # by_order — как до изменений: k-й вопрос каждого автора в k-й естественной группе,
    # группы 4,4,4,6 при min_round_size=4 (пример из README)
    rounds = build_rounds(qs, 7, 4, "by_order")
    assert [len(r) for r in rounds] == [4, 4, 4, 6]
    assert sorted((q.author, q.index) for r in rounds for q in r) == sorted(
        (q.author, q.index) for q in qs
    )
    # у автора максимум один вопрос в естественной группе (последний раунд — склейка остатка,
    # там автор может встретиться дважды); номера round/pos/num сквозные
    for r in rounds[:-1]:
        assert len({q.author for q in r}) == len(r)
    nums = [q.num for r in rounds for q in r]
    assert nums == list(range(1, len(qs) + 1))
    assert [q.round for r in rounds for q in r] == sorted(q.round for r in rounds for q in r)
    # shuffle: размеры те же, множество то же, один вопрос автора на раунд
    sh = build_rounds(qs, 7, 4, "shuffle")
    assert [len(r) for r in sh] == [len(r) for r in rounds]
    assert sorted((q.author, q.index) for r in sh for q in r) == sorted(
        (q.author, q.index) for q in qs
    )
    for r in sh[:-1]:
        assert len({q.author for q in r}) == len(r)
    # детерминирован для того же seed, отличается при другом
    assert [(q.author, q.index) for r in build_rounds(qs, 7, 4, "shuffle") for q in r] == [
        (q.author, q.index) for r in sh for q in r
    ]
    other = build_rounds(qs, 8, 4, "shuffle")
    assert [(q.author, q.index) for r in other for q in r] != [
        (q.author, q.index) for r in sh for q in r
    ]
    # порядок вопросов автора внутри раундов перемешивается: не совпадает с by_order
    assert [(q.author, q.index) for r in sh for q in r] != [
        (q.author, q.index) for r in rounds for q in r
    ]


def test_event_data_cache_key_includes_round_mode(tmp_path, monkeypatch):
    import json

    from app import service

    folder = tmp_path / "events" / "ev"
    folder.mkdir(parents=True)
    questions = []
    for author in ("a", "b"):
        for i in range(1, 4):
            questions.append(
                {
                    "id": f"{author}-{i}",
                    "author": author,
                    "index": i,
                    "question_html": f"<p>{author}{i}</p>",
                    "answer_html": "<p>A</p>",
                    "time_sec": 60,
                }
            )
    (folder / "questions.json").write_text(
        json.dumps({"event": "ev", "authors": ["a", "b"], "questions": questions}), encoding="utf-8"
    )
    service._clear_caches()
    ev = {"id": "ev", "name": "ev", "seed": 3, "min_round_size": 2, "round_mode": "by_order"}
    events = tmp_path / "events"
    data = service.event_data(events, ev)
    by_order = [(q.author, q.index) for q in data.questions]
    shuffled = [
        (q.author, q.index)
        for q in service.event_data(events, {**ev, "round_mode": "shuffle"}).questions
    ]
    assert by_order != shuffled  # кэш не отдал раунды другого режима
    again = [(q.author, q.index) for q in service.event_data(events, ev).questions]
    assert again == by_order
    service._clear_caches()
