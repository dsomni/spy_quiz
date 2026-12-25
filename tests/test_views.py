"""Слепки view_for для всех фаз и ролей.

В JSON нет авторов, эталонов и ответов до тех фаз, где они разрешены.
"""

import copy
import json

import pytest

from app.models import Player
from app.state import GameState, Phase, question_ref
from app.views import view_for
from tests.conftest import build_game, finish_window, play_question

ROLES = [
    ("tv", None),
    ("host", None),
    ("player", 1),
    ("captain", 2),
    ("player", 3),
    ("player", 4),
    ("player", 5),
]
AUTHOR_KEYS = {"author", "author_id", "author_login"}
SECRET_HTML = {"answer_html", "accepted_html", "comment_html", "answer_image"}
PEOPLE_KEYS = {"suspect_id", "suspect_login", "accuser_id", "accuser_login"}
RECAP_PHASES = (Phase.FINAL_RECAP, Phase.FINAL_TOTALS, Phase.FINAL_WINNER)
SCORE_PHASES = (Phase.ROUND_SCORES, Phase.FINAL_TOTALS, Phase.FINAL_WINNER)
MARKS = {
    "1-1": {1: True, 2: False},
    "1-2": {1: True, 2: True},
    "1-3": {1: False, 2: False},
    "1-4": {1: False, 2: True},
    "2-1": {1: True, 2: True},
    "2-2": {1: False, 2: True},
    "2-3": {1: False, 2: False},
    "2-4": {1: False, 2: False},
}


