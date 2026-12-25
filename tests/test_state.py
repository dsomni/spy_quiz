"""Автомат состояний: переходы, таймеры (с подменой часов), пауза, жетоны, проверки капитана."""

import pytest

from app.db import Database
from app.models import Player, RuleError
from app.state import HOST_COMMANDS, GameState, Phase
from tests.conftest import Clock, FakeTimer, build_game, finish_window, play_round, review_round


def first_question(st: GameState) -> None:
    st.host("start_game")
    st.host("start_question")


def test_start_game_requires_teams_captains_and_names(game_factory):
    st = game_factory()
    st.teams = []
    with pytest.raises(RuleError, match="две команды"):
        st.host("start_game")
    st = game_factory()
    st.teams[0].name = "  "
    with pytest.raises(RuleError, match="названия"):
        st.host("start_game")
    st = game_factory()
    st.teams[1].captain_id = None
    with pytest.raises(RuleError, match="капитан"):
        st.host("start_game")
    st = game_factory()
    st.teams[0].captain_id = 2  # капитан из чужой команды
    with pytest.raises(RuleError, match="своей команде"):
        st.host("start_game")
    st = game_factory()
    st.players.append(Player(id=5, event_id="t", login="u5", team_id=None, status="active"))
    with pytest.raises(RuleError, match="без команды"):
        st.host("start_game")
    st = game_factory()
    st.questions = []
    with pytest.raises(RuleError, match="не импортированы"):
        st.host("start_game")


def test_start_game_ok_and_hides_host_qr(game_factory):
    st = game_factory()
    first_question(st)
    assert st.phase is Phase.Q_DISCUSS
    assert st.round == 1 and st.pos == 1 and st.status == "live"
    assert st.deadline_ts == st.clock() + 60
    assert st.current_question().id == "u1-1"


@pytest.mark.parametrize(
    "phase,cmd",
    [
        ("SETUP", "start_question"),
        ("ROUND_INTRO", "next"),
        ("Q_DISCUSS", "next"),
        ("Q_DISCUSS", "start_question"),
        ("Q_ANSWER", "next"),  # окно ответа закрывается только таймером
        ("Q_DONE", "review_next"),
        ("ROUND_END", "start_question"),
        ("MOLE_VOTE", "start_review"),
        ("REVIEW", "next_round"),
        ("ROUND_SCORES", "mark"),  # отметки — только через «открыть раунд заново»
        ("ROUND_SCORES", "review_next"),
        ("FINAL_RECAP", "next_round"),
        ("FINAL_WINNER", "final_next"),
        ("FINAL_WINNER", "final_auto"),
    ],
)
def test_disallowed_commands(game_factory, phase, cmd):
    st = game_factory()
    st.phase = Phase(phase)
    with pytest.raises(RuleError, match="недопустимо"):
        st.host(cmd, {"team_id": 1, "correct": True})
    with pytest.raises(RuleError, match="неизвестная"):
        st.host("blow_up_the_game")


def test_timer_pause_adjust_skip(game_factory):
    st = game_factory()
    clock: Clock = st.clock
    t0 = clock()
    first_question(st)
    assert st.deadline_ts == t0 + 60

    def pause_resume():
        st.host("pause")
        with pytest.raises(RuleError, match="не запущен"):
            st.host("pause")
        st.host("adjust_timer", {"delta": -30})
        st.host("resume")
        with pytest.raises(RuleError, match="пауза не установлена"):
            st.host("resume")
        st.host("adjust_timer", {"delta": 30})
        with pytest.raises(RuleError):
            st.host("adjust_timer", {"delta": 999})

    pause_resume()
    assert st.paused_left is None
    assert st.deadline_ts == clock() + 60  # 60 - 30 + 30
    assert not st.advance_if_due(clock() + 59)
    assert st.phase is Phase.Q_DISCUSS

    st.host("skip_question")  # обсуждение пропущено — открыто окно ответа
    assert st.phase is Phase.Q_ANSWER and st.deadline_ts == clock() + 10
    assert not st.advance_if_due(clock() + 9)
    assert st.advance_if_due(clock() + 10)
    assert st.phase is Phase.Q_DONE and st.deadline_ts is None

    st.host("next")
    assert st.phase is Phase.Q_DISCUSS and st.pos == 2
    with pytest.raises(RuleError, match="недопустимо"):
        st.host("next")


