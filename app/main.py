"""FastAPI-приложение: пути-роли, опрос HTML-фрагментов, POST-команды, QR, статика (дизайн v2.1)."""

import io
import logging
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import segno
from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import config, service
from . import game as G
from .config import get_settings
from .db import Database
from .render import build_view, render_fragment, templates
from .snapshot import write_snapshot

STATIC_DIR = Path(__file__).resolve().with_name("static")
log = logging.getLogger("spy_quiz")  # /frag: phase+version; LOG_LEVEL=DEBUG — каждый опрос


def qr_svg_response(url: str) -> Response:
    """QR как самостоятельный SVG-файл (с xmlns), чтобы он рисовался в <img src=...>."""
    buf = io.BytesIO()
    segno.make(url, error="m").save(
        buf, kind="svg", scale=10, border=2, dark="#121826", light="#ffffff"
    )
    return Response(
        content=buf.getvalue(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=300"},
    )


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        if not settings.host_key:  # случайный ключ при первом старте, хранится в data/host_key
            from dataclasses import replace

            settings = replace(settings, host_key=settings.resolve_host_key())
        if not logging.getLogger().handlers:  # uvicorn не настраивает корневой логгер
            logging.basicConfig(
                level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            )
        app.state.settings = settings
        app.state.db = Database(settings.data_dir / "game.db")
        # публичные копии картинок (токены вместо имён с логинами авторов)
        public_dir = settings.data_dir / "public"
        public_dir.mkdir(parents=True, exist_ok=True)
        app.router.routes = [r for r in app.router.routes if getattr(r, "name", "") != "public"]
        app.mount("/public", StaticFiles(directory=str(public_dir)), name="public")
        print(f"Адрес для QR (PUBLIC_URL): {settings.public_url}", flush=True)
        container = config.in_container()
        config.warn_if_loopback(settings.public_url, out=sys.stdout, container=container)
        if not os.environ.get("PUBLIC_URL") and not container:
            candidates = config.lan_candidates()
            if len(candidates) > 1:  # VPN и т.п.: подсказываем задать нужный адрес явно
                print(
                    "Возможные адреса для QR: "
                    + ", ".join(candidates)
                    + ". Если выбран не тот, задайте PUBLIC_URL=http://<нужный адрес>:"
                    + str(settings.port),
                    flush=True,
                )
        print(f"Админка: {settings.public_url}/admin/{settings.host_key}", flush=True)
        try:
            yield
        finally:
            app.state.db.close()

    app = FastAPI(title="ЧГК с кротами", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ---------- помощники ----------
    def settings():
        return app.state.settings

    def db() -> Database:
        return app.state.db

    def check_key(key: str) -> None:
        """Сравнение ключа ведущего за постоянное время (и без падения на не-ASCII)."""
        expected = settings().host_key or ""
        if not expected or not secrets.compare_digest(key.encode(), expected.encode()):
            raise HTTPException(403, "неверный ключ ведущего")

    def event(event_id: str) -> dict:
        # одно соединение SQLite на все потоки (команды — в threadpool, остальное — в event loop):
        # любой доступ к БД только под общим LOCK, иначе sqlite3.InterfaceError
        with G.LOCK:
            ev = db().get_event(event_id)
        if ev is None:
            raise HTTPException(404, "мероприятие не найдено")
        return ev

    def host_event(event_id: str, slug: str) -> dict:
        ev = event(event_id)
        expected = ev["host_slug"] or ""
        if not expected or not secrets.compare_digest(slug.encode(), expected.encode()):
            raise HTTPException(403, "ссылка ведущего недействительна")
        return ev

    def page(template: str, v: dict) -> HTMLResponse:
        html = templates.env.get_template(template).render(v=v)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    def fragment(v: dict, template: str, version: int | None) -> Response:
        """304, если версия не изменилась, иначе HTML-фрагмент.

        Каждый опрос логируется с phase+version (DEBUG): версия должна расти только на реальных
        изменениях, иначе клиенты перерисовываются впустую.
        """
        same = version is not None and version == v["version"]
        log.debug(
            "frag %s phase=%s version=%s client_v=%s -> %s",
            template,
            v["phase"],
            v["version"],
            version,
            "304" if same else "200",
        )
        if same:
            return Response(status_code=304)
        return HTMLResponse(render_fragment(template, v), headers={"Cache-Control": "no-store"})

    def unchanged(event_id: str, client_v: int | None) -> bool:
        """Быстрый путь опроса: версия та же и нет наступившего дедлайна/автошага.

        Читает только строку game под LOCK, без Game.load/build_view: если дата таймера ещё
        не наступила, медленный путь ничего не изменил бы, поэтому можно сразу отдать 304.
        """
        if client_v is None or client_v < 0:
            return False
        with G.LOCK:
            row = db().load_game(event_id)
        if not row or row.get("version") != client_v:
            return False
        now = time.time()
        phase = row.get("phase")
        deadline = row.get("deadline_ts")
        if phase == "Q_DISCUSS" and row.get("paused_left") is None and deadline and now >= deadline:
            return False
        if phase == "Q_ANSWER" and deadline and now >= deadline + G.ANSWER_GRACE:
            return False
        auto = row.get("auto_step_ts")
        return not (phase == "RECAP" and auto and now >= auto)

    def load_ticked(event_id: str) -> G.Game:
        """Загружает игру и продвигает фазу по дедлайну (ленивый tick)."""
        g = G.Game.load(db(), settings().events_dir, event_id)
        if g.tick():
            g.save(db(), bump=False)  # tick уже увеличил версию
            write_snapshot(settings(), g)  # для продолжения в резервном HTML
            log.info(
                "tick %s: phase=%s round=%s pos=%s version=%s",
                event_id,
                g.phase,
                g.round,
                g.pos,
                g.version,
            )
        return g

    def do_host(event_id: str, slug: str, cmd: str, args: dict, v_param: int | None) -> Response:
        with G.LOCK:
            host_event(event_id, slug)
            g = load_ticked(event_id)
            error = None
            try:
                G.host_command(db(), g, cmd, args)
            except service.RuleError as e:
                error = str(e)
            if error is None:
                write_snapshot(settings(), g)
            v = build_view(g, "host", settings(), error=error)
            return fragment(v, "_app_host.html", v_param if error is None else None)

    def do_player(
        event_id: str, login: str, action: str, args: dict, v_param: int | None
    ) -> Response:
        with G.LOCK:
            event(event_id)
            g = load_ticked(event_id)
            error = None
            try:
                if action == "answer":
                    G.submit_answer(db(), g, login, str(args.get("text", "")))
                elif action == "accuse":
                    G.accuse(
                        db(), g, login, int(args.get("question", 0)), str(args.get("suspect", ""))
                    )
                elif action == "skip":
                    G.skip(db(), g, login)
            except (service.RuleError, ValueError) as e:
                error = str(e)
            if error is None and action in ("accuse", "skip"):
                write_snapshot(settings(), g)
            if action == "answer":
                # ответ капитана не меняет версию: только статус, без перерисовки приложения
                html = render_fragment("_answer_status.html", {"error": error})
                return HTMLResponse(html, headers={"Cache-Control": "no-store"})
            v = build_view(g, "player", settings(), login=login, error=error)
            return fragment(v, "_app_player.html", v_param if error is None else None)

    # ---------- админка ----------
    @app.get("/admin/{key}", response_class=HTMLResponse)
    def admin(key: str):
        check_key(key)
        rows = []
        with G.LOCK:
            for ev in db().list_events():
                row = db().load_game(ev["id"]) or {}
                fb = settings().events_dir / ev["id"] / "fallback"
                rows.append(
                    {
                        "id": ev["id"],
                        "name": ev["name"],
                        "slug": ev["host_slug"],
                        "phase": row.get("phase") or "не начато",
                        "host_url": service.host_url(
                            settings().public_url, ev["id"], ev["host_slug"]
                        ),
                        "fallback": (fb / f"{ev['id']}_game.html").is_file(),
                    }
                )
        return page("admin.html", {"events": rows, "key": key})

    @app.post("/admin/{key}/create")
    def admin_create(key: str, id: str = Form(...), name: str = Form("")):
        check_key(key)
        with G.LOCK:
            try:
                service.create_event(
                    db(), settings().events_dir, id.strip().lower(), name.strip() or None
                )
            except service.RuleError as e:
                return RedirectResponse(f"/admin/{key}?error={e}", status_code=303)
            ev = db().get_event(id.strip().lower())
            assert ev is not None  # create_event только что вставил строку
            service.announce_host_link(settings().public_url, ev["id"], ev["host_slug"])
            from .fallback import ensure_fallback

            ensure_fallback(settings(), ev, db())
        return RedirectResponse(f"/admin/{key}", status_code=303)

    @app.post("/admin/{key}/mock")
    def admin_mock(key: str, id: str = Form("mock")):
        check_key(key)
        with G.LOCK:
            try:
                ev = service.create_mock_event(
                    db(), settings().events_dir, id.strip().lower() or "mock"
                )
            except service.RuleError as e:
                return RedirectResponse(f"/admin/{key}?error={e}", status_code=303)
            service.announce_host_link(settings().public_url, ev["id"], ev["host_slug"])
            from .fallback import ensure_fallback

            ensure_fallback(settings(), ev, db())
        return RedirectResponse(f"/admin/{key}", status_code=303)

    @app.post("/admin/{key}/{event_id}/reset")
    def admin_reset(key: str, event_id: str):
        check_key(key)
        with G.LOCK:
            event(event_id)
            service.reset_game(db(), event_id)
        return RedirectResponse(f"/admin/{key}", status_code=303)

    @app.post("/admin/{key}/{event_id}/delete")
    def admin_delete(key: str, event_id: str):
        check_key(key)
        with G.LOCK:
            service.delete_event(db(), settings().events_dir, event_id, settings().data_dir)
        return RedirectResponse(f"/admin/{key}", status_code=303)

    @app.post("/admin/{key}/{event_id}/fallback")
    def admin_fallback(key: str, event_id: str):
        check_key(key)
        with G.LOCK:
            from .fallback import ensure_fallback

            ensure_fallback(settings(), event(event_id), db(), force=True)
        return RedirectResponse(f"/admin/{key}", status_code=303)

    def fallback_file(event_id: str) -> FileResponse:
        from .fallback import ensure_fallback

        path = settings().events_dir / event_id / "fallback" / f"{event_id}_game.html"
        with G.LOCK:  # всегда пересобираем: состав, капитаны и вопросы — актуальные
            ensure_fallback(settings(), event(event_id), db(), force=True)
        return FileResponse(path, filename=f"{event_id}_game.html", media_type="text/html")

    @app.get("/admin/{key}/{event_id}/fallback/game.html")
    def admin_fallback_download(key: str, event_id: str):
        check_key(key)
        return fallback_file(event_id)

    # ---------- экраны ----------
    @app.get("/e/{event_id}/tv", response_class=HTMLResponse)
    def tv(event_id: str):
        with G.LOCK:
            event(event_id)
            g = load_ticked(event_id)
            v = build_view(g, "tv", settings())
            return page("tv.html", v)

    @app.get("/e/{event_id}/tv/frag")
    def tv_frag(event_id: str, v: int = -1):
        with G.LOCK:
            event(event_id)
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            return fragment(build_view(g, "tv", settings()), "_app_tv.html", v)

    @app.get("/e/{event_id}/h/{slug}", response_class=HTMLResponse)
    def host(event_id: str, slug: str):
        with G.LOCK:
            host_event(event_id, slug)
            g = load_ticked(event_id)
            return page("host.html", build_view(g, "host", settings()))

    @app.get("/e/{event_id}/h/{slug}/frag")
    def host_frag(event_id: str, slug: str, v: int = -1):
        with G.LOCK:
            host_event(event_id, slug)
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            return fragment(build_view(g, "host", settings()), "_app_host.html", v)

    @app.post("/e/{event_id}/h/{slug}/cmd/{cmd}")
    async def host_cmd(event_id: str, slug: str, cmd: str, request: Request, v: int = -1):
        form = {k: val for k, val in (await request.form()).items() if val not in (None, "")}
        return await run_in_threadpool(
            do_host, event_id, slug, cmd, form, v
        )  # LOCK и БД — вне event loop

    @app.get("/e/{event_id}/h/{slug}/totals.csv")
    def host_totals_csv(event_id: str, slug: str):
        """Итоги таблицей: «;», UTF-8 с BOM (Excel открывает кириллицу); только данные таблицы."""
        import csv
        import io

        from .render import _totals_view

        with G.LOCK:
            host_event(event_id, slug)
            g = load_ticked(event_id)
            if g.phase != "TOTALS":
                raise HTTPException(409, "итоги ещё не подведены")
            rows = _totals_view(g)["rows"]
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(["Игрок", "Команда", "Командные", "Личные", "Обвинения", "Сумма"])
        for r in rows:
            writer.writerow(
                [
                    r["login"],
                    r["team_name"],
                    r["team_points"],
                    r["personal"],
                    r["accusation"],
                    r["total"],
                ]
            )
        return Response(
            content=b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{event_id}_totals.csv"'},
        )

    @app.get("/e/{event_id}/h/{slug}/fallback/game.html")
    def host_fallback(event_id: str, slug: str):
        host_event(event_id, slug)
        return fallback_file(event_id)

    @app.get("/e/{event_id}/h/{slug}/fallback/state.json")
    def host_state(event_id: str, slug: str):
        """Снимок состояния для продолжения игры в резервном HTML (пишется после каждой команды)."""
        from .snapshot import snapshot_path

        host_event(event_id, slug)
        with G.LOCK:
            load_ticked(event_id)  # дотянуть фазу по дедлайну и записать снимок
        path = snapshot_path(settings(), event_id)
        if not path.is_file():
            raise HTTPException(404, "снимок состояния ещё не создан")
        return FileResponse(path, filename=f"{event_id}_state.json", media_type="application/json")

    @app.post("/e/{event_id}/h/{slug}/fallback")
    def host_fallback_regen(event_id: str, slug: str):
        host_event(event_id, slug)
        with G.LOCK:
            from .fallback import ensure_fallback

            ensure_fallback(settings(), event(event_id), db(), force=True)
        return RedirectResponse(f"/e/{event_id}/h/{slug}", status_code=303)

    @app.get("/e/{event_id}/join", response_class=HTMLResponse)
    def join_page(event_id: str, error: str = ""):
        with G.LOCK:
            ev = event(event_id)
            return page(
                "join.html", {"event_name": ev["name"], "event_id": event_id, "error": error}
            )

    @app.post("/e/{event_id}/join")
    def join(event_id: str, login: str = Form(...)):
        with G.LOCK:
            event(event_id)
            g = load_ticked(event_id)
            try:
                g.join(db(), login.strip())
            except service.RuleError as e:
                return RedirectResponse(f"/e/{event_id}/join?error={e}", status_code=303)
        return RedirectResponse(f"/e/{event_id}/p/{login.strip().lower()}", status_code=303)

    @app.get("/e/{event_id}/p/{login}", response_class=HTMLResponse)
    def player(event_id: str, login: str):
        with G.LOCK:
            event(event_id)
            g = load_ticked(event_id)
            if g.player(login) is None:
                return RedirectResponse(f"/e/{event_id}/join", status_code=303)
            return page("player.html", build_view(g, "player", settings(), login=login))

    @app.get("/e/{event_id}/p/{login}/frag")
    def player_frag(event_id: str, login: str, v: int = -1):
        with G.LOCK:
            event(event_id)
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            if g.player(login) is None:
                raise HTTPException(404)
            return fragment(build_view(g, "player", settings(), login=login), "_app_player.html", v)

    @app.post("/e/{event_id}/p/{login}/answer")
    async def player_answer(event_id: str, login: str, request: Request, v: int = -1):
        form = await request.form()
        return await run_in_threadpool(do_player, event_id, login, "answer", dict(form), v)

    @app.post("/e/{event_id}/p/{login}/accuse")
    async def player_accuse(event_id: str, login: str, request: Request, v: int = -1):
        form = await request.form()
        return await run_in_threadpool(do_player, event_id, login, "accuse", dict(form), v)

    @app.post("/e/{event_id}/p/{login}/skip")
    def player_skip(event_id: str, login: str, v: int = -1):
        return do_player(event_id, login, "skip", {}, v)

    # ---------- QR и картинки ----------
    @app.get("/e/{event_id}/qr/join.svg")
    def qr_join(event_id: str):
        event(event_id)
        return qr_svg_response(settings().join_url(event_id))

    @app.get("/e/{event_id}/qr/host.svg")
    def qr_host(event_id: str):
        ev = event(event_id)
        return qr_svg_response(service.host_url(settings().public_url, event_id, ev["host_slug"]))

    return app


app = create_app()