def key_paths(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from key_paths(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from key_paths(v, f"{path}[{i}]")


def walk_game() -> list[tuple[str, str, int | None, dict, GameState]]:
    """Проходит игру от лобби до победителя, собирая слепки всех ролей в каждой фазе."""
    st = build_game()
    st.host_token = "t" * 40
    st.players.append(Player(id=5, event_id="t", login="u5", team_id=None, has_questions=False))
    out: list[tuple[str, str, int | None, dict, GameState]] = []

    def snap(label):
        for role, pid in ROLES:
            out.append((label, role, pid, view_for(role, pid, st), copy.copy(st)))

    def scenario():
        snap("setup: два QR")
        st.host("hide_host_qr")
        snap("setup: QR ведущего скрыт")
        st.host("approve_player", {"player_id": 5})
        st.host("assign_team", {"player_id": 5, "team_id": 1})
        st.host("start_game")
        snap("round_intro")
        for rnd in (1, 2):
            st.host("start_question")
            st.submit_answer(1, "DRAFT-SECRET-1")
            st.submit_answer(2, "DRAFT-SECRET-2")
            snap(f"r{rnd}: обсуждение")
            st.host("skip_question")
            snap(f"r{rnd}: окно ответа")
            st.submit_answer(1, f"ответ-1-{rnd}")
            st.submit_answer(2, f"ответ-2-{rnd}")
            snap(f"r{rnd}: ответы отправлены")
            finish_window(st)
            snap(f"r{rnd}: ответы приняты")
            st.host("next")
            for _q in st.round_questions()[1:]:
                play_question(st)
            assert st.phase is Phase.ROUND_END
            snap(f"r{rnd}: конец раунда")
            st.host("open_mole_vote")
            snap(f"r{rnd}: выбор крота — начало")
            if rnd == 1:
                st.accuse(1, "1-1", 3)  # неверно (автор u1)
                st.accuse(2, "1-2", 4)  # неверно (автор u2)
            else:
                st.accuse(3, "2-1", 1)  # верно (автор u1): +3 / −2
            st.mole_done(4)  # «Пропустить»
            st.mole_done(1)
            snap(f"r{rnd}: выбор крота — после обвинений")
            st.host("close_mole_vote")
            for i, q in enumerate(st.round_questions()):
                for team_id, correct in MARKS[question_ref(q)].items():
                    st.host("mark", {"team_id": team_id, "correct": correct})
                snap(f"r{rnd}: проверка №{i + 1}")
                st.host("review_next")
            snap(f"r{rnd}: счёт раунда")
            st.host("next_round")
            snap(f"r{rnd}: следующий раунд" if rnd == 1 else "финал: разбор — начало")
        for step in range(1, st.recap_steps_total() + 1):
            st.host("final_next")
            if step in (1, 2, 3, 4, 6, st.recap_steps_total()):
                snap(f"финал: шаг {step}")
        st.host("final_next")
        snap("финал: итоги")
        st.host("final_next")
        snap("финал: победитель")

    scenario()
    return out


SNAPSHOTS = walk_game()


def test_walk_covers_all_phases():
    phases = {st.phase for *_, st in SNAPSHOTS}
    assert {p for p in Phase} <= phases


@pytest.mark.parametrize(
    "index", range(len(SNAPSHOTS)), ids=[f"{i}:{s[0]}:{s[1]}" for i, s in enumerate(SNAPSHOTS)]
)
def test_no_leaks(index):
    label, role, pid, view, st = SNAPSHOTS[index]
    text = json.dumps(view, ensure_ascii=False)
    phase = st.phase
    for path in key_paths(view):
        key = path.rsplit(".", 1)[-1].split("[", 1)[0]
        if key in AUTHOR_KEYS:
            assert phase in RECAP_PHASES and path.startswith("final.items"), (label, role, path)
        if key in SECRET_HTML:
            assert (phase is Phase.REVIEW and path.startswith("review")) or (
                phase in RECAP_PHASES and path.startswith("final.items")
            ), (label, role, path)
        if key == "answer":
            assert phase is Phase.REVIEW and path.startswith("review.teams"), (label, role, path)
        if key == "personal":
            assert phase in (Phase.FINAL_TOTALS, Phase.FINAL_WINNER) and path.startswith(
                "final.rows"
            )
        if key == "session_token":
            pytest.fail(f"session token leaked: {label} {role}")
        if key in PEOPLE_KEYS:
            assert path.startswith("final.items") or path.startswith("me.accusations"), (
                label,
                role,
                path,
            )
        if key == "draft":
            assert path == "me" and phase in (Phase.Q_DISCUSS, Phase.Q_ANSWER), (label, role, path)
        if key == "team_scores":
            assert phase in SCORE_PHASES, (label, role, path)
        if key == "correct":
            assert path.startswith(("review.teams", "final.items")), (label, role, path)
        if key == "summary":
            assert phase in RECAP_PHASES and st.final_step >= st.recap_steps_total()
        if key == "host_url" or path == "qr.host":
            assert phase is Phase.SETUP and not st.host_qr_hidden, (label, role, path)
        if key == "me":
            assert role == "player", (label, role)
        if key == "host":
            assert role == "host", (label, role)
    # эталоны и комментарии
    for marker in ("ANSWER-SECRET", "ACCEPT-SECRET", "COMMENT-SECRET"):
        if phase is Phase.REVIEW:
            current = st.review_question().id
            for q in st.questions:
                assert (f"{marker}-{q.id}" in text) == (q.id == current), (label, role, marker)
        elif phase is Phase.FINAL_RECAP:
            shown = (st.final_step + 2) // 3
            for i, q in enumerate(st.questions):
                assert (f"{marker}-{q.id}" in text) == (i < shown), (label, role, marker, i)
        elif phase in RECAP_PHASES:
            assert marker not in text, (label, role, marker)  # итоги — без разбора
        else:
            assert marker not in text, (label, role, marker)
    # тексты вопросов: только уже сыгранные (в разборе — до текущего шага все сыграны)
    own_accusation_refs = {
        a.question_id
        for a in st.accusations
        if role in ("player", "captain") and a.accuser_id == pid
    }
    for q in st.questions:
        marker = f"QTEXT-{q.id}"
        if q.id in own_accusation_refs:  # метка собственного обвинения видна всегда
            continue
        if phase in (Phase.Q_DISCUSS, Phase.Q_ANSWER, Phase.Q_DONE):
            allowed = q.round < st.round or (q.round == st.round and q.pos <= (st.pos or 0))
        elif phase in (Phase.SETUP, Phase.ROUND_INTRO):
            allowed = False
        else:
            allowed = q.round <= (st.round or 0)
        if marker in text:  # текст ещё не сыгранного вопроса появиться не может
            assert allowed, (label, role, q.id)
    # черновик виден только капитану своей команды и только до конца окна ответа;
    # тексты ответов команд — только в проверке текущего вопроса
    for team_id in (1, 2):
        own_captain = role in ("player", "captain") and pid == st.teams[team_id - 1].captain_id
        draft_marker = f"DRAFT-SECRET-{team_id}"
        if draft_marker in text:  # только капитану своей команды и только до Q_DONE
            assert own_captain and phase in (Phase.Q_DISCUSS, Phase.Q_ANSWER), (
                label,
                role,
                draft_marker,
            )
        for rnd in (1, 2):
            marker = f"ответ-{team_id}-{rnd}"
            # в сценарии команды отвечают только на первый вопрос раунда;
            # отправленный текст капитан видит у себя до конца окна ответа
            allowed = (phase is Phase.REVIEW and st.round == rnd and st.review_pos == 0) or (
                own_captain and phase is Phase.Q_ANSWER and st.round == rnd
            )
            if marker in text:  # ответы команд скрыты до проверки (кроме собственного текста)
                assert allowed, (label, role, marker)


def test_qr_of_host_disappears_after_hide_and_round_start():
    by_label = {}
    for _label, role, _, view, _ in SNAPSHOTS:
        if role == "tv":
            by_label[_label] = view
    assert (
        by_label["setup: два QR"]["qr"]["host"]
        and "token=" in by_label["setup: два QR"]["qr"]["host"]
    )
    assert by_label["setup: два QR"]["qr"]["host_url"].startswith("http://x/e/t/host/enter?token=")
    assert by_label["setup: QR ведущего скрыт"]["qr"]["host"] is None
    assert by_label["round_intro"]["qr"]["host"] is None
    assert all(v["qr"]["join"] == "/e/t/qr/join.svg" for v in by_label.values())


def test_lobby_and_host_payload():
    setup = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "setup: два QR" and r == "host")
    assert setup["host"]["pending"] == [5] and setup["host"]["host_qr_hidden"] is False
    pending_me = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "setup: два QR" and p == 5)["me"]
    assert pending_me["status"] == "pending" and pending_me["team_id"] is None
    assert pending_me["can_accuse"] is False and pending_me["tokens_left"] == 1
    after = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "round_intro" and r == "host")
    assert after["host"]["pending"] == [] and after["host"]["host_qr_hidden"] is True