def test_draft_becomes_answer_and_captain_only(game_factory):
    st = game_factory()
    first_question(st)

    def scenario():
        with pytest.raises(RuleError, match="капитан"):
            st.submit_answer(3, "не капитан")
        with pytest.raises(RuleError, match="пустой"):
            st.submit_answer(1, "   ")
        st.submit_answer(1, "черновик-1")  # Q_DISCUSS: сохраняется черновик
        st.host("skip_question")
        with pytest.raises(RuleError, match="капитан"):
            st.submit_answer(4, "x")
        st.submit_answer(1, "ответ-1")  # Q_ANSWER: перезапись и отправка
        finish_window(st)

    scenario()
    assert st.phase is Phase.Q_DONE
    a1 = st.answers[("u1-1", 1)]
    assert a1.text == "ответ-1" and a1.submitted_at is not None
    assert ("u1-1", 2) not in st.answers  # у команды 2 ответа нет вовсе

    st = game_factory()  # черновик второй команды забирается как ответ, если не отправлен

    def scenario2():
        first_question(st)
        st.submit_answer(2, "черновик-2")
        finish_window(st)

    scenario2()
    a2 = st.answers[("u1-1", 2)]
    assert a2.text == "черновик-2" and a2.submitted_at is not None


def test_timer_transitions_by_deadline(game_factory):
    st = game_factory()
    clock: Clock = st.clock
    first_question(st)
    timer = FakeTimer.log[-1]
    assert timer.delay == 60  # спит до дедлайна обсуждения
    clock.advance(59)
    timer.fire()
    assert st.phase is Phase.Q_DISCUSS  # ещё рано
    clock.advance(1)
    timer.fire()
    assert st.phase is Phase.Q_ANSWER
    assert st.deadline_ts == clock() + 10
    answer_timer = FakeTimer.log[-1]
    assert answer_timer.delay == 10 and not answer_timer.cancelled
    answer_timer.fire()  # окно ещё открыто — ничего не происходит
    assert st.phase is Phase.Q_ANSWER
    clock.advance(10)
    answer_timer.fire()
    assert st.phase is Phase.Q_DONE and st.deadline_ts is None
    assert FakeTimer.log[-1] is answer_timer  # новых таймеров не запланировано


def test_accuse_rules_and_skip(game_factory):
    st = game_factory()
    first_question(st)
    with pytest.raises(RuleError, match="закрыт"):
        st.accuse(1, "1-1", 3)

    def to_vote():
        play_round(st)
        st.host("open_mole_vote")

    to_vote()
    assert st.phase is Phase.MOLE_VOTE
    assert st.mole_ready_set() == set()
    with pytest.raises(RuleError, match="себя"):
        st.accuse(1, "1-1", 1)
    with pytest.raises(RuleError, match="вашей команды"):
        st.accuse(1, "1-1", 2)
    with pytest.raises(RuleError, match="не из этого раунда"):
        st.accuse(1, "2-1", 3)
    st.players.append(
        Player(id=5, event_id="t", login="u5", team_id=1, has_questions=False, status="active")
    )
    with pytest.raises(RuleError, match="не писал вопросы"):
        st.accuse(1, "1-1", 5)

    def accusations():
        st.accuse(1, "1-1", 3)
        with pytest.raises(RuleError, match="уже использован"):  # второй раз в том же раунде
            st.accuse(1, "1-2", 3)
        assert (
            st.tokens_left(1) == 0 and st.tokens_left(1, 2) == 1
        )  # в новом раунде жетон снова есть
        with pytest.raises(RuleError, match="уже использован"):
            st.accuse(1, "1-3", 5)
        st.mole_done(2)  # «Пропустить, никого не обвиняю»
        with pytest.raises(RuleError, match="готовность"):
            st.accuse(2, "1-1", 4)
        assert st.tokens_left(2) == 1 and st.tokens_left(2, 2) == 1  # пропуск не влияет на жетоны
        st.accuse(3, "1-1", 1)
        st.mole_done(3)  # «Готов» после обвинения
        with pytest.raises(RuleError, match="уже использован"):
            st.accuse(3, "1-2", 1)
        st.mole_done(4)  # «Пропустить» — и с целым жетоном обвинять уже нельзя
        with pytest.raises(RuleError, match="готовность"):
            st.accuse(4, "1-1", 2)

    accusations()
    assert not st.is_mole_ready(1)  # обвинивший жмёт «Готов» отдельно
    assert st.is_mole_ready(2) and st.is_mole_ready(3) and st.is_mole_ready(4)
    assert st.mole_ready_set() == {2, 3, 4}
    st.host("close_mole_vote")  # u4 не нажал ничего — эквивалентно пропуску, без записей
    assert st.phase is Phase.REVIEW and st.review_pos == 0
    assert len(st.accusations) == 2 and st.tokens_left(4) == 1  # u4 пропустил с целым жетоном
    with pytest.raises(RuleError, match="закрыт"):
        st.accuse(4, "1-1", 2)
    with pytest.raises(RuleError, match="закрыт"):
        st.accuse(4, "1-1", 2)


