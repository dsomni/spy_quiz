"""Сквозной сценарий мока через WebSocket: вход по QR, раунды, голосование, проверка, финал."""

import contextlib
import json
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import Settings
from app.main import app

KEY = {"X-Host-Key": "TESTKEY"}


def cmd(ws, command, **args):
    ws.send_json({"type": "cmd", "cmd": command, "args": args})


def expect(ws, pred, limit=200, timeout=10.0):
    """Читает сообщения, пока не встретится состояние с pred(state); зависание — с диагностикой."""
    deadline = time.monotonic() + timeout
    seen = []
    for _ in range(limit):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        msg = _receive_with_timeout(ws, remaining)
        if msg is None:
            break
        seen.append(
            msg
            if msg.get("type") != "state"
            else {k: msg.get(k) for k in ("phase", "pos", "version")}
        )
        if msg.get("type") == "state" and pred(msg):
            return msg
    raise AssertionError(f"нужное состояние не получено; последние сообщения: {seen[-5:]}")


def _receive_with_timeout(ws, timeout):
    box = {}

    def go():
        try:
            box["m"] = ws.receive_json()
        except Exception as e:  # noqa: BLE001
            box["e"] = repr(e)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout)
    if "m" in box:
        return box["m"]
    return None


def expect_error(ws, fragment, limit=200):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg.get("type") == "error":
            assert fragment in msg["message"], msg
            return msg
    raise AssertionError("сообщение об ошибке не получено")


def phase(ws, name):
    return expect(ws, lambda s: s["phase"] == name)


def keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from keys(v)


SECRET_ANSWERS = ("3600", "Меркурий", "Оттава", "Кленовый лист")
AUTHOR_KEYS = {
    "author",
    "author_id",
    "author_login",
    "answer_html",
    "accepted_html",
    "comment_html",
}


def assert_no_secrets(state):
    text = json.dumps(state, ensure_ascii=False)
    assert not (set(keys(state)) & AUTHOR_KEYS), text[:300]
    for fragment in SECRET_ANSWERS:
        assert fragment not in text, fragment
    assert not re.search(r"\bu[1-4]-[12]\b", text), "утечка id вопроса с логином автора"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ws")
    settings = Settings(
        port=8000,
        host_key="TESTKEY",
        data_dir=tmp / "data",
        events_dir=tmp / "events",
        public_url="http://testserver",
    )
    old = config.settings
    config.settings = settings
    with TestClient(app) as host:
        r = host.post("/api/events/mock/mock", json={}, headers=KEY)
        assert r.status_code == 201, r.text
        body = r.json()
        host_token = re.search(r"token=(.+)$", body["host_url"]).group(1)
        app.state.games["mock"].answer_window = 0.3
        assert (
            host.get(f"/e/mock/host/enter?token={host_token}").status_code == 200
        )  # cookie ведущего
        yield {
            "host": host,
            "host_token": host_token,
            "settings": settings,
            "db": app.state.db,
            "clients": lambda: app.state,
        }
    config.settings = old


def host_ws(world):
    ws = world["host"].websocket_connect("/ws/mock?role=host")
    return ws