def test_captain_sees_only_own_draft():
    q = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: обсуждение" and p == 1)["me"]
    assert q["draft"] == "DRAFT-SECRET-1" and q["submitted"] is False and q["is_captain"]
    other = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: обсуждение" and p == 3)["me"]
    assert "draft" not in other and other["is_captain"] is False
    before = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: окно ответа" and p == 2)["me"]
    assert before["draft"] == "DRAFT-SECRET-2" and before["submitted"] is False
    sent = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: ответы отправлены" and p == 2)[
        "me"
    ]
    assert sent["draft"] == "ответ-2-1" and sent["submitted"] is True
    done = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: ответы приняты" and p == 1)["me"]
    assert "draft" not in done


def test_mole_vote_payloads():
    host = next(
        v
        for lab, r, _, v, _ in SNAPSHOTS
        if lab == "r1: выбор крота — после обвинений" and r == "host"
    )
    assert host["mole"]["ready"] == 2 and host["mole"]["total"] == 5
    assert "suspect" not in json.dumps(host) and "accuser" not in json.dumps(host)
    me1 = next(
        v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: выбор крота — после обвинений" and p == 1
    )["me"]
    assert me1["accusations"] == [
        {
            "round": 1,
            "ref": "1-1",
            "question_label": "№1. QTEXT-u1-1",
            "suspect_id": 3,
            "suspect_login": "u3",
        }
    ]
    assert me1["tokens_left"] == 0 and me1["mole_ready"] and me1["can_accuse"] is False
    me3 = next(
        v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: выбор крота — после обвинений" and p == 3
    )["me"]
    assert me3["tokens_left"] == 1 and me3["can_accuse"] is True  # ещё не голосовал
    me4 = next(
        v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: выбор крота — после обвинений" and p == 4
    )["me"]
    assert me4["mole_ready"] and me4["can_accuse"] is False and me4["tokens_left"] == 1  # пропустил
    me5 = next(v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: выбор крота — начало" and p == 5)[
        "me"
    ]
    assert me5["can_accuse"] is True  # сам не автор, но обвинять может; подозреваемым быть не может
    start = next(
        v for lab, r, p, v, _ in SNAPSHOTS if lab == "r1: выбор крота — начало" and p == 1
    )["me"]
    assert start["can_accuse"] is True
    tv = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "r1: выбор крота — начало" and r == "tv")
    assert [q["ref"] for q in tv["mole"]["questions"]] == ["1-1", "1-2", "1-3", "1-4"]


def test_review_shows_only_current_question():
    first = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "r1: проверка №1" and r == "tv")
    assert first["review"]["ref"] == "1-1"
    assert first["review"]["answer_html"] == "<p>ANSWER-SECRET-u1-1</p>"
    assert [t["answer"] for t in first["review"]["teams"]] == ["ответ-1-1", "ответ-2-1"]
    assert [t["correct"] for t in first["review"]["teams"]] == [True, False]
    second = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "r1: проверка №2" and r == "tv")
    assert second["review"]["ref"] == "1-2" and "ответ-1-1" not in json.dumps(second)
    assert second["review"]["answer_html"] == "<p>ANSWER-SECRET-u2-1</p>"
    assert [t["answer"] for t in second["review"]["teams"]] == ["", ""]
    assert [t["correct"] for t in second["review"]["teams"]] == [True, True]


