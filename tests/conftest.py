"""Фабрика игровой ситуации для тестов автомата и слепков (без БД, с управляемыми часами)."""

import pytest

from app.models import Player, Question, Team
from app.state import GameState, Phase, question_ref


class FakeTimer:
    """Замена threading.Timer: запоминает задержку, callback запускается вручную."""

    log: list["FakeTimer"] = []

    def __init__(self, delay: float, callback):
        self.delay, self.callback, self.cancelled = delay, callback, False
        FakeTimer.log.append(self)

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.callback()

    @classmethod
    def factory(cls):
        def make(delay: float, callback):
            return cls(delay, callback)

        return make


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def build_game(players=("u1", "u2", "u3", "u4"), per_author=2) -> GameState:
    """4 игрока: u1+u3 против u2+u4 (капитаны u1 и u2), каждый — автор per_author вопросов.

    Тексты содержат маркеры QTEXT-/ANSWER-SECRET-/ACCEPT-SECRET-/COMMENT-SECRET-<id>.
    """

    st = GameState(event_id="t", event_name="Тест", status="live", join_url="http://x/e/t/join")
    st.clock = Clock()
    st.answer_window = 10.0
    st.timer_factory = FakeTimer.factory()  # таймеры в тестах не запускаются, а записываются
    st.teams = [Team(1, "t", "Синие", captain_id=1), Team(2, "t", "Красные", captain_id=2)]
    st.players = [
        Player(
            id=i + 1,
            event_id="t",
            login=login,
            team_id=1 if i % 2 == 0 else 2,
            has_questions=True,
            status="active",
        )
        for i, login in enumerate(players)
    ]
    st.questions = []
    for k in range(1, per_author + 1):
        for i, login in enumerate(players, start=1):
            qid = f"{login}-{k}"
            st.questions.append(
                Question(
                    id=qid,
                    author_id=i,
                    round=k,
                    pos=i,
                    idx=k,
                    question_html=f"<p>QTEXT-{qid}</p>",
                    answer_html=f"<p>ANSWER-SECRET-{qid}</p>",
                    accepted_html=f"<ul><li>ACCEPT-SECRET-{qid}</li></ul>",
                    comment_html=f"<p>COMMENT-SECRET-{qid}</p>",
                    time_sec=60,
                )
            )
    st.settings = {"rounds": per_author}
    return st


def finish_window(st: GameState) -> None:
    """Доводит текущий вопрос до Q_DONE по таймеру.

    Обсуждение пропускается, окно ответа истекает.
    """
    if st.phase is Phase.Q_DISCUSS:
        st.host("skip_question")
    st.clock.advance(11)
    with st.lock:
        assert st.advance_if_due()
    assert st.phase is Phase.Q_DONE


def play_question(st: GameState, answers: dict[int, str] | None = None) -> None:
    """Один вопрос от Q_DISCUSS/ROUND_INTRO до следующего вопроса или конца раунда."""
    if st.phase is Phase.ROUND_INTRO:
        st.host("start_question")
    st.host("skip_question")
    for team_id, text in (answers or {}).items():
        st.submit_answer(st.teams[team_id - 1].captain_id, text)
    finish_window(st)
    st.host("next")


def play_round(st: GameState, answers: dict[int, str] | None = None) -> None:
    """От ROUND_INTRO до ROUND_END, не отвечая на вопросы (если не задано answers)."""
    while st.phase is not Phase.ROUND_END:
        play_question(st, answers)


def review_round(st: GameState, marks: dict[str, dict[int, bool]] | None = None) -> None:
    """От ROUND_END через проверку всех вопросов до ROUND_SCORES; marks: ref -> {team: correct}."""
    st.host("start_review")
    for q in st.round_questions():
        verdicts = (marks or {}).get(question_ref(q), {1: False, 2: False})
        for team_id, correct in verdicts.items():
            st.host(
                "mark", {"question_id": question_ref(q), "team_id": team_id, "correct": correct}
            )
        st.host("review_next")
    assert st.phase is Phase.ROUND_SCORES


@pytest.fixture
def game_factory():
    return build_game
