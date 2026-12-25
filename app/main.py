"""FastAPI-приложение: HTTP API, WebSocket, вход игроков, QR ведущего, статические страницы."""

import asyncio
import json
import logging
import secrets
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

import segno
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import service
from .config import get_settings
from .db import Database
from .loader import LOGIN_RE
from .models import RuleError
from .state import GameState
from .ws import Conn, HostSessions, Hub

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
COOKIE_HOST = "chgk_host_"
COOKIE_PLAYER = "chgk_player_"
logger = logging.getLogger("chgk.ws")


# ---------- модели запросов ----------
class EventIn(BaseModel):
    id: str
    name: str | None = None


class MockParams(BaseModel):
    players: int = 4
    authors: int = 4
    per_author: int = 2


class JoinIn(BaseModel):
    login: str


# ---------- приложение ----------
def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        app.state.settings = settings
        app.state.db = Database(settings.data_dir / "chgk.sqlite")
        app.state.host_key = settings.resolve_host_key()
        app.state.games = {}
        app.state.host_sessions = HostSessions()
        app.state.hub = Hub(lambda: app.state.games)
        app.state.fallback_locks = defaultdict(asyncio.Lock)
        print(
            f"Список мероприятий (ключ ведущего): {settings.public_url}/?key={app.state.host_key}"
        )
        for ev in app.state.db.list_events():
            if ev.status == "live":
                game = load_game(app, ev.id)  # восстановить таймеры из deadline_ts
                game.restart_timer()
        try:
            yield
        finally:
            for game in list(app.state.games.values()):
                game.cancel_timer()
            app.state.db.close()

    app = FastAPI(title="ЧГК с кротами", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ---------- помощники ----------
    def host_cookie_name(event_id: str) -> str:
        return COOKIE_HOST + event_id

    def player_cookie_name(event_id: str) -> str:
        return COOKIE_PLAYER + event_id

    def is_host_session(request: Request | WebSocket, event_id: str) -> bool:
        token = request.cookies.get(host_cookie_name(event_id))
        return app.state.host_sessions.check(event_id, token)

    def has_host_key(request: Request | WebSocket, key: str | None) -> bool:
        return bool(key) and key == app.state.host_key

    def require_event(event_id: str):
        ev = app.state.db.get_event(event_id)
        if ev is None:
            raise HTTPException(404, "мероприятие не найдено")
        return ev

    def require_host(request: Request, event_id: str, key: str | None) -> None:
        """HOST_KEY (заголовок X-Host-Key или ?key=) либо cookie host_session этого мероприятия."""
        if has_host_key(request, request.headers.get("X-Host-Key") or key) or is_host_session(
            request, event_id
        ):
            return
        raise HTTPException(403, "нужен ключ ведущего или сессия ведущего")

    def require_host_key_only(request: Request, key: str | None) -> None:
        if not has_host_key(request, request.headers.get("X-Host-Key") or key):
            raise HTTPException(403, "нужен ключ ведущего")

    def load_game(app_: FastAPI, event_id: str) -> GameState:
        """Игра из памяти; при первом обращении загружается из SQLite."""
        game = app_.state.games.get(event_id)
        if game is None:
            game = GameState.load(app_.state.db, event_id)
            settings = app_.state.settings
            game.join_url = settings.join_url(event_id)
            game.on_change = _make_broadcaster(app_, event_id)
            game.on_host_sessions_end = _sessions_ender(app_, event_id)
            app_.state.games[event_id] = game
        return game

    def _make_broadcaster(app_: FastAPI, event_id: str):
        return lambda: app_.state.hub.broadcast(event_id)

    def _sessions_ender(app_: FastAPI, event_id: str):
        def end() -> None:
            app_.state.host_sessions.revoke_all(event_id)
            app_.state.hub.close_hosts(event_id)

        return end

    def drop_game(event_id: str) -> None:
        game = app.state.games.pop(event_id, None)
        if game is not None:
            game.cancel_timer()

    def reload_game(event_id: str) -> GameState:
        """После import/reset: перечитать всё из БД в свежий объект автомата."""
        drop_game(event_id)
        return load_game(app, event_id)

    def host_url(event_id: str) -> str:
        ev = require_event(event_id)
        return service.host_enter_url(app.state.settings.public_url, event_id, ev.host_token)

    def event_dict(ev, with_host: bool) -> dict:
        d = {
            "id": ev.id,
            "name": ev.name,
            "status": ev.status,
            "is_mock": ev.is_mock,
            "created_at": ev.created_at,
            "rounds": ev.settings.get("rounds", 0),
        }
        if with_host:
            d["host_url"] = service.host_enter_url(
                app.state.settings.public_url, ev.id, ev.host_token
            )
        return d

    def announce(event_id: str) -> None:
        ev = app.state.db.get_event(event_id)
        if ev is not None:
            service.announce_host_link(app.state.settings.public_url, event_id, ev.host_token)

    def host_auth_ws(ws: WebSocket, event_id: str, key: str | None) -> bool:
        return has_host_key(ws, key) or is_host_session(ws, event_id)

    # ---------- страницы ----------
    @app.get("/", response_class=HTMLResponse)
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/e/{event_id}/{page}", response_class=HTMLResponse)
    def page(event_id: str, page: str):
        if page not in ("tv", "host", "play", "join"):
            raise HTTPException(404)
        require_event(event_id)
        return FileResponse(STATIC_DIR / page / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/e/{event_id}/host/enter")
    def host_enter(event_id: str, token: str = ""):
        """Вход ведущего по QR: верный токен -> HttpOnly cookie и redirect на пульт."""
        ev = require_event(event_id)
        if not token or token != ev.host_token:
            raise HTTPException(403, "неверный QR ведущего")
        session = app.state.host_sessions.issue(event_id)
        resp = RedirectResponse(url=f"/e/{event_id}/host", status_code=302)
        resp.set_cookie(
            host_cookie_name(event_id),
            session,
            httponly=True,
            samesite="lax",
            path="/",
            max_age=12 * 3600,
        )
        return resp

    @app.get("/e/{event_id}/qr/{kind}.svg")
    def qr_svg(event_id: str, kind: str, token: str = ""):
        ev = require_event(event_id)
        if kind == "join":
            url = app.state.settings.join_url(event_id)
        elif kind == "host":
            if not token or token != ev.host_token:
                raise HTTPException(403, "неверный токен")
            url = service.host_enter_url(app.state.settings.public_url, event_id, ev.host_token)
        else:
            raise HTTPException(404)
        code = segno.make(url, error="m")
        svg = code.svg_inline(border=2, dark="#1f2a44")  # type: ignore[call-arg]
        body = svg[svg.index("<svg") :]
        return Response(
            content=body, media_type="image/svg+xml", headers={"Cache-Control": "no-store"}
        )

    # ---------- API мероприятий ----------
    @app.get("/api/events")
    def list_events(request: Request, key: str | None = None):
        require_host_key_only(request, key)
        return [event_dict(ev, True) for ev in app.state.db.list_events()]

    @app.post("/api/events", status_code=201)
    def create_event(body: EventIn, request: Request, key: str | None = None):
        require_host_key_only(request, key)
        try:
            service.create_event(app.state.db, app.state.settings.events_dir, body.id, body.name)
        except RuleError as e:
            raise HTTPException(409, str(e)) from e
        announce(body.id)
        return event_dict(app.state.db.get_event(body.id), True)

    @app.post("/api/events/{event_id}/import")
    def import_event(event_id: str, request: Request, key: str | None = None):
        require_host(request, event_id, key)
        require_event(event_id)
        game = load_game(app, event_id)
        with game.lock:
            try:
                report = service.import_event(app.state.db, app.state.settings.events_dir, event_id)
            except RuleError as e:
                raise HTTPException(409, str(e)) from e
            if report.ok:
                game.reload()
                game.commit()
        return report.as_dict()

    @app.post("/api/events/{event_id}/reset")
    def reset_event(event_id: str, request: Request, key: str | None = None):
        require_host(request, event_id, key)
        require_event(event_id)
        old = app.state.games.get(event_id)
        if old is not None:
            with old.lock:
                service.reset_game(app.state.db, event_id)
        else:
            service.reset_game(app.state.db, event_id)
        game = reload_game(event_id)
        game.commit()
        return {"ok": True}

    @app.post("/api/events/{event_id}/mock", status_code=201)
    def mock_event(
        event_id: str, request: Request, key: str | None = None, body: MockParams | None = None
    ):
        require_host_key_only(request, key)
        body = body or MockParams()
        try:
            report = service.create_mock_event(
                app.state.db,
                app.state.settings.events_dir,
                event_id,
                body.players,
                body.authors,
                body.per_author,
            )
        except RuleError as e:
            raise HTTPException(409, str(e)) from e
        announce(event_id)
        game = reload_game(event_id)
        game.commit()
        return {**event_dict(app.state.db.get_event(event_id), True), "import": report.as_dict()}

    @app.delete("/api/events/{event_id}")
    def delete_event(event_id: str, request: Request, key: str | None = None):
        require_host(request, event_id, key)
        require_event(event_id)
        try:
            service.delete_event(app.state.db, app.state.settings.events_dir, event_id)
        except RuleError as e:
            raise HTTPException(409, str(e)) from e
        drop_game(event_id)
        app.state.hub.close_all(event_id)
        app.state.host_sessions.revoke_all(event_id)
        return {"ok": True}

    @app.post("/api/events/{event_id}/host-token")
    def regen_host_token(event_id: str, request: Request, key: str | None = None):
        require_host(request, event_id, key)
        require_event(event_id)
        token = service.regen_host_token(app.state.db, event_id)
        game = app.state.games.get(event_id)
        if game is not None:
            game.host_token, game.host_qr_hidden = token, False
        announce(event_id)
        return {"host_url": service.host_enter_url(app.state.settings.public_url, event_id, token)}

    @app.get("/api/events/{event_id}/rules")
    def rules(event_id: str):
        require_event(event_id)
        return {"rules": service.rules_text(app.state.settings.events_dir, event_id)}

    @app.get("/e/{event_id}/img/{ref}/{kind}")
    def image(event_id: str, ref: str, kind: str):
        """Картинка вопроса по публичной ссылке «раунд-позиция»; имя файла наружу не отдаём."""
        require_event(event_id)
        if kind not in ("q", "a"):
            raise HTTPException(404)
        game = load_game(app, event_id)
        q = next((x for x in game.questions if f"{x.round}-{x.pos}" == ref), None)
        if q is None:
            raise HTTPException(404)
        rel = q.question_image if kind == "q" else q.answer_image
        target = service.asset_path(app.state.settings.events_dir, event_id, rel) if rel else None
        if target is None or not target.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(target)

    @app.get("/assets/{event_id}/{path:path}")
    def assets(event_id: str, path: str):
        require_event(event_id)
        target = service.asset_path(app.state.settings.events_dir, event_id, path)
        if target is None or not target.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(target)

    # ---------- вход игроков ----------
    @app.post("/api/events/{event_id}/join")
    def join(event_id: str, body: JoinIn, request: Request, response: Response):
        require_event(event_id)
        login = (body.login or "").strip().lower()
        if not LOGIN_RE.match(login) or len(login) > 40:
            raise HTTPException(400, "логин: латинские буквы, цифры, точка, дефис, подчёркивание")
        game = load_game(app, event_id)
        db = app.state.db
        cookie = player_cookie_name(event_id)
        redirect = f"/e/{event_id}/play"
        with game.lock:
            player = next((p for p in db.list_players(event_id) if p.login == login), None)
            if player is None:  # поздний игрок: pending, без вопросов, ведущий подтверждает
                pid = db.add_player(event_id, login, has_questions=False, status="pending")
                token = secrets.token_urlsafe(24)
                db.update_player(pid, session_token=token)
                response.set_cookie(
                    cookie, token, httponly=True, samesite="lax", path="/", max_age=7 * 86400
                )
                game.reload()
                game.commit()
                return {"status": "pending", "redirect": redirect}
            current = request.cookies.get(cookie)
            if player.session_token and player.session_token != current:
                # логин привязан к другому устройству: запрос ведущему (claim)
                claims = [
                    c
                    for c in db.list_claims(event_id, ("pending", "rejected"))
                    if c.player_id == player.id
                ]
                if claims:
                    return JSONResponse(
                        status_code=409,
                        content={"status": claims[-1].status, "claim_id": claims[-1].id},
                    )
                cid = db.add_claim(event_id, player.id, secrets.token_urlsafe(16))
                game.commit()
                return JSONResponse(status_code=409, content={"status": "pending", "claim_id": cid})
            token = secrets.token_urlsafe(24)
            db.update_player(player.id, session_token=token)
            response.set_cookie(
                cookie, token, httponly=True, samesite="lax", path="/", max_age=7 * 86400
            )
            game.reload()
            game.commit()
            return {"status": player.status, "redirect": redirect}

    # ---------- WebSocket ----------
    @app.websocket("/ws/{event_id}")
    async def ws_endpoint(ws: WebSocket, event_id: str, role: str = "tv", key: str | None = None):
        ev = app.state.db.get_event(event_id)
        if ev is None:
            await ws.close(code=4404)
            return
        player_id = None
        if role == "host":
            if not host_auth_ws(ws, event_id, key):
                await ws.close(code=4403)
                return
        elif role == "player":
            token = ws.cookies.get(player_cookie_name(event_id))
            player = app.state.db.player_by_token(event_id, token or "")
            if player is None:
                await ws.close(code=4403)
                return
            player_id = player.id
        elif role != "tv":
            await ws.close(code=4400)
            return
        await ws.accept()
        game = load_game(app, event_id)
        conn = Conn(
            ws=ws,
            role=role,
            player_id=player_id,
            loop=asyncio.get_running_loop(),
            event_id=event_id,
        )
        app.state.hub.add(event_id, conn)
        conn.sender_task = asyncio.create_task(app.state.hub.sender(conn))
        if player_id is not None:
            game.connected.add(player_id)
        try:
            conn.push_state(game)
            if player_id is not None:
                app.state.hub.broadcast(event_id)
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    msg = {}
                if not isinstance(msg, dict):
                    msg = {}
                if msg.get("type") == "ping":
                    conn.push({"type": "pong"})
                    continue
                if msg.get("type") != "cmd":
                    conn.push({"type": "error", "message": "неизвестный тип сообщения"})
                    continue
                cmd = str(msg.get("cmd", ""))
                args = msg.get("args") if isinstance(msg.get("args"), dict) else {}
                try:
                    if role == "host":
                        game.host(cmd, args)
                    elif role == "player":
                        if cmd == "submit_answer":
                            game.submit_answer(player_id, str(args.get("text", "")))
                        elif cmd == "accuse":
                            game.accuse(
                                player_id,
                                str(args.get("question_id", "")),
                                int(args.get("suspect_id", 0)),
                            )
                        elif cmd in ("mole_ready", "mole_skip"):
                            game.mole_done(player_id)
                        else:
                            raise RuleError(f"неизвестная команда: {cmd}")
                    else:
                        raise RuleError("ТВ только смотрит")
                except RuleError as e:
                    conn.push({"type": "error", "message": str(e)})
                except (TypeError, ValueError) as e:
                    conn.push({"type": "error", "message": f"неверные параметры: {e}"})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 — обрыв соединения не должен ронять сервер
            logger.exception("websocket handler failed")
        finally:
            if conn.sender_task is not None:
                conn.sender_task.cancel()
            app.state.hub.remove(event_id, conn)
            if player_id is not None:
                game.connected.discard(player_id)
            app.state.hub.broadcast(event_id)

    return app


app = create_app()