def test_team_scores_only_after_round_scores():
    rs = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "r1: счёт раунда" and r == "tv")
    assert rs["team_scores"]["by_round"] == {"1": {"1": 2, "2": 2}}
    assert rs["team_scores"]["total"] == {"1": 2, "2": 2}
    rs2 = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "r2: счёт раунда" and r == "host")
    assert rs2["team_scores"]["by_round"] == {"1": {"1": 2, "2": 2}, "2": {"1": 1, "2": 2}}
    assert rs2["team_scores"]["total"] == {"1": 3, "2": 4}


def test_final_recap_steps_and_totals():
    step1 = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: шаг 1" and r == "tv")["final"]
    assert step1["step"] == 1 and len(step1["items"]) == 1 and step1["summary"] is None
    item = step1["items"][0]
    assert (
        item["ref"] == "1-1"
        and item["num"] == 1
        and item["answer_html"] == "<p>ANSWER-SECRET-u1-1</p>"
    )
    assert item["author_team_correct"] is True and item["other_team_correct"] is False
    assert "author" not in item and "accusations" not in item
    step2 = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: шаг 2" and r == "tv")[
        "final"
    ]["items"][0]
    assert step2["author"]["login"] == "u1" and step2["author_team_name"] == "Синие"
    assert step2["author_points"] == -1 and "accusations" not in step2
    step3 = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: шаг 3" and r == "tv")[
        "final"
    ]["items"][0]
    assert step3["accusations"] == [
        {
            "accuser": {"id": 1, "login": "u1"},
            "suspect": {"id": 3, "login": "u3"},
            "correct": False,
            "accuser_points": -1,
            "author_points": 0,
        }
    ]
    step4 = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: шаг 4" and r == "host")[
        "final"
    ]
    assert (
        len(step4["items"]) == 2 and "author" not in step4["items"][1]
    )  # следующий вопрос ещё скрыт
    last = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == f"финал: шаг {24}" and r == "tv")[
        "final"
    ]
    assert last["step"] == 24 and last["summary"] is not None
    by_login = {r["login"]: r for r in last["summary"]}
    assert by_login["u1"] == {"player_id": 1, "login": "u1", "correct": 0, "wrong": 1, "points": -1}
    assert by_login["u3"] == {"player_id": 3, "login": "u3", "correct": 1, "wrong": 0, "points": 3}
    assert by_login["u4"] == {"player_id": 4, "login": "u4", "correct": 0, "wrong": 0, "points": 0}
    # сумма очков по шагам разбора == итоговая таблица (личные + обвинения)
    per_player: dict[int, int] = {}
    for it in last["items"]:
        per_player[it["author"]["id"]] = per_player.get(it["author"]["id"], 0) + it["author_points"]
        for a in it["accusations"]:
            per_player[a["accuser"]["id"]] = (
                per_player.get(a["accuser"]["id"], 0) + a["accuser_points"]
            )
            per_player[a["suspect"]["id"]] = (
                per_player.get(a["suspect"]["id"], 0) + a["author_points"]
            )
    totals = {r["login"]: r for r in last["summary"]}
    for row in next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: итоги" and r == "tv")[
        "final"
    ]["rows"]:
        assert per_player.get(row["player_id"], 0) == row["personal"] + row["accusation"]
    assert totals["u3"]["points"] == 3 and totals["u1"]["points"] == -1


def test_final_totals_and_winner():
    totals = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: итоги" and r == "tv")
    rows = {r["login"]: r for r in totals["final"]["rows"]}
    assert rows["u3"] == {
        "player_id": 3,
        "login": "u3",
        "team_id": 1,
        "team_name": "Синие",
        "team_points": 3,
        "personal": 0,
        "accusation": 3,
        "total": 6,
    }
    assert (
        rows["u1"]["personal"] == -2
        and rows["u1"]["accusation"] == -3
        and rows["u1"]["total"] == -2
    )
    assert rows["u2"]["total"] == 1 and rows["u4"]["total"] == 3 and rows["u5"]["total"] == 3
    assert rows["u5"]["personal"] == 0 and "winners" not in totals["final"]
    assert totals["team_scores"]["total"] == {"1": 3, "2": 4}
    winner = next(v for lab, r, _, v, _ in SNAPSHOTS if lab == "финал: победитель" and r == "tv")
    assert winner["final"]["winners"] == ["u3"] and winner["phase"] == "FINAL_WINNER"


def test_captain_role_equals_player_role():
    st = build_game()
    a = view_for("captain", 2, st)
    b = view_for("player", 2, st)
    a.pop("server_time")
    b.pop("server_time")
    assert a == b
    with pytest.raises(ValueError):
        view_for("spy", None, build_game())