def test_host_enters_by_qr_and_secret_links(world):
    host = world["host"]
    assert host.get("/e/mock/host/enter?token=wrong").status_code == 403
    r = host.get(f"/e/mock/host/enter?token={world['host_token']}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/e/mock/host"
    assert "chgk_host_mock" in host.cookies
    assert host.get("/e/mock/host").status_code == 200
    assert host.get("/e/mock/tv").status_code == 200
    assert host.get("/e/mock/play").status_code == 200
    assert host.get("/e/mock/join").status_code == 200
    # QR-картинки
    assert host.get("/e/mock/qr/join.svg").status_code == 200
    assert host.get("/e/mock/qr/host.svg").status_code == 403
    svg = host.get(f"/e/mock/qr/host.svg?token={world['host_token']}")
    assert svg.status_code == 200 and svg.text.startswith("<svg")
    # WebSocket без авторизации закрыт, по cookie — открыт
    anon = TestClient(app)
    with pytest.raises(Exception), anon.websocket_connect("/ws/mock?role=host"):  # noqa: B017
        pass
    with anon.websocket_connect("/ws/mock?role=host&key=TESTKEY") as ws:  # аварийный вход по ключу
        assert ws.receive_json()["phase"] == "SETUP"
    with (
        host_ws(world) as ws,
        pytest.raises(Exception),  # noqa: B017
        anon.websocket_connect("/ws/nope?role=tv"),
    ):
        state = ws.receive_json()
        assert state["type"] == "state" and state["phase"] == "SETUP"
        assert state["qr"]["host"] and state["qr"]["host_url"].startswith(
            "http://testserver/e/mock/host/enter"
        )
        assert state["host"]["host_qr_hidden"] is False
        assert_no_secrets(state)


def test_full_mock_game_over_websocket(world):
    players = [TestClient(app) for _ in range(4)]
    tv = TestClient(app)
    for i, p in enumerate(players, start=1):
        r = p.post("/api/events/mock/join", json={"login": f"U{i}  "})
        assert r.status_code == 200 and r.json()["status"] == "active"
    with (
        host_ws(world) as hw,
        tv.websocket_connect("/ws/mock?role=tv") as tw,
        contextlib.ExitStack() as stack,
    ):
        assert tw.receive_json()["phase"] == "SETUP"
        pws = [stack.enter_context(p.websocket_connect("/ws/mock?role=player")) for p in players]
        ids = {}
        for i, ws in enumerate(pws, start=1):
            me = expect(ws, lambda s, login=f"u{i}": s.get("me", {}).get("login") == login)["me"]
            ids[f"u{i}"] = me["id"]
            assert me["is_captain"] == (i in (1, 2))  # капитаны из мока: u1 и u2
        state = expect(hw, lambda s: len(s["host"]["connected"]) == 4)
        assert state["host"]["pending"] == [] and [t["name"] for t in state["teams"]] == [
            "Команда 1",
            "Команда 2",
        ]
        # повторный вход того же логина с другого устройства -> claim, ведущий видит запрос
        stranger = TestClient(app)
        r = stranger.post("/api/events/mock/join", json={"login": "u1"})
        assert r.status_code == 409 and r.json()["status"] == "pending"
        st = expect(hw, lambda s: len(s["host"]["claims"]) == 1)
        claim_id = st["host"]["claims"][0]["id"]
        assert st["host"]["claims"][0]["login"] == "u1"
        cmd(hw, "approve_claim", claim_id=claim_id)
        r = stranger.post("/api/events/mock/join", json={"login": "u1"})
        assert r.status_code == 200  # старая сессия аннулирована, новое устройство вошло
        # старое устройство теряет сессию при переподключении
        with pytest.raises(Exception), players[0].websocket_connect("/ws/mock?role=player"):  # noqa: B017
            pass
        players[0].post(
            "/api/events/mock/join", json={"login": "u1"}
        )  # вернёмся на первое устройство
        # расстановка команд и капитанов командами ведущего
        cmd(hw, "set_team_name", team_id=1, name="Синие")
        cmd(hw, "set_team_name", team_id=2, name="Красные")
        cmd(hw, "set_captain", team_id=1, player_id=ids["u1"])
        cmd(hw, "set_captain", team_id=2, player_id=ids["u2"])
        cmd(hw, "assign_team", player_id=ids["u3"], team_id=1)
        cmd(hw, "assign_team", player_id=ids["u4"], team_id=2)
        st = expect(hw, lambda s: [t["name"] for t in s["teams"]] == ["Синие", "Красные"])
        teams_of = {p["login"]: p["team_id"] for p in st["players"]}
        assert teams_of == {"u1": 1, "u3": 1, "u2": 2, "u4": 2}
        cmd(hw, "start_game")
        st = phase(hw, "ROUND_INTRO")
        assert st["qr"]["host"] is None and st["host"]["host_qr_hidden"] is True
        assert expect(tw, lambda s: s["phase"] == "ROUND_INTRO")["qr"]["host"] is None
        assert_no_secrets(st)

        for rnd in (1, 2):
            for i in range(1, 5):
                cmd(hw, "start_question" if i == 1 else "next")
                st = phase(hw, "Q_DISCUSS")
                assert (
                    st["round"] == rnd and st["pos"] == i and st["question"]["ref"] == f"{rnd}-{i}"
                )
                assert (
                    st["deadline_ts"] is not None
                    and st["timer_total"] == st["question"]["time_sec"]
                )
                assert_no_secrets(st)
                captain_view = expect(
                    pws[0], lambda s, i=i: s["phase"] == "Q_DISCUSS" and s["pos"] == i
                )
                assert captain_view["me"]["draft"] == ""
                cmd(hw, "skip_question")
                phase(hw, "Q_ANSWER")
                cmd(pws[0], "submit_answer", text=f"Синие: ответ {rnd}-{i}")
                cmd(pws[1], "submit_answer", text=f"Красные: ответ {rnd}-{i}")
                cmd(pws[2], "submit_answer", text="не капитан")
                expect_error(pws[2], "капитан")
                st = phase(hw, "Q_DONE")
                assert_no_secrets(st)
                assert "ответ" not in json.dumps(st, ensure_ascii=False)
                cmd(hw, "next")
            phase(hw, "ROUND_END")
            cmd(hw, "open_mole_vote")
            st = phase(hw, "MOLE_VOTE")
            assert st["mole"]["total"] == 4 and [q["ref"] for q in st["mole"]["questions"]] == [
                f"{rnd}-1",
                f"{rnd}-2",
                f"{rnd}-3",
                f"{rnd}-4",
            ]
            assert_no_secrets(st)
            if rnd == 1:
                cmd(pws[0], "accuse", question_id="1-1", suspect_id=ids["u3"])
                me = expect(pws[0], lambda s: s["me"]["tokens_left"] == 0)["me"]
                assert me["accusations"][0]["suspect_login"] == "u3"
                cmd(pws[0], "accuse", question_id="1-2", suspect_id=ids["u3"])
                expect_error(pws[0], "жетон")
                cmd(pws[1], "mole_skip")  # «Пропустить, никого не обвиняю»
                cmd(pws[2], "mole_ready")
                st = expect(hw, lambda s: s["mole"]["ready"] == 2)  # u2 пропустил, u3 готов
                cmd(pws[0], "mole_ready")  # обвинивший жмёт «Готов»
                st = expect(hw, lambda s: s["mole"]["ready"] == 3)
                assert "suspect" not in json.dumps(st, ensure_ascii=False)
                assert st["host"]["tokens"][str(ids["u1"])] == 0
                assert expect(pws[1], lambda s: s["me"]["mole_ready"])["me"]["tokens_left"] == 1
            else:
                cmd(pws[3], "accuse", question_id="2-2", suspect_id=ids["u2"])
                cmd(pws[0], "mole_skip")
                cmd(pws[1], "mole_skip")
                cmd(pws[2], "mole_ready")
                expect(hw, lambda s: s["mole"]["ready"] == 3)
                cmd(pws[3], "mole_ready")
                expect(hw, lambda s: s["mole"]["ready"] == 4)
            cmd(hw, "close_mole_vote")  # не ответившие (u4 в раунде 1) — пропустили
            for i in range(1, 5):
                st = expect(
                    hw,
                    lambda s, ref=f"{rnd}-{i}": (
                        s["phase"] == "REVIEW" and s["review"]["ref"] == ref
                    ),
                )
                assert st["review"]["teams"][0]["answer"] == f"Синие: ответ {rnd}-{i}"
                cmd(hw, "mark", team_id=1, correct=(rnd == 1))
                cmd(hw, "mark", team_id=2, correct=(rnd == 2))
                tv_state = expect(
                    tw,
                    lambda s, rnd=rnd: (
                        s["phase"] == "REVIEW"
                        and s["review"]["teams"][0]["correct"] is (rnd == 1)
                        and s["review"]["teams"][1]["correct"] is (rnd == 2)
                    ),
                )
                assert (
                    tv_state["review"]["answer_html"] and tv_state["review"]["teams"][0]["answer"]
                )
                cmd(hw, "review_next")
            st = phase(hw, "ROUND_SCORES")
            assert st["team_scores"]["by_round"][str(rnd)] == {
                "1": 4 if rnd == 1 else 0,
                "2": 0 if rnd == 1 else 4,
            }
            assert_no_secrets(st)
            cmd(hw, "next_round")
        st = phase(hw, "FINAL_RECAP")
        assert st["final"]["step"] == 0 and st["final"]["items"] == []
        cmd(hw, "final_next")
        st = expect(hw, lambda s: s["final"]["step"] == 1)
        assert "author" not in st["final"]["items"][0] and st["final"]["items"][0]["answer_html"]
        cmd(hw, "final_next")
        st = expect(hw, lambda s: s["final"]["step"] == 2)
        assert st["final"]["items"][0]["author"]["login"] in {"u1", "u2", "u3", "u4"}
        assert st["final"]["items"][0]["author_points"] in (-1, 2, 0)
        cmd(hw, "final_auto", on=True)  # автопрокрутка с интервалом 5 с
        st = expect(hw, lambda s: s["final"]["auto"] is True)
        assert st["deadline_ts"] is not None
        cmd(hw, "final_auto", on=False)
        for _ in range(22):
            cmd(hw, "final_next")
        st = expect(hw, lambda s: s["final"]["step"] == 24)
        recap = st["final"]
        assert recap["summary"] is not None
        # сумма очков по шагам разбора == итоговой таблице
        game = app.state.games["mock"]
        players_s, questions_s, marks_s, acc_s, teams_s = game.scoring_inputs()
        from app.scoring import compute_scores

        scores = compute_scores(players_s, questions_s, marks_s, acc_s, teams_s)
        cmd(hw, "final_next")
        st = phase(hw, "FINAL_TOTALS")
        rows = {r["login"]: r for r in st["final"]["rows"]}
        for login, pid in ids.items():
            assert rows[login]["team_points"] == scores.team_total[rows[login]["team_id"]]
            assert rows[login]["personal"] == scores.personal[pid]
            assert rows[login]["accusation"] == scores.accusation[pid]
            assert (
                rows[login]["total"]
                == scores.total[pid]
                == (
                    rows[login]["team_points"] + rows[login]["personal"] + rows[login]["accusation"]
                )
            )
        assert rows["u1"]["team_points"] == 4 and rows["u2"]["team_points"] == 4
        assert st["team_scores"]["total"] == {"1": 4, "2": 4}
        # верное обвинение даёт +3 обвинителю и −2 автору
        per_player: dict[int, int] = {}
        for item in recap["items"]:
            per_player[item["author"]["id"]] = (
                per_player.get(item["author"]["id"], 0) + item["author_points"]
            )
            for a in item["accusations"]:
                assert a["accuser_points"] == (3 if a["correct"] else -1)
                assert a["author_points"] == (-2 if a["correct"] else 0)
                per_player[a["accuser"]["id"]] = (
                    per_player.get(a["accuser"]["id"], 0) + a["accuser_points"]
                )
                per_player[a["suspect"]["id"]] = (
                    per_player.get(a["suspect"]["id"], 0) + a["author_points"]
                )
        for row in st["final"]["rows"]:
            assert per_player.get(row["player_id"], 0) == row["personal"] + row["accusation"]
        correct_accusers = [
            a["accuser"]["id"]
            for item in recap["items"]
            for a in item["accusations"]
            if a["correct"]
        ]
        for pid in correct_accusers:
            assert scores.accusation[pid] == 3
        cmd(hw, "final_next")
        st = phase(hw, "FINAL_WINNER")
        best = max(r["total"] for r in st["final"]["rows"])
        assert st["final"]["winners"] == [
            r["login"] for r in st["final"]["rows"] if r["total"] == best
        ]
        assert world["db"].get_event("mock").status == "finished"
        assert world["db"].load_state("mock")["phase"] == "FINAL_WINNER"


def test_late_player_and_host_sessions(world):
    host = world["host"]
    assert host.post("/api/events/late/mock", json={}, headers=KEY).status_code == 201
    app.state.games["late"].answer_window = 0.2
    host.get(f"/e/late/host/enter?token={world['db'].get_event('late').host_token}")
    late = TestClient(app)
    r = late.post("/api/events/late/join", json={"login": "u5"})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    with (
        host.websocket_connect("/ws/late?role=host") as hw,
        late.websocket_connect("/ws/late?role=player") as u5,
    ):
        state = hw.receive_json()
        assert state["phase"] == "SETUP"
        ids = {p["login"]: p["id"] for p in state["players"]}
        team1, team2 = [t["id"] for t in state["teams"]]  # id команд глобальны (автоинкремент)

        me = expect(u5, lambda s: s.get("me", {}).get("status") == "pending")["me"]
        assert me["has_questions"] is False and me["team_id"] is None
        expect(hw, lambda s: s["host"]["pending"] == [me["id"]])
        cmd(hw, "approve_all_pending")
        st = expect(hw, lambda s: s["host"]["pending"] == [])
        u5_row = next(p for p in st["players"] if p["login"] == "u5")
        assert u5_row["status"] == "active" and u5_row["has_questions"] is False
        cmd(hw, "assign_team", player_id=me["id"], team_id=team1)
        me = expect(u5, lambda s: s["me"]["team_id"] == team1)["me"]
        assert me["team_name"] == "Команда 1"
        pws = []
        for i in range(1, 5):
            c = TestClient(app)
            c.post("/api/events/late/join", json={"login": f"u{i}"})
            pws.append(stack.enter_context(c.websocket_connect("/ws/late?role=player")))
        cmd(hw, "start_game")
        phase(hw, "ROUND_INTRO")
        for i in range(1, 5):
            cmd(hw, "start_question" if i == 1 else "next")
            phase(hw, "Q_DISCUSS")
            cmd(hw, "skip_question")
            cmd(pws[0], "submit_answer", text="a")
            cmd(pws[1], "submit_answer", text="b")
            phase(hw, "Q_DONE")
            cmd(hw, "next")
        phase(hw, "ROUND_END")
        cmd(hw, "open_mole_vote")
        phase(hw, "MOLE_VOTE")
        cmd(u5, "accuse", question_id="1-1", suspect_id=ids["u3"])
        expect(u5, lambda s: len(s["me"]["accusations"]) == 1)
        cmd(pws[1], "accuse", question_id="1-1", suspect_id=me["id"])
        expect_error(pws[1], "не писал вопросы")  # поздний игрок не может быть автором
        cmd(pws[0], "mole_skip")
        cmd(pws[1], "mole_skip")
        cmd(pws[2], "mole_ready")
        cmd(pws[3], "mole_ready")
        expect(hw, lambda s: s["mole"]["ready"] == 5)
        cmd(hw, "close_mole_vote")
        phase(hw, "REVIEW")
        for _ in range(4):
            cmd(hw, "mark", team_id=team1, correct=True)
            cmd(hw, "mark", team_id=team2, correct=False)
            cmd(hw, "review_next")
        phase(hw, "ROUND_SCORES")
        cmd(hw, "next_round")
        for i in range(1, 5):
            cmd(hw, "start_question" if i == 1 else "next")
            phase(hw, "Q_DISCUSS")
            cmd(hw, "skip_question")
            phase(hw, "Q_DONE")
            cmd(hw, "next")
        cmd(hw, "open_mole_vote")
        for ws in [*pws, u5]:
            cmd(ws, "mole_skip")
        cmd(hw, "close_mole_vote")
        phase(hw, "REVIEW")
        for _ in range(4):
            cmd(hw, "review_next")
        cmd(hw, "next_round")
        phase(hw, "FINAL_RECAP")
        for _ in range(25):
            cmd(hw, "final_next")
        st = phase(hw, "FINAL_TOTALS")
        rows = {r["login"]: r for r in st["final"]["rows"]}
        assert rows["u5"]["personal"] == 0 and rows["u5"]["team_id"] == team1
        assert rows["u5"]["total"] == rows["u5"]["team_points"] + rows["u5"]["accusation"]
        cmd(hw, "final_next")
        phase(hw, "FINAL_WINNER")
        for ws in pws:
            ws.close()
    # завершение всех сессий ведущего закрывает его WebSocket и аннулирует cookie
    hw2 = host.websocket_connect("/ws/late?role=host")
    with pytest.raises(Exception):  # noqa: B017 — Starlette бросает WebSocketDisconnect
        hw2.receive_json()
        cmd(hw2, "end_host_sessions")
        while True:
            hw2.receive_json()
    with pytest.raises(Exception), host.websocket_connect("/ws/late?role=host"):  # noqa: B017
        pass
    # перевыпуск QR: старый токен не работает, аварийный вход по HOST_KEY остаётся
    assert host.get(f"/e/mock/host/enter?token={world['host_token']}").status_code == 302
    r = host.post("/api/events/mock/host-token", headers=KEY)
    assert r.status_code == 200 and r.json()["host_url"] != world["host_token"]
    assert host.get(f"/e/mock/host/enter?token={world['host_token']}").status_code == 403
    new_token = re.search(r"token=(.+)$", r.json()["host_url"]).group(1)
    assert host.get(f"/e/mock/host/enter?token={new_token}").status_code == 302
    # сброс и удаление
    assert host.post("/api/events/mock/reset", headers=KEY).status_code == 200
    assert (
        world["db"].load_state("mock") is None and world["db"].get_event("mock").status == "ready"
    )
    assert host.delete("/api/events/late", headers=KEY).status_code == 200
    assert world["db"].get_event("late") is None
    assert not (world["settings"].events_dir / "late").exists()


def test_restart_restores_timers(tmp_path, monkeypatch):
    settings = Settings(
        port=8000,
        host_key="TESTKEY",
        data_dir=tmp_path / "data",
        events_dir=tmp_path / "events",
        public_url="http://testserver",
    )
    monkeypatch.setattr(config, "settings", settings)
    with TestClient(app) as client:
        assert client.post("/api/events/mock/mock", json={}, headers=KEY).status_code == 201
        app.state.games["mock"].answer_window = 0.2
        with client.websocket_connect("/ws/mock?role=host") as hw:
            hw.receive_json()
            cmd(hw, "start_game")
            phase(hw, "ROUND_INTRO")
            cmd(hw, "start_question")
            st = phase(hw, "Q_DISCUSS")
            assert st["deadline_ts"] is not None
        app.state.db.save_state(
            "mock", **{**app.state.games["mock"].state_fields(), "deadline_ts": 1.0}
        )
    with TestClient(app) as client:  # перезапуск посреди вопроса с истёкшим дедлайном
        with client.websocket_connect("/ws/mock?role=host") as hw:
            st = hw.receive_json()
            assert st["phase"] in ("Q_DISCUSS", "Q_ANSWER")
            st = expect(hw, lambda s: s["phase"] == "Q_DONE", limit=50)
            assert st["round"] == 1 and st["pos"] == 1
        assert client.post("/api/events/mock/reset", headers=KEY).status_code == 200