def test_review_marks_lock_and_reopen(game_factory):
    st = game_factory()

    def scenario():
        st.host("start_game")
        play_round(st)
        st.host("start_review")
        st.host("mark", {"team_id": 1, "correct": True})
        st.host("mark", {"question_id": "1-2", "team_id": 2, "correct": True})
        with pytest.raises(RuleError):
            st.host("mark", {"question_id": "2-1", "team_id": 1, "correct": True})
        with pytest.raises(RuleError, match="нет такой команды"):
            st.host("mark", {"team_id": 7, "correct": True})
        with pytest.raises(RuleError, match="первый вопрос"):
            st.host("review_prev")
        for _ in range(len(st.round_questions())):
            st.host("review_next")
        assert st.phase is Phase.ROUND_SCORES and st.scores_locked_upto == 1  # последний вопрос
        with pytest.raises(RuleError, match="недопустимо"):
            st.host("mark", {"team_id": 1, "correct": False})
        st.host("reopen_round")
        assert st.phase is Phase.REVIEW and st.scores_locked_upto == 0
        st.host("mark", {"team_id": 1, "correct": False})  # правка разрешена
        assert st.marks[("u1-1", 1)] is False
        for _ in range(len(st.round_questions())):
            st.host("review_next")
        assert st.phase is Phase.ROUND_SCORES and st.scores_locked_upto == 1

    scenario()


def test_rounds_to_final_recap_and_winners(game_factory):
    st = game_factory()

    def scenario():
        first_question(st)
        play_round(st)
        review_round(st, {"1-1": {1: True, 2: False}})
        st.host("next_round")
        assert st.phase is Phase.ROUND_INTRO and st.round == 2 and st.pos == 0
        st.host("start_question")
        assert st.current_question().round == 2 and st.pos == 1
        play_round(st)
        review_round(st)
        st.host("next_round")  # последний раунд -> FINAL_RECAP
        assert st.phase is Phase.FINAL_RECAP and st.status == "live"
        assert st.recap_steps_total() == 24  # 8 вопросов × 3 подшага
        for _ in range(24):
            st.host("final_next")
        assert st.final_step == 24 and st.phase is Phase.FINAL_RECAP  # сводка
        with pytest.raises(RuleError, match="завершён"):
            st.host("final_auto", {"on": True})
        st.host("final_next")
        assert st.phase is Phase.FINAL_TOTALS
        st.host("final_next")
        assert st.phase is Phase.FINAL_WINNER and st.status == "finished"

    scenario()


def test_final_auto_scroll(game_factory):
    st = game_factory()
    clock: Clock = st.clock
    st.phase = Phase.FINAL_RECAP
    st.host("final_auto", {"on": True})
    assert st.final_auto and st.deadline_ts == clock() + 5
    clock.advance(5)
    assert st.advance_if_due() and st.final_step == 1 and st.final_step < st.recap_steps_total()
    assert st.deadline_ts == clock() + 5  # автопрокрутка продолжается
    st.host("final_auto", {"on": False})
    assert not st.final_auto and st.deadline_ts is None
    st.final_step = st.recap_steps_total() - 1
    st.host("final_auto")
    clock.advance(5)
    assert st.advance_if_due() and st.final_step == st.recap_steps_total()
    assert not st.final_auto and st.deadline_ts is None  # на сводке останавливается


def test_host_qr_hide_and_regen(tmp_path):
    db = Database(tmp_path / "chgk.sqlite")
    db.create_event("t", "Тест")
    st = build_game()
    st.db = db
    st.reload()
    assert len(st.host_token) >= 32 and not st.host_qr_hidden
    old = st.host_token

    def scenario():
        st.host("hide_host_qr")
        st.host("regen_host_token")

    scenario()
    assert st.host_qr_hidden is False  # новый QR снова показывается на ТВ
    assert st.host_token != old and len(st.host_token) >= 32
    assert db.get_event("t").host_token == st.host_token
    ended = []
    st.on_host_sessions_end = lambda: ended.append(True)
    st.host("end_host_sessions")
    assert ended == [True]


def test_persist_and_reload(tmp_path):
    db = Database(tmp_path / "chgk.sqlite")
    db.create_event("t", "Тест")
    db.update_event("t", status="live", settings={"rounds": 2})
    st = build_game()
    st.db = db
    first_question(st)
    assert db.load_state("t")["phase"] == "Q_DISCUSS"
    assert db.load_state("t")["version"] == 2
    st.clock.advance(500)  # сервер «перезапустили» посреди вопроса, дедлайн прошёл
    loaded = GameState.load(db, "t")
    assert loaded.phase is Phase.Q_DISCUSS and loaded.pos == 1
    assert loaded.deadline_ts == st.deadline_ts
    now = loaded.clock()
    assert loaded.advance_if_due(now) and loaded.phase is Phase.Q_ANSWER
    assert loaded.deadline_ts == now + 10  # игроки получают своё окно ответа
    assert HOST_COMMANDS["Q_ANSWER"] == set()
