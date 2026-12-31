"""FastAPI-приложение: пути-роли, опрос HTML-фрагментов, POST-команды, QR, статика (дизайн v2.1)."""

import io
import logging
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager, suppress
from html import escape
from pathlib import Path
from urllib.parse import quote

import segno
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import accounts as A
from . import config, exports, service, transfer
from . import game as G
from . import intake as I
from .config import Settings, get_settings
from .db import Database
from .fallback import ensure_fallback, read_draft_info
from .preview import (
    PreviewError,
    build_preview_data,
    build_test_kit,
    placeholder_response,
    render_step,
    step_view,
)
from .preview import steps as preview_steps
from .render import build_view, render_fragment, templates
from .sanitize import sanitize_html
from .snapshot import write_snapshot
from .textutil import lines_to_list_html, md_to_html

STATIC_DIR = Path(__file__).resolve().with_name("static")
log = logging.getLogger("spy_quiz")  # /frag: phase+version; LOG_LEVEL=DEBUG — каждый опрос


async def read_limited(upload, limit: int, message: str) -> bytes:
    """Читает загрузку чанками не более limit байт; при превышении — 413."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, message)
        chunks.append(chunk)
    return b"".join(chunks)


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
        config.warn_if_loopback(settings.public_url)
        if not settings.admin_configured:
            log.warning("ADMIN_USERNAME/ADMIN_PASSWORD не заданы — админка будет отвечать 503")
        print(f"Админка: {settings.public_url}/admin", flush=True)
        try:
            yield
        finally:
            app.state.db.close()

    initial = Settings.from_env()
    app = FastAPI(title="ЧГК с кротами", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=initial.resolve_secret_key(),
        session_cookie="spyquiz_session",
        max_age=12 * 60 * 60,
        same_site="lax",
        https_only=initial.public_url.startswith("https://"),
    )
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ---------- помощники ----------
    def settings():
        return app.state.settings

    def db() -> Database:
        return app.state.db

    def event(event_id: str) -> dict:
        # одно соединение SQLite на все потоки (команды — в threadpool, остальное — в event loop):
        # любой доступ к БД только под общим LOCK, иначе sqlite3.InterfaceError
        with G.LOCK:
            ev = db().get_event(event_id)
        if ev is None:
            raise HTTPException(404, "мероприятие не найдено")
        return ev

    def page(template: str, v: dict, status_code: int = 200) -> HTMLResponse:
        html = templates.env.get_template(template).render(v=v)
        return HTMLResponse(html, status_code=status_code, headers={"Cache-Control": "no-store"})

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
        g = G.Game.load(db(), settings().events_dir, event_id, admin_login=admin_login_name())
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

    def load_ticked_ready(event_id: str) -> G.Game:
        """Игра для скачиваемых ответов (CSV/state.json): без questions.json — 409, а не 500."""
        try:
            return load_ticked(event_id)
        except service.RuleError as e:
            raise HTTPException(409, "Вопросы ещё собираются") from e

    def host_view(g: G.Game, user: str | None, event_id: str, error: str | None = None) -> dict:
        """Представление пульта ведущего — одно для страницы, опроса, команд и regen fallback.

        login=user обязателен: от него зависит блок «Ваш выбор крота» (v.me) для ведущего-игрока.
        """
        return build_view(
            g,
            "host",
            settings(),
            login=user,
            error=error,
            base=f"/e/{event_id}/host",
            frag_url=f"/e/{event_id}/host/frag",
            cmd_url=f"/e/{event_id}/host/cmd",
        )

    def do_host_core(
        event_id: str, cmd: str, args: dict, v_param: int | None, ctx: dict
    ) -> Response:
        with G.LOCK:
            g = load_ticked(event_id)
            error = None
            try:
                G.host_command(db(), g, cmd, args)
            except service.RuleError as e:
                error = str(e)
            if error is None:
                write_snapshot(settings(), g)
            v = host_view(g, ctx["user"], event_id, error)
            v.update(ctx)
            return fragment(v, "_app_host.html", v_param if error is None else None)

    def do_player(
        event_id: str, login: str, action: str, args: dict, v_param: int | None, ctx: dict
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
            if action in ("accuse", "skip") and str(args.get("status", "")) == "1":
                # ведущий-игрок: небольшой статус-фрагмент в контейнер блока, а не весь #app пульта
                done = None
                if error is None:
                    acc = g.accused_this_round(login)
                    done = (
                        {"accused": acc.suspect}
                        if acc
                        else ("skipped" if g.skipped_this_round(login) else None)
                    )
                return HTMLResponse(
                    render_fragment("_mole_status.html", {"error": error, "done": done}),
                    headers={"Cache-Control": "no-store"},
                )
            if action == "answer":
                # ответ капитана не меняет версию: только статус, без перерисовки приложения
                html = render_fragment("_answer_status.html", {"error": error})
                return HTMLResponse(html, headers={"Cache-Control": "no-store"})
            v = build_view(
                g,
                "player",
                settings(),
                login=login,
                error=error,
                base=f"/e/{event_id}/play",
                frag_url=f"/e/{event_id}/play/frag",
                cmd_url=f"/e/{event_id}/play",
            )
            v.update(ctx)
            return fragment(v, "_app_player.html", v_param if error is None else None)

    @app.get("/healthz")
    def healthz():
        """Проверка живости для Docker HEALTHCHECK: без обращения к БД."""
        return Response("ok", media_type="text/plain")

    # ---------- главная и вход участника (ТЗ 4.3, 6) ----------
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, next: str = ""):
        user = current_user(request)
        if not user:
            return page("login.html", user_view(request, next=safe_user_next(next), error=""))
        cards = []
        with G.LOCK:
            memberships = {m["event_id"]: m for m in db().list_user_memberships(user)}
            ids = list(memberships)
            for ev in db().list_events():  # ведущий (в т.ч. админ без host_login) видит событие
                if ev["id"] not in memberships and is_host(request, ev):
                    ids.append(ev["id"])
            for event_id in ids:
                ev = db().get_event(event_id)
                if ev is None:
                    continue
                row = db().load_game(event_id) or {}
                phase = row.get("phase") or "SETUP"
                m = memberships.get(event_id)
                cards.append(
                    {
                        "id": event_id,
                        "name": ev["name"],
                        "status": event_status(ev, phase, len(db().list_memberships(event_id))),
                        "phase": phase,
                        "intake_open": bool(ev.get("intake_open")),
                        "count": db().count_questions(event_id, user) if m else 0,
                        "min": int(m["min_questions"]) if m else 0,
                        "max": int(m["max_questions"]) if m else 0,
                        "is_host": is_host(request, ev),
                        "is_member": m is not None,
                    }
                )
        return page("home.html", user_view(request, events=cards, title="Мои мероприятия"))

    @app.post("/login")
    def user_login(
        request: Request,
        login: str = Form(""),
        password: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
        next: str = Form("/"),
    ):
        check_csrf(request, csrf)
        login_norm = A.normalize_login(login)
        key = f"user:{client_ip(request)}:{login_norm}"
        if login_blocked(key):
            return page(
                "login.html",
                user_view(
                    request,
                    error="Слишком много попыток, подождите минуту",
                    next=safe_user_next(next),
                ),
                status_code=429,
            )
        # Единый вход: админ — обычный пользователь с логином ADMIN_USERNAME; его пароль
        # сверяется с ADMIN_PASSWORD из .env (хэш в users синхронизируется), остальные — по БД.
        admin_login = admin_login_name()
        if admin_login and login_norm == admin_login:
            ok = settings().admin_configured and secrets.compare_digest(
                password.encode(), (settings().admin_password or "").encode()
            )
            if ok:
                with G.LOCK:
                    A.ensure_admin_user(db(), login_norm, settings().admin_password or "")
        else:
            with G.LOCK:
                user = db().get_user(login_norm)
            ok = A.verify_password(password, user["password_hash"] if user else None)
        if not ok:
            login_failed(key)
            return page(
                "login.html",
                user_view(request, error="Неверный логин или пароль.", next=safe_user_next(next)),
                status_code=401,
            )
        login_ok(key)
        rotate_session(request)  # смена идентичности: сессия очищается, CSRF перевыпускается
        request.session["user"] = login_norm
        return RedirectResponse(safe_user_next(next), status_code=303)

    @app.post("/logout")
    def user_logout(request: Request, csrf: str = Form("", alias="_csrf")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    # ---------- общие проверки ----------
    class UserLoginRequired(Exception):
        def __init__(self, next_url: str):
            self.next_url = next_url

    @app.exception_handler(UserLoginRequired)
    async def _user_login_required(request: Request, exc: UserLoginRequired):
        return RedirectResponse(f"/?next={quote(exc.next_url, safe='/')}", status_code=303)

    def admin_login_name() -> str:
        return (settings().admin_username or "").lower()

    def rotate_session(request: Request) -> None:
        """Смена идентичности: сессия очищается, CSRF-токен перевыпускается."""
        request.session.clear()
        request.session["csrf_token"] = secrets.token_urlsafe(32)

    def is_admin(request: Request) -> bool:
        """Админ — вошедший пользователь с логином ADMIN_USERNAME (права вычисляются на запрос:
        смена ADMIN_USERNAME в .env сразу лишает прав прежнего логина)."""
        return bool(settings().admin_configured) and current_user(request) == admin_login_name()

    def is_host(request: Request, ev: dict) -> bool:
        """Ведущий мероприятия: назначенный host_login или админ (по умолчанию)."""
        user = current_user(request)
        if ev.get("host_login") and user and user == ev["host_login"]:
            return True
        return is_admin(request)

    def nav_context(request: Request) -> dict:
        """Данные шапки: кто вошёл, CSRF, админ ли (ссылка «В админку»)."""
        return {
            "user": current_user(request),
            "csrf": csrf_token(request),
            "is_admin": is_admin(request),
        }

    def csrf_token(request: Request) -> str:
        token = request.session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            request.session["csrf_token"] = token
        return token

    def check_csrf(request: Request, token: str | None = None) -> None:
        """Единый CSRF для всех POST: заголовок X-CSRF-Token или поле _csrf."""
        expected = request.session.get("csrf_token") or ""
        provided = request.headers.get("x-csrf-token") or (token or "")
        if (
            not expected
            or not provided
            or not secrets.compare_digest(provided.encode(), expected.encode())
        ):
            raise HTTPException(403, "неверный CSRF-токен")

    def flash(request: Request, text: str, kind: str = "ok") -> None:
        request.session.setdefault("_flash", []).append({"text": text, "kind": kind})

    def admin_view(request: Request, **kwargs) -> dict:
        v = dict(kwargs)
        v["csrf"] = csrf_token(request)
        v["admin_username"] = (settings().admin_username or "").lower()
        v["flash"] = request.session.pop("_flash", [])
        return v

    # ---------- аккаунты участников (ТЗ 4, 6) ----------
    def current_user(request: Request) -> str | None:
        return request.session.get("user") or None

    def user_view(request: Request, **kwargs) -> dict:
        v = dict(kwargs)
        v["csrf"] = csrf_token(request)
        v["user"] = current_user(request)
        v["is_admin"] = is_admin(request)
        v["admin_username"] = settings().admin_username or ""
        v["flash"] = request.session.pop("_flash", [])
        return v

    def wants_html_error(request: Request) -> bool:
        """Страница ошибки вместо JSON: браузерный запрос (не htmx/fetch, не опрос /frag)."""
        if request.headers.get("hx-request") == "true":
            return False
        if request.headers.get("x-requested-with") == "fetch":
            return False
        if request.url.path.endswith("/frag"):
            return False
        return "text/html" in request.headers.get("accept", "")

    ERROR_TITLES = {
        400: "Некорректный запрос",
        401: "Нужен вход",
        403: "Доступ запрещён",
        404: "Не найдено",
        405: "Не поддерживается",
        409: "Сейчас нельзя",
        413: "Файл слишком большой",
        422: "Некорректные данные",
        429: "Слишком много попыток",
        500: "Ошибка сервера",
        503: "Недоступно",
    }

    def error_message(request: Request, detail: str) -> str:
        """Человеческие тексты для типовых ошибок (остальные — как есть)."""
        event_id = request.path_params.get("event_id", "")
        detail = detail or ""
        if "questions.json не найден" in detail or "questions.json:" in detail:
            return (
                "Вопросы ещё собираются: резервный комплект создаётся после закрытия приёма "
                "вопросов (кнопка «Остановить приём»)."
            )
        if "приём вопросов ещё открыт" in detail:
            link = f"/e/{event_id}/questions" if event_id else "/"
            return f'Приём вопросов ещё идёт, заполните вопросы: <a href="{link}">к вопросам</a>.'
        if "вы не участник" in detail:
            return "Вас нет в списке участников этого мероприятия. Обратитесь к организатору."
        if "итоги ещё не подведены" in detail:
            return "Итоги ещё не готовы."
        if "вы не ведущий" in detail:
            return "Пульт доступен ведущему мероприятия и администратору."
        return escape(detail)

    def error_page(request: Request, status_code: int, detail: str) -> HTMLResponse:
        message = error_message(request, detail)
        if status_code == 422:
            message = "Проверьте поля формы: некоторые данные заполнены неверно."
        return page(
            "error.html",
            {
                "title": ERROR_TITLES.get(status_code, f"Ошибка {status_code}"),
                "status_code": status_code,
                "message": message,
                "user": current_user(request),
                "next": request_target(request) if status_code in (401, 403) else "",
                "csrf": csrf_token(request),
                "is_admin": is_admin(request),
            },
            status_code=status_code,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if wants_html_error(request) and exc.status_code not in (301, 302, 303, 304):
            return error_page(request, exc.status_code, str(exc.detail))
        return JSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        if wants_html_error(request):
            return error_page(request, 422, "")
        return JSONResponse({"detail": exc.errors()}, status_code=422)

    def login_redirect(request: Request) -> HTTPException:
        """Для htmx: 401 с HX-Redirect на вход (целая страница, а не фрагмент в #app)."""
        # после входа человек попадает на страницу, а не на URL опроса
        path = (
            request.url.path[: -len("/frag")]
            if request.url.path.endswith("/frag")
            else request.url.path
        )
        return HTTPException(
            401, "Требуется вход", headers={"HX-Redirect": f"/?next={quote(path, safe='/')}"}
        )

    def safe_user_next(value: str) -> str:
        """Только относительный путь без // и обратных слешей (защита от открытого редиректа)."""
        if not value or not value.startswith("/") or value.startswith("//"):
            return "/"
        if "\\" in value or "\n" in value or "\r" in value:
            return "/"
        return value

    def questions_missing(event_id: str) -> bool:
        with G.LOCK:
            ev = db().get_event(event_id)
        return bool(ev and not (settings().events_dir / event_id / "questions.json").is_file())

    def collecting_page(event_id: str, request: Request | None = None) -> HTMLResponse:
        with G.LOCK:
            ev = db().get_event(event_id) or {"name": event_id}
        v: dict = {
            "event_name": ev["name"],
            "event_id": event_id,
            "title": "Вопросы ещё собираются",
        }
        if request is not None:
            v["flash"] = request.session.pop("_flash", [])
        return page("collecting.html", v)

    def questions_not_ready(event_id: str) -> bool:
        """questions.json нет или не читается: экраны показывают «Вопросы ещё собираются»."""
        if questions_missing(event_id):
            return True
        try:
            service.event_data(settings().events_dir, db().get_event(event_id) or {})
        except service.RuleError:
            return True
        return False

    def request_target(request: Request) -> str:
        query = request.url.query
        return request.url.path + (f"?{query}" if query else "")

    def require_member(request: Request, event_id: str) -> tuple[dict, str]:
        """Участник accounts-мероприятия: сессия + запись в memberships."""
        user = current_user(request)
        if not user:
            if request.headers.get("HX-Request") == "true":
                # опрос не должен подставлять страницу входа внутрь #app — редирект целиком
                raise login_redirect(request)
            raise UserLoginRequired(request_target(request))
        with G.LOCK:
            ev = event(event_id)
            member = db().get_membership(event_id, user)
        if member is None:
            raise HTTPException(403, "вы не участник этого мероприятия")
        return ev, user

    def host_session_allowed(request: Request, ev: dict) -> bool:
        return is_host(request, ev)

    def bump_game_version(event_id: str) -> None:
        """Повышает версию игры, чтобы опрос ведущего/ТВ получил новое лобби."""
        with G.LOCK:
            row = db().load_game(event_id) or {}
            db().save_game(
                event_id,
                phase=row.get("phase") or "SETUP",
                round=row.get("round"),
                pos=row.get("pos"),
                step=row.get("step") or 0,
                deadline_ts=row.get("deadline_ts"),
                paused_left=row.get("paused_left"),
                auto_step_ts=row.get("auto_step_ts"),
                version=int(row.get("version") or 0) + 1,
            )

    def activate_member(event_id: str, login: str) -> None:
        """Участник сразу становится активным игроком (при добавлении в SETUP)."""
        with G.LOCK:
            if db_player(event_id, login) is None:
                db().upsert_player(event_id, login)
                bump_game_version(event_id)

    def db_player(event_id: str, login: str) -> dict | None:
        row = db().get_player(event_id, login)
        return row

    def ensure_player(g: G.Game, login: str) -> bool:
        """Игрок появляется один раз при первом входе в SETUP; на идущей игре — False.

        Вызывается под LOCK: создание игрока повышает версию через g.save, без лишнего чтения
        всех игроков на каждом опросе.
        """
        if db_player(g.event["id"], login) is not None:
            return True
        if g.phase != "SETUP":
            return False
        db().upsert_player(g.event["id"], login)
        g.players.append(G.Player(login))
        g.save(db())
        return True

    def accounts_members(event_id: str) -> list[dict]:
        """Участники с числом вопросов и ролью ведущего — для таблицы админки."""
        with G.LOCK:
            return _accounts_members(event_id)

    def _accounts_members(event_id: str) -> list[dict]:
        rows = []
        with_images = {
            a["author"]: a["with_question_image"]
            for a in db().question_stats(event_id)["by_author"]
        }
        for m in db().list_memberships(event_id):
            count = db().count_questions(event_id, m["login"])
            rows.append(
                {
                    **m,
                    "min": int(m["min_questions"]),
                    "max": int(m["max_questions"]),
                    "count": count,
                    "with_question_image": with_images.get(m["login"], 0),
                    "below_min": count < int(m["min_questions"]),
                    "is_host": False,
                }
            )
        ev = db().get_event(event_id)
        if ev and ev.get("host_login"):
            for r in rows:
                r["is_host"] = r["login"] == ev["host_login"]
        return rows

    def event_status(
        ev: dict, phase: str, members_count: int | None = None, questions: int = 0
    ) -> str:
        if not members_count:
            return "Подготовка"
        if ev.get("intake_open"):
            return "Сбор вопросов"
        if phase == "SETUP":
            return "Приём закрыт"
        if phase == "TOTALS":
            return "Завершено"
        return "Игра"

    def question_form_values(q: dict | None = None) -> dict:
        if q:
            return {
                "question_md": q["question_md"],
                "answer_md": q["answer_md"],
                "accepted_md": q["accepted_md"],
                "comment_md": q["comment_md"],
                "time_sec": "" if q["time_sec"] is None else str(q["time_sec"]),
            }
        return {
            "question_md": "",
            "answer_md": "",
            "accepted_md": "",
            "comment_md": "",
            "time_sec": "",
        }

    def _process_question_sync(
        event_id: str,
        author: str,
        existing: dict | None,
        raw: dict,
        q_data: bytes | None,
        q_name: str,
        a_data: bytes | None,
        a_name: str,
    ) -> tuple[dict, str | None, list[str], list[str]]:
        """Проверка полей и картинок; возвращает (поля, ошибка, новые файлы, старые к удалению)."""
        try:
            fields = {
                "question_md": I.md_field(
                    raw.get("question_md"),
                    service.QUESTION_MD_LIMITS["question_md"],
                    "Текст вопроса",
                    required=True,
                ),
                "answer_md": I.md_field(
                    raw.get("answer_md"),
                    service.QUESTION_MD_LIMITS["answer_md"],
                    "Ответ",
                    required=True,
                ),
                "accepted_md": I.md_field(
                    raw.get("accepted_md"),
                    service.QUESTION_MD_LIMITS["accepted_md"],
                    "Зачётные ответы",
                ),
                "comment_md": I.md_field(
                    raw.get("comment_md"),
                    service.QUESTION_MD_LIMITS["comment_md"],
                    "Комментарий",
                ),
                "time_sec": I.parse_time_sec(raw.get("time_sec")),
            }
        except I.IntakeError as e:
            return {}, str(e), [], []
        old_q = (existing or {}).get("question_image")
        old_a = (existing or {}).get("answer_image")
        saved: list[str] = []
        to_delete: list[str] = []
        try:
            if q_data is not None:
                cleaned, ext = I.validate_image(q_name, q_data)
                I.check_quota(
                    settings(),
                    event_id,
                    author,
                    len(cleaned),
                    replace=[old_q] if old_q else [],
                )
                rel = I.save_upload(settings(), event_id, author, cleaned, ext)
                saved.append(rel)
                fields["question_image"] = rel
                if old_q:
                    to_delete.append(old_q)
            elif raw.get("remove_question_image"):
                fields["question_image"] = None
                if old_q:
                    to_delete.append(old_q)
            else:
                fields["question_image"] = old_q
            if a_data is not None:
                cleaned, ext = I.validate_image(a_name, a_data)
                I.check_quota(
                    settings(),
                    event_id,
                    author,
                    len(cleaned),
                    replace=[old_a] if old_a else [],
                )
                rel = I.save_upload(settings(), event_id, author, cleaned, ext)
                saved.append(rel)
                fields["answer_image"] = rel
                if old_a:
                    to_delete.append(old_a)
            elif raw.get("remove_answer_image"):
                fields["answer_image"] = None
                if old_a:
                    to_delete.append(old_a)
            else:
                fields["answer_image"] = old_a
        except I.IntakeError as e:
            for rel in saved:
                I.delete_upload(settings(), rel)
            return {}, str(e), [], []
        return fields, None, saved, to_delete

    def _safe_count(event_id: str, login: str) -> int:
        with G.LOCK:
            return db().count_questions(event_id, login)

    def _question_error_page(
        request: Request,
        ev: dict,
        m: dict,
        form: dict,
        error: str,
        q: dict | None = None,
    ) -> HTMLResponse:
        return page(
            "question_form.html",
            user_view(
                request,
                event=ev,
                membership=m,
                q=q,
                form=form,
                error=error,
                count=_safe_count(ev["id"], request.session.get("user") or ""),
                min_questions=int(m["min_questions"]),
                max_questions=int(m["max_questions"]),
                q_image_url=I.upload_url(ev["id"], (q or {}).get("question_image")),
                a_image_url=I.upload_url(ev["id"], (q or {}).get("answer_image")),
                title="Вопрос",
            ),
            status_code=400,
        )

    def _save_question(
        request: Request,
        ev: dict,
        m: dict,
        user: str,
        existing: dict | None,
        idx: int,
        raw: dict,
        q_data: bytes | None,
        q_name: str,
        a_data: bytes | None,
        a_name: str,
        message: str,
    ) -> Response:
        fields, error, saved, to_delete = _process_question_sync(
            ev["id"], user, existing, raw, q_data, q_name, a_data, a_name
        )
        if error:
            form = question_form_values(existing)
            form.update(
                {
                    "question_md": raw.get("question_md", ""),
                    "answer_md": raw.get("answer_md", ""),
                    "accepted_md": raw.get("accepted_md", ""),
                    "comment_md": raw.get("comment_md", ""),
                    "time_sec": raw.get("time_sec", ""),
                }
            )
            return _question_error_page(request, ev, m, form, error, existing)
        try:
            db().upsert_question(ev["id"], user, idx, **fields)
        except Exception:
            for rel in saved:
                I.delete_upload(settings(), rel)
            raise
        for rel in to_delete:
            I.delete_upload(settings(), rel)
        flash(request, message, "ok")
        return RedirectResponse(f"/e/{ev['id']}/questions", status_code=303)

    def require_admin(request: Request) -> None:
        """Админка: гость идёт на вход (с путём), вошедший не-админ получает 403 «Нет доступа»."""
        if not settings().admin_configured:
            raise HTTPException(
                503, "Админка не настроена: задайте ADMIN_USERNAME и ADMIN_PASSWORD."
            )
        if not current_user(request):
            if request.headers.get("HX-Request") == "true":
                raise login_redirect(request)
            raise UserLoginRequired(request_target(request))
        if not is_admin(request):
            raise HTTPException(403, "Нет доступа: требуется учётная запись администратора")

    throttle = A.LoginThrottle()

    def client_ip(request: Request) -> str:
        if settings().trust_proxy:
            xff = request.headers.get("x-forwarded-for")
            if xff:
                return xff.split(",")[0].strip()
        return request.client.host if request.client else "?"

    def login_blocked(key: str) -> bool:
        return throttle.blocked(key)

    def login_failed(key: str) -> None:
        throttle.failed(key)

    def login_ok(key: str) -> None:
        throttle.ok(key)

    @app.get("/admin/login", response_class=HTMLResponse)
    def admin_login_legacy():
        """Отдельного входа в админку нет: админ входит на "/" — редирект для старых закладок."""
        return RedirectResponse("/?next=/admin", status_code=303)

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def admin_events(request: Request):
        with G.LOCK:
            events = []
            for ev in db().list_events():
                row = db().load_game(ev["id"]) or {}
                authors = questions = warnings = 0
                rounds_count = 0
                round_sizes: list[int] = []
                members = accounts_members(ev["id"])
                questions = sum(m["count"] for m in members)
                authors = len({m["login"] for m in members if m["count"]})
                try:
                    data = service.event_data(settings().events_dir, ev)
                    authors, questions, warnings = (
                        len(data.authors),
                        len(data.questions),
                        len(data.warnings),
                    )
                    rounds_count = len(data.rounds)
                    round_sizes = [len(rnd) for rnd in data.rounds]
                except Exception:  # noqa: BLE001 — карточка не должна падать из-за битого questions.json
                    pass
                fb = settings().events_dir / ev["id"] / "fallback" / f"{ev['id']}_game.html"
                events.append(
                    {
                        "id": ev["id"],
                        "name": ev["name"],
                        "phase": row.get("phase") or "SETUP",
                        "authors": authors,
                        "questions": questions,
                        "warnings": warnings,
                        "rounds_count": rounds_count,
                        "round_sizes": round_sizes,
                        "fallback": fb.is_file(),
                        "is_mock": bool(ev["is_mock"]),
                        "managed": bool(ev["managed"]),
                        "status": event_status(
                            ev, row.get("phase") or "SETUP", len(members), questions
                        ),
                    }
                )
        return page("admin_events.html", admin_view(request, events=events, title="Мероприятия"))

    @app.get(
        "/admin/events/{event_id}",
        response_class=HTMLResponse,
        dependencies=[Depends(require_admin)],
    )
    def admin_event(request: Request, event_id: str, tab: str = "overview"):
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            phase = row.get("phase") or "SETUP"
            if tab == "presentations":
                tab = "questions"
            data = None
            authors = questions = 0
            warnings: list[dict] = []
            round_sizes: list[int] = []
            members: list[dict] = []
            members = accounts_members(event_id)
            questions = sum(m["count"] for m in members)
            authors = len({m["login"] for m in members if m["count"]})
            try:
                data = service.event_data(settings().events_dir, ev)
                round_sizes = [len(rnd) for rnd in data.rounds]
            except Exception:  # noqa: BLE001 — до сборки questions.json ещё нет
                data = None
            fallback = (
                settings().events_dir / event_id / "fallback" / f"{event_id}_game.html"
            ).is_file()
            questions_ready = (settings().events_dir / event_id / "questions.json").is_file()
            preview_info: dict = {}
            if tab == "preview":
                try:
                    pd = build_preview_data(settings(), db(), ev)
                    preview_info = {
                        "ok": True,
                        "questions": len(pd.data.questions),
                        "rounds": pd.rounds,
                        "authors": len(pd.data.authors),
                        "skipped": pd.skipped,
                        "fake_players": pd.fake_players,
                        "steps": len(preview_steps(pd)),
                    }
                except PreviewError as e:
                    preview_info = {"ok": False, "error": str(e)}
            draft_info = (
                read_draft_info(settings().events_dir, event_id)
                if ev.get("intake_open") or not questions_ready
                else None
            )
            rules = service.rules_text(settings().events_dir, event_id)
            snapshot = (
                settings().events_dir / event_id / "fallback" / f"{event_id}_state.json"
            ).is_file()
            status = event_status(ev, phase, len(members), questions)
            below_min = sum(1 for m in members if m["below_min"])
            q_stats = db().question_stats(event_id)
            if not members:
                next_step = "Добавьте участников"
            elif ev.get("intake_open"):
                next_step = "Закройте приём и соберите вопросы"
            elif phase == "SETUP":
                next_step = "Откройте пульт ведущего"
            else:
                next_step = "Игра идёт"
        return page(
            "admin_event.html",
            admin_view(
                request,
                event=ev,
                phase=phase,
                status=status,
                tab=tab,
                data=data,
                authors=authors,
                questions=questions,
                warnings=warnings,
                rounds_count=len(round_sizes),
                round_sizes=round_sizes,
                fallback=fallback,
                questions_ready=questions_ready,
                draft_info=draft_info,
                preview_info=preview_info,
                rules=rules,
                rules_html=md_to_html(rules),
                snapshot=snapshot,
                members=members,
                all_users=db().list_users(),
                member_logins={m["login"] for m in members},
                intake_open=bool(ev.get("intake_open")),
                below_min=below_min,
                q_stats=q_stats,
                next_step=next_step,
                host_login=ev.get("host_login") or "",
                round_mode=ev.get("round_mode") or "by_order",
                title=ev["name"],
            ),
        )

    @app.post("/admin/mock")
    def admin_mock(request: Request, id: str = Form("mock"), csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            try:
                ev = service.setup_demo_event(
                    settings(), db(), id.strip().lower() or "mock", 4, 4, 2
                )
            except service.RuleError as e:
                flash(request, str(e), "bad")
                return RedirectResponse("/admin", status_code=303)
            rows = [
                {"login": f"u{i}", "password": "1234", "status": "created"} for i in range(1, 5)
            ]
            return page(
                "admin_members_created.html",
                admin_view(
                    request,
                    event=ev,
                    rows=rows,
                    note="Демо: логины u1…u4, пароль 1234.",
                    title="Демо создано",
                ),
            )

    @app.post("/admin/events/{event_id}/reset")
    def admin_reset(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            event(event_id)
            row = db().load_game(event_id) or {}
            db().clear_game(event_id)
            db().save_game(
                event_id,
                phase="SETUP",
                round=None,
                pos=None,
                step=0,
                deadline_ts=None,
                paused_left=None,
                auto_step_ts=None,
                version=int(row.get("version") or 0) + 1,
            )
        flash(request, "Игра сброшена", "ok")
        return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

    @app.post("/admin/events/{event_id}/delete")
    def admin_delete(
        request: Request,
        event_id: str,
        csrf: str = Form("", alias="_csrf"),
        confirm_id: str = Form(""),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        if confirm_id != event_id:
            flash(request, "Для удаления введите id мероприятия", "bad")
            return RedirectResponse(f"/admin/events/{event_id}", status_code=303)
        with G.LOCK:
            service.delete_event(db(), settings().events_dir, event_id, settings().data_dir)
        flash(request, "Мероприятие удалено", "ok")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/events/{event_id}/fallback")
    def admin_fallback(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            try:
                # во время сбора вопросов собирается черновик из готовых вопросов
                exports.regenerate_fallback(settings(), db(), ev)
            except service.RuleError as e:
                flash(request, f"Комплект не создан: {e}", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=fallback", status_code=303)
        flash(request, "Резервный комплект пересоздан", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=fallback", status_code=303)

    @app.get("/admin/events/{event_id}/totals.csv", dependencies=[Depends(require_admin)])
    def admin_totals_csv(event_id: str):
        with G.LOCK:
            event(event_id)
            g = load_ticked_ready(event_id)
            if g.phase != "TOTALS":
                raise HTTPException(409, "итоги ещё не подведены")
            data = exports.totals_csv(g)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{event_id}_totals.csv"'},
        )

    @app.get("/admin/events/{event_id}/state.json", dependencies=[Depends(require_admin)])
    def admin_state_json(event_id: str):
        with G.LOCK:
            event(event_id)
            load_ticked_ready(event_id)
            return exports.state_response(settings(), event_id)

    @app.get("/admin/new", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def admin_new_page(request: Request):
        return page("admin_new.html", admin_view(request, title="Новое мероприятие", report=None))

    @app.post("/admin/new")
    def admin_new_event(
        request: Request,
        name: str = Form(""),
        id: str = Form(""),
        min_round_size: int = Form(4),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        event_id = id.strip().lower()
        if not service.EVENT_ID_RE.match(event_id):
            flash(request, "Недопустимый id мероприятия", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if not 1 <= int(min_round_size) <= 20:
            flash(request, "Минимум вопросов в раунде должен быть от 1 до 20", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        with G.LOCK:
            if db().get_event(event_id):
                flash(request, "Мероприятие уже существует", "bad")
                return RedirectResponse("/admin/new", status_code=303)
            try:
                service.create_accounts_event(
                    db(),
                    settings().events_dir,
                    event_id,
                    name=name.strip() or None,
                    min_round_size=int(min_round_size),
                )
            except service.RuleError as e:
                flash(request, str(e), "bad")
                return RedirectResponse("/admin/new", status_code=303)
        flash(request, "Мероприятие создано", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    def _limits_error(min_questions: int, max_questions: int) -> str | None:
        if not 0 <= min_questions <= 1000 or not 1 <= max_questions <= 1000:
            return "лимиты должны быть в пределах 0–1000"
        if min_questions > max_questions:
            return "минимум не может быть больше максимума"
        return None

    def _password_page(request: Request, ev: dict, rows: list[dict], note: str = ""):
        return page(
            "admin_members_created.html",
            admin_view(
                request,
                event=ev,
                rows=rows,
                note=note,
                title="Пароли участников",
            ),
        )

    def _add_member(
        ev: dict,
        login_norm: str,
        min_q: int,
        max_q: int,
        length: int,
        charset: str,
        allow_new: bool = True,
    ) -> dict | None:
        """Один участник — общая логика для add, bulk, add-existing и «Добавить меня участником».

        Админ (ADMIN_USERNAME) всегда как в add-me: пароль из .env (хэш обновляется при смене),
        новый пароль не генерируется и в таблице не показывается. Уже участник — лимиты не
        меняются. Незнакомый логин при allow_new=False пропускается (None).
        """
        if login_norm == admin_login_name():
            A.ensure_admin_user(db(), login_norm, settings().admin_password or "")
            status, password, note = "admin", "", "пароль — из .env"
        else:
            user = db().get_user(login_norm)
            password = ""
            if user is None:
                if not allow_new:
                    return None
                password = A.generate_password(length, charset)  # ValueError — наружу
                db().create_user(login_norm, A.hash_password(password))
                status, note = "created", ""
            else:
                status, note = "existing", ""
        if db().get_membership(ev["id"], login_norm) is not None:
            note = "уже участник — лимиты не менялись"
            if status == "admin":
                note += "; пароль — из .env"
            else:
                status = "existing"
        else:
            db().add_membership(ev["id"], login_norm, int(min_q), int(max_q))
            row = db().load_game(ev["id"]) or {}
            if (row.get("phase") or "SETUP") == "SETUP":
                activate_member(ev["id"], login_norm)
        return {"login": login_norm, "password": password, "status": status, "note": note}

    def _add_members(
        ev: dict,
        logins: list[str],
        min_q: int,
        max_q: int,
        length: int,
        charset: str,
        allow_new: bool = True,
    ) -> tuple[list[dict], str | None]:
        rows: list[dict] = []
        seen: set[str] = set()
        for raw in logins:
            login_norm = A.normalize_login(raw)
            if not login_norm:
                continue
            if login_norm in seen:
                rows.append(
                    {
                        "login": login_norm,
                        "password": "",
                        "status": "error",
                        "note": "повторяющийся логин в списке",
                    }
                )
                continue
            seen.add(login_norm)
            if not A.valid_login(login_norm):
                rows.append(
                    {
                        "login": login_norm,
                        "password": "",
                        "status": "error",
                        "note": "логин: латиница, цифры, . _ -, длина 2–32",
                    }
                )
                continue
            try:
                row = _add_member(
                    ev, login_norm, min_q, max_q, length, charset, allow_new=allow_new
                )
            except ValueError as e:
                return [], str(e)
            if row is not None:
                rows.append(row)
        return rows, None

    @app.post("/admin/events/{event_id}/members/add")
    def admin_member_add(
        request: Request,
        event_id: str,
        login: str = Form(""),
        min_questions: int = Form(0),
        max_questions: int = Form(10),
        password_length: int = Form(4),
        password_charset: str = Form("digits"),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Участников можно добавлять только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            error = _limits_error(int(min_questions), int(max_questions))
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            rows, error = _add_members(
                ev,
                [login],
                int(min_questions),
                int(max_questions),
                int(password_length),
                password_charset,
            )
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            return _password_page(request, ev, rows, "Пароль показывается один раз.")

    @app.post("/admin/events/{event_id}/members/bulk")
    def admin_member_bulk(
        request: Request,
        event_id: str,
        logins: str = Form(""),
        min_questions: int = Form(0),
        max_questions: int = Form(10),
        password_length: int = Form(4),
        password_charset: str = Form("digits"),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Участников можно добавлять только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            error = _limits_error(int(min_questions), int(max_questions))
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            rows, error = _add_members(
                ev,
                logins.splitlines(),
                int(min_questions),
                int(max_questions),
                int(password_length),
                password_charset,
            )
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            return _password_page(
                request, ev, rows, "Новые пароли показываются один раз; существующие не менялись."
            )

    @app.post("/admin/events/{event_id}/members/add-existing")
    def admin_member_add_existing(
        request: Request,
        event_id: str,
        logins: list[str] = Form([]),  # noqa: B008
        min_questions: int = Form(0),
        max_questions: int = Form(10),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Участников можно добавлять только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            error = _limits_error(int(min_questions), int(max_questions))
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            rows, error = _add_members(
                {"id": event_id},
                logins,
                int(min_questions),
                int(max_questions),
                4,
                "digits",
                allow_new=False,
            )
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            flash(request, f"Добавлено зарегистрированных участников: {len(rows)}", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    @app.post("/admin/events/{event_id}/members/bulk-action")
    def admin_member_bulk_action(
        request: Request,
        event_id: str,
        action: str = Form(""),
        logins: list[str] = Form([]),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if action not in ("reset", "delete"):
                flash(request, "Неизвестное действие", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            if not logins:
                flash(request, "Выберите участников", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            if action == "reset":
                rows = []
                for raw in logins:
                    login_norm = A.normalize_login(raw)
                    if db().get_membership(event_id, login_norm) is None:
                        continue
                    if login_norm == (settings().admin_username or "").lower():
                        flash(request, "Пароль админа задаётся в .env и не сбрасывается", "bad")
                        continue
                    password = A.generate_password()
                    if db().get_user(login_norm) is None:
                        db().create_user(login_norm, A.hash_password(password))
                    else:
                        db().update_user_password(login_norm, A.hash_password(password))
                    rows.append({"login": login_norm, "password": password, "status": "created"})
                return _password_page(request, ev, rows, note="Новые пароли показываются один раз.")
            if action == "delete":
                if (row.get("phase") or "SETUP") != "SETUP":
                    flash(request, "Удалять участников можно только до начала игры", "bad")
                    return RedirectResponse(
                        f"/admin/events/{event_id}?tab=members", status_code=303
                    )
                deleted = 0
                for raw in logins:
                    login_norm = A.normalize_login(raw)
                    if db().get_membership(event_id, login_norm) is None:
                        continue
                    if ev.get("host_login") == login_norm:
                        flash(request, "Сначала смените ведущего", "bad")
                        continue
                    db().delete_questions(event_id, login_norm)
                    shutil.rmtree(
                        settings().data_dir / "uploads" / event_id / login_norm,
                        ignore_errors=True,
                    )
                    db().delete_membership(event_id, login_norm)
                    db().delete_player(event_id, login_norm)
                    deleted += 1
                if deleted:
                    bump_game_version(event_id)
                flash(request, f"Удалено участников: {deleted}", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    @app.post("/admin/events/{event_id}/members/{login}/limits")
    def admin_member_limits(
        request: Request,
        event_id: str,
        login: str,
        min_questions: int = Form(0),
        max_questions: int = Form(10),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        login_norm = A.normalize_login(login)
        with G.LOCK:
            event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Лимиты можно менять только до начала игры", "bad")
            elif db().get_membership(event_id, login_norm) is None:
                flash(request, "Участник не найден", "bad")
            else:
                error = _limits_error(int(min_questions), int(max_questions))
                count = db().count_questions(event_id, login_norm)
                if error:
                    flash(request, error, "bad")
                elif int(max_questions) < count:
                    flash(
                        request,
                        f"Нельзя уменьшить максимум ниже числа вопросов ({count})",
                        "bad",
                    )
                else:
                    db().update_membership(
                        event_id,
                        login_norm,
                        min_questions=int(min_questions),
                        max_questions=int(max_questions),
                    )
                    flash(request, "Лимиты обновлены", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    @app.post("/admin/events/{event_id}/members/{login}/reset")
    def admin_member_reset(
        request: Request,
        event_id: str,
        login: str,
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        login_norm = A.normalize_login(login)
        with G.LOCK:
            ev = event(event_id)
            if db().get_membership(event_id, login_norm) is None:
                raise HTTPException(404, "участник не найден")
            if login_norm == (settings().admin_username or "").lower():
                flash(request, "Пароль админа задаётся в .env и не сбрасывается", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            password = A.generate_password()
            if db().get_user(login_norm) is None:
                db().create_user(login_norm, A.hash_password(password))
            else:
                db().update_user_password(login_norm, A.hash_password(password))
            return _password_page(
                request,
                ev,
                [{"login": login_norm, "password": password, "status": "created"}],
                note="Новый пароль показывается один раз.",
            )

    @app.post("/admin/events/{event_id}/members/reset-selected")
    def admin_member_reset_selected(
        request: Request,
        event_id: str,
        logins: list[str] = Form([]),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            rows = []
            for raw in logins:
                login_norm = A.normalize_login(raw)
                if db().get_membership(event_id, login_norm) is None:
                    continue
                if login_norm == (settings().admin_username or "").lower():
                    flash(request, "Пароль админа задаётся в .env и не сбрасывается", "bad")
                    continue
                password = A.generate_password()
                if db().get_user(login_norm) is None:
                    db().create_user(login_norm, A.hash_password(password))
                else:
                    db().update_user_password(login_norm, A.hash_password(password))
                rows.append({"login": login_norm, "password": password, "status": "created"})
            return _password_page(request, ev, rows, note="Новые пароли показываются один раз.")

    @app.post("/admin/events/{event_id}/members/{login}/delete")
    def admin_member_delete(
        request: Request,
        event_id: str,
        login: str,
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        login_norm = A.normalize_login(login)
        with G.LOCK:
            ev = event(event_id)
            if db().get_membership(event_id, login_norm) is None:
                raise HTTPException(404, "участник не найден")
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Удаление участников доступно только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            if ev.get("host_login") == login_norm:
                flash(request, "Сначала смените ведущего", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            db().delete_questions(event_id, login_norm)
            shutil.rmtree(
                settings().data_dir / "uploads" / event_id / login_norm, ignore_errors=True
            )
            db().delete_membership(event_id, login_norm)
            db().delete_player(event_id, login_norm)
            if ev.get("host_login") == login_norm:
                db().update_event(event_id, host_login=None)
            bump_game_version(event_id)
            flash(request, "Участник удалён", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    @app.post("/admin/events/{event_id}/members/add-me")
    def admin_member_add_me(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        admin_login = admin_login_name()
        if not admin_login:
            raise HTTPException(503, "Админка не настроена")
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Участников можно добавлять только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            _add_member(ev, admin_login, 0, 10, 4, "digits")  # та же логика, что и в списках
            flash(request, "Вы добавлены участником. Пароль — из .env.", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    @app.post("/admin/events/{event_id}/host")
    def admin_set_host(
        request: Request,
        event_id: str,
        host_login: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        host_norm = A.normalize_login(host_login)
        with G.LOCK:
            event(event_id)
            if host_norm and db().get_membership(event_id, host_norm) is None:
                flash(request, "Ведущий должен быть участником мероприятия", "bad")
            else:
                target = service.effective_host({"host_login": host_norm}, admin_login_name())
                player = db().get_player(event_id, target) if target else None
                if target and player and player["team"] and player["is_captain"]:
                    if (db().load_game(event_id) or {}).get("phase", "SETUP") != "SETUP":
                        flash(request, "Сначала смените капитана команды", "bad")
                        return RedirectResponse(
                            f"/admin/events/{event_id}?tab=members", status_code=303
                        )
                    db().upsert_player(event_id, target, player["team"], False)
                    bump_game_version(event_id)
                    flash(request, "Капитанство снято: ведущий не может быть капитаном", "ok")
                db().update_event(event_id, host_login=host_norm or None)
                flash(request, "Ведущий назначен", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)

    def _preview_unlocked(request: Request) -> bool:
        ts = request.session.get("preview_unlocked") or 0
        try:
            return bool(ts) and time.time() - float(ts) < 600
        except (TypeError, ValueError):
            return False

    @app.get(
        "/admin/events/{event_id}/questions-preview",
        response_class=HTMLResponse,
        dependencies=[Depends(require_admin)],
    )
    def admin_questions_preview(request: Request, event_id: str):
        with G.LOCK:
            ev = event(event_id)
            unlocked = _preview_unlocked(request)
            items = []
            if unlocked:
                for row in db().list_questions(event_id):
                    rendered = service._question_from_row(row)
                    image = ""
                    answer_image = ""
                    if row.get("question_image"):
                        path = Path(settings().data_dir) / row["question_image"]
                        if path.is_file():
                            with suppress(I.IntakeError):
                                image = I.data_uri(path)
                    if row.get("answer_image"):
                        path = Path(settings().data_dir) / row["answer_image"]
                        if path.is_file():
                            with suppress(I.IntakeError):
                                answer_image = I.data_uri(path)
                    items.append(
                        {
                            "author": row["author"],
                            "idx": row["idx"],
                            "question_html": rendered["question_html"],
                            "answer_html": rendered["answer_html"],
                            "accepted_html": rendered["accepted_html"],
                            "comment_html": rendered["comment_html"],
                            "image": image,
                            "answer_image": answer_image,
                            "time": rendered["time_sec"],
                        }
                    )
            return page(
                "admin_questions_preview.html",
                admin_view(
                    request,
                    event=ev,
                    unlocked=unlocked,
                    questions=items,
                    title=f"Просмотр вопросов — {ev['name']}",
                ),
            )

    @app.post("/admin/events/{event_id}/preview/unlock")
    def admin_preview_unlock(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            event(event_id)
        target = "questions-preview"
        request.session["preview_unlocked"] = time.time()
        return RedirectResponse(f"/admin/events/{event_id}/{target}", status_code=303)

    @app.post("/admin/events/{event_id}/preview/hide")
    def admin_preview_hide(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            event(event_id)
        target = "questions-preview"
        request.session["preview_unlocked"] = 0
        return RedirectResponse(f"/admin/events/{event_id}/{target}", status_code=303)

    @app.post("/admin/events/{event_id}/settings")
    def admin_settings(
        request: Request,
        event_id: str,
        name: str = Form(""),
        min_round_size: int = Form(4),
        round_mode: str = Form("by_order"),
        shuffle: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Настройки можно менять только в фазе SETUP", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
            if not 1 <= int(min_round_size) <= 20:
                flash(request, "Минимум вопросов в раунде должен быть от 1 до 20", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
            if round_mode not in service.ROUND_MODES:
                flash(request, "Неизвестный режим раундов", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
            if round_mode != (ev.get("round_mode") or "by_order") and db().game_activity(event_id):
                flash(request, "Игра уже началась — режим раундов не меняется", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
            fields: dict = {
                "name": name.strip() or ev["name"],
                "min_round_size": int(min_round_size),
                "round_mode": round_mode,
            }
            fields["seed"] = secrets.randbits(31) if shuffle else ev["seed"]
            db().update_event(event_id, **fields)
            service._clear_caches()
            try:
                ensure_fallback(settings(), event(event_id), db())
            except service.RuleError as e:
                flash(request, f"Настройки сохранены, но комплект не пересобран: {e}", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
        flash(request, "Настройки сохранены", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)

    @app.post("/admin/events/{event_id}/rules")
    def admin_rules(
        request: Request,
        event_id: str,
        rules: str = Form(""),
        reset: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        if len(rules) > 20000:
            flash(request, "Правила слишком длинные (максимум 20 000 символов)", "bad")
            return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
        with G.LOCK:
            event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Правила можно менять только в фазе SETUP", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
            path = service.event_dir(settings().events_dir, event_id) / "rules.md"
            if reset:
                path.unlink(missing_ok=True)
            else:
                path.write_text(rules, encoding="utf-8")
            service._clear_caches()
            try:
                ensure_fallback(settings(), event(event_id), db())
            except service.RuleError as e:
                flash(request, f"Правила сохранены, но комплект не пересобран: {e}", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
        flash(request, "Правила сброшены" if reset else "Правила сохранены", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)

    @app.get("/admin/events/{event_id}/export.zip", dependencies=[Depends(require_admin)])
    def admin_export_zip(event_id: str):
        with G.LOCK:
            try:
                data = transfer.export_event(settings(), db(), event_id)
            except transfer.TransferError as e:
                raise HTTPException(404, str(e)) from e
        return Response(
            content=data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{event_id}.zip"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/admin/import")
    async def admin_import(
        request: Request,
        id: str = Form(""),
        file: UploadFile = File(...),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        data = await read_limited(file, config.MAX_IMPORT_BYTES + 1, "архив больше 500 МБ")

        def work():
            with G.LOCK:
                return transfer.import_event(settings(), db(), data, id.strip().lower())

        try:
            report = await run_in_threadpool(work)
        except transfer.TransferError as e:
            flash(request, f"Мероприятие не восстановлено: {e}", "bad")
            return RedirectResponse("/admin", status_code=303)
        flash(
            request,
            "Мероприятие восстановлено: пользователей создано "
            f"{report['created_users']}, уже существовало {len(report['existing_users'])}, "
            f"вопросов {report['questions']}, игроков {report['players']}, "
            f"команды {'перенесены' if report['teams_transferred'] else 'не перенесены'}. "
            + (
                "Капитанство ведущего снято (ведущий не может быть капитаном). "
                if report.get("host_captain_removed")
                else ""
            )
            + "Ход игры не переносится — мероприятие в фазе подготовки.",
            "ok",
        )
        return RedirectResponse(f"/admin/events/{report['event_id']}", status_code=303)

    @app.get("/admin/events/{event_id}/fallback/game.html", dependencies=[Depends(require_admin)])
    def admin_fallback_download(event_id: str):
        with G.LOCK:
            return exports.fallback_response(settings(), db(), event_id)

    # ---------- экраны ----------
    def require_host_session(request: Request, event_id: str) -> dict:
        """Ведущий accounts-мероприятия: host_login или настоящий админ (ТЗ 10)."""
        if not current_user(request):
            if request.headers.get("HX-Request") == "true":
                raise login_redirect(request)
            raise UserLoginRequired(request_target(request))
        with G.LOCK:
            ev = event(event_id)
        if not is_host(request, ev):
            raise HTTPException(403, "вы не ведущий этого мероприятия")
        return ev

    @app.get("/e/{event_id}/tv", response_class=HTMLResponse)
    def tv(event_id: str):
        with G.LOCK:
            event(event_id)
            if questions_not_ready(event_id):
                return collecting_page(event_id)
            g = load_ticked(event_id)
            v = build_view(g, "tv", settings())
            return page("tv.html", v)

    @app.get("/e/{event_id}/tv/frag")
    def tv_frag(event_id: str, v: int = -1):
        with G.LOCK:
            event(event_id)
            if questions_not_ready(event_id):
                return HTMLResponse(
                    '<div class="notice">Вопросы ещё собираются</div>',
                    headers={"Cache-Control": "no-store"},
                )
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            return fragment(build_view(g, "tv", settings()), "_app_tv.html", v)

    # --- ведущий по аккаунту (ТЗ 10): те же экраны, идентичность из сессии ---
    @app.get("/e/{event_id}/host", response_class=HTMLResponse)
    def host_session_page(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            if questions_not_ready(event_id):
                return collecting_page(event_id, request)
            g = load_ticked(event_id)
            view = host_view(g, current_user(request), event_id)
            view.update(nav_context(request))
            return page("host.html", view)

    @app.get("/e/{event_id}/host/frag")
    def host_session_frag(event_id: str, request: Request, v: int = -1):
        require_host_session(request, event_id)
        with G.LOCK:
            if questions_not_ready(event_id):
                return HTMLResponse(
                    '<div class="notice">Вопросы ещё собираются</div>',
                    headers={"Cache-Control": "no-store"},
                )
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            view = host_view(g, current_user(request), event_id)
            view.update(nav_context(request))
            return fragment(view, "_app_host.html", v)

    @app.post("/e/{event_id}/host/cmd/{cmd}")
    async def host_session_cmd(event_id: str, cmd: str, request: Request, v: int = -1):
        require_host_session(request, event_id)
        form = {k: val for k, val in (await request.form()).items() if val not in (None, "")}
        check_csrf(request, str(form.get("_csrf", "")))
        try:
            ctx = nav_context(request)
            return await run_in_threadpool(do_host_core, event_id, cmd, form, v, ctx)
        except service.RuleError as e:
            if questions_missing(event_id):
                raise HTTPException(409, "Вопросы ещё собираются") from e
            raise

    @app.get("/e/{event_id}/host/totals.csv")
    def host_session_totals_csv(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            g = load_ticked_ready(event_id)
            if g.phase != "TOTALS":
                raise HTTPException(409, "итоги ещё не подведены")
            data = exports.totals_csv(g)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{event_id}_totals.csv"'},
        )

    @app.get("/e/{event_id}/host/fallback/game.html")
    def host_session_fallback(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            return exports.fallback_response(settings(), db(), event_id)

    @app.get("/e/{event_id}/host/fallback/state.json")
    def host_session_state(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            load_ticked_ready(event_id)
            return exports.state_response(settings(), event_id)

    @app.post("/e/{event_id}/host/fallback")
    def host_session_fallback_regen(event_id: str, request: Request):
        require_host_session(request, event_id)
        check_csrf(request)
        if request.headers.get("HX-Request") == "true":
            with G.LOCK:
                error = None
                try:
                    exports.regenerate_fallback(settings(), db(), event(event_id))
                except service.RuleError as e:  # noqa: PERF203
                    error = f"Комплект не пересоздан: {e}"
                g = load_ticked(event_id)
                view = host_view(g, current_user(request), event_id, error)
                view.update(nav_context(request))
                return fragment(view, "_app_host.html", None)  # без 304: результат действия
        with G.LOCK:
            ev = event(event_id)
            try:
                exports.regenerate_fallback(settings(), db(), ev)
            except service.RuleError as e:
                flash(request, f"Комплект не создан: {e}", "bad")
        return RedirectResponse(f"/e/{event_id}/host", status_code=303)

    @app.get("/e/{event_id}/join", response_class=HTMLResponse)
    def join_page(request: Request, event_id: str, error: str = ""):
        with G.LOCK:
            event(event_id)
            if current_user(request):
                return RedirectResponse(f"/e/{event_id}/play", status_code=303)
            return RedirectResponse(
                f"/?next={quote(f'/e/{event_id}/play', safe='/')}", status_code=303
            )

    # --- игрок по аккаунту (ТЗ 4.4, 10): /e/{id}/play и действия по сессии ---
    @app.get("/e/{event_id}/play", response_class=HTMLResponse)
    def play(event_id: str, request: Request):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            if ev.get("intake_open"):
                flash(request, "Игра ещё не началась: сначала заполните вопросы", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            g = load_ticked(event_id)
            if not ensure_player(g, user):
                raise HTTPException(403, "Игра уже идёт, обратитесь к ведущему")
            view = build_view(
                g,
                "player",
                settings(),
                login=user,
                base=f"/e/{event_id}/play",
                frag_url=f"/e/{event_id}/play/frag",
                cmd_url=f"/e/{event_id}/play",
            )
            view.update(nav_context(request))
            return page("player.html", view)

    @app.get("/e/{event_id}/play/frag")
    def play_frag(event_id: str, request: Request, v: int = -1):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            if ev.get("intake_open"):
                # приём открыли снова: опрос не должен молча умирать — уходим на вопросы
                return HTMLResponse("", headers={"HX-Redirect": f"/e/{event_id}/questions"})
            if unchanged(event_id, v) and db_player(event_id, user) is not None:
                return Response(status_code=304)  # быстрый путь: без загрузки игры
            g = load_ticked(event_id)
            if not ensure_player(g, user):
                # игрок опоздал к начавшейся игре: страница (не фрагмент) объяснит это
                return HTMLResponse("", headers={"HX-Redirect": f"/e/{event_id}/play"})
            view = build_view(
                g,
                "player",
                settings(),
                login=user,
                base=f"/e/{event_id}/play",
                frag_url=f"/e/{event_id}/play/frag",
                cmd_url=f"/e/{event_id}/play",
            )
            view.update(nav_context(request))
            return fragment(view, "_app_player.html", v)

    @app.post("/e/{event_id}/play/answer")
    async def play_answer(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        form = await request.form()
        check_csrf(request, str(form.get("_csrf", "")))
        ctx = nav_context(request)
        return await run_in_threadpool(do_player, event_id, user, "answer", dict(form), v, ctx)

    @app.post("/e/{event_id}/play/accuse")
    async def play_accuse(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        form = await request.form()
        check_csrf(request, str(form.get("_csrf", "")))
        ctx = nav_context(request)
        return await run_in_threadpool(do_player, event_id, user, "accuse", dict(form), v, ctx)

    @app.post("/e/{event_id}/play/skip")
    def play_skip(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        check_csrf(request)
        return do_player(event_id, user, "skip", {}, v, nav_context(request))

    # ---------- форма вопросов участника (ТЗ 7) ----------
    @app.get("/e/{event_id}/questions", response_class=HTMLResponse)
    def questions_list(event_id: str, request: Request):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            rows = [
                {
                    **r,
                    "position": n,
                    "q_image_url": I.upload_url(event_id, r.get("question_image")),
                    "a_image_url": I.upload_url(event_id, r.get("answer_image")),
                }
                for n, r in enumerate(db().list_questions(event_id, user), start=1)
            ]
            return page(
                "questions.html",
                user_view(
                    request,
                    event=ev,
                    membership=m,
                    questions=rows,
                    round_mode=ev.get("round_mode") or "by_order",
                    count=len(rows),
                    min_questions=int(m["min_questions"]),
                    max_questions=int(m["max_questions"]),
                    intake_open=bool(ev.get("intake_open")),
                    title=f"Вопросы — {ev['name']}",
                ),
            )

    @app.get("/e/{event_id}/questions/new", response_class=HTMLResponse)
    def question_new_page(event_id: str, request: Request):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            if db().count_questions(event_id, user) >= int(m["max_questions"]):
                flash(request, "Достигнут максимум вопросов", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            return page(
                "question_form.html",
                user_view(
                    request,
                    event=ev,
                    membership=m,
                    q=None,
                    form=question_form_values(),
                    error="",
                    count=db().count_questions(event_id, user),
                    min_questions=int(m["min_questions"]),
                    max_questions=int(m["max_questions"]),
                    q_image_url="",
                    a_image_url="",
                    title="Новый вопрос",
                ),
            )

    @app.post("/e/{event_id}/questions/new")
    async def question_create(
        request: Request,
        event_id: str,
        question_md: str = Form(""),
        answer_md: str = Form(""),
        accepted_md: str = Form(""),
        comment_md: str = Form(""),
        time_sec: str = Form(""),
        remove_question_image: str = Form(""),
        remove_answer_image: str = Form(""),
        question_image: UploadFile | None = File(None),  # noqa: B008
        answer_image: UploadFile | None = File(None),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        check_csrf(request, csrf)
        ev, user = require_member(request, event_id)
        q_data = (
            await read_limited(question_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if question_image and question_image.filename
            else None
        )
        a_data = (
            await read_limited(answer_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if answer_image and answer_image.filename
            else None
        )
        q_name = question_image.filename or "" if question_image else ""
        a_name = answer_image.filename or "" if answer_image else ""
        raw = {
            "question_md": question_md,
            "answer_md": answer_md,
            "accepted_md": accepted_md,
            "comment_md": comment_md,
            "time_sec": time_sec,
            "remove_question_image": remove_question_image,
            "remove_answer_image": remove_answer_image,
        }
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            if db().count_questions(event_id, user) >= int(m["max_questions"]):
                flash(request, "Достигнут максимум вопросов", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            idx = db().next_question_idx(event_id, user)
            return _save_question(
                request,
                ev,
                m,
                user,
                None,
                idx,
                raw,
                q_data,
                q_name,
                a_data,
                a_name,
                "Вопрос сохранён",
            )

    @app.post("/e/{event_id}/questions/preview")
    async def question_preview(
        request: Request,
        event_id: str,
        question_md: str = Form(""),
        answer_md: str = Form(""),
        accepted_md: str = Form(""),
        comment_md: str = Form(""),
        time_sec: str = Form(""),
        idx: str = Form(""),
        remove_question_image: str = Form(""),
        remove_answer_image: str = Form(""),
        question_image: UploadFile | None = File(None),  # noqa: B008
        answer_image: UploadFile | None = File(None),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        """Превью «как на ТВ» по текущей форме, без записи в БД (ТЗ 8)."""
        check_csrf(request, csrf)
        ev, user = require_member(request, event_id)
        q_data = (
            await read_limited(question_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if question_image and question_image.filename
            else None
        )
        a_data = (
            await read_limited(answer_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if answer_image and answer_image.filename
            else None
        )
        q_name = question_image.filename or "" if question_image else ""
        a_name = answer_image.filename or "" if answer_image else ""
        existing = None
        if idx.strip().isdigit():
            with G.LOCK:
                existing = db().get_question(event_id, user, int(idx))
        try:
            q_image = _preview_data_uri(
                q_data,
                q_name,
                None if remove_question_image else (existing or {}).get("question_image"),
            )
            a_image = _preview_data_uri(
                a_data,
                a_name,
                None if remove_answer_image else (existing or {}).get("answer_image"),
            )
            seconds = I.parse_time_sec(time_sec)
        except I.IntakeError as e:
            return HTMLResponse(
                f'<p class="error">{escape(str(e))}</p>',
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        q_html = sanitize_html(md_to_html(question_md or ""))
        answer_html = sanitize_html(md_to_html(answer_md or ""))
        accepted_html = sanitize_html(lines_to_list_html(accepted_md or ""))  # как на ТВ — списком
        comment_html = sanitize_html(md_to_html(comment_md or ""))
        title = re.sub(r"<[^>]+>", " ", q_html)
        title = re.sub(r"\s+", " ", title).strip() or "Вопрос"
        now = time.time()
        base_view = {
            "role": "tv",
            "event_id": event_id,
            "event_name": ev["name"],
            "round": 1,
            "rounds_total": 1,
            "pos": 1,
            "pos_total": 1,
            "step": 0,
            "version": 0,
            "server_time": now,
            "deadline_ts": now + seconds,
            "paused_left": None,
            "paused": False,
            "timer_left": seconds,
            "timer_pct": 100,
            "timer_total": seconds,
            "teams": [],
            "players": [],
            "join_url": "",
            "qr_join_src": "",
            "error": None,
            "rules_html": "",
            "me": None,
            "mole": None,
            "recap": None,
            "totals": None,
            "team_scores": None,
        }
        qv = {
            **base_view,
            "phase": "Q_DISCUSS",
            "question": {
                "num": 1,
                "round": 1,
                "pos": 1,
                "title": title[:70],
                "html": q_html,
                "image": q_image,
                "time_sec": seconds,
            },
        }
        rv = {
            **base_view,
            "phase": "REVIEW",
            "deadline_ts": None,
            "timer_left": None,
            "timer_pct": None,
            "review": {
                "num": 1,
                "round": 1,
                "pos": 1,
                "title": title[:70],
                "html": q_html,
                "answer_html": answer_html,
                "accepted_html": accepted_html,
                "comment_html": comment_html,
                "answer_image": a_image,
                "teams": [],
            },
        }
        html = templates.env.get_template("_preview_doc.html").render(
            question_stage=render_fragment("_stage.html", qv),
            review_stage=render_fragment("_stage.html", rv),
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/e/{event_id}/questions/{idx}", response_class=HTMLResponse)
    def question_edit_page(event_id: str, request: Request, idx: int):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            q = db().get_question(event_id, user, idx)
            if q is None:
                raise HTTPException(404, "вопрос не найден")
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            return page(
                "question_form.html",
                user_view(
                    request,
                    event=ev,
                    membership=m,
                    q=q,
                    form=question_form_values(q),
                    error="",
                    count=db().count_questions(event_id, user),
                    min_questions=int(m["min_questions"]),
                    max_questions=int(m["max_questions"]),
                    q_image_url=I.upload_url(event_id, q.get("question_image")),
                    a_image_url=I.upload_url(event_id, q.get("answer_image")),
                    title=f"Вопрос {idx}",
                ),
            )

    @app.post("/e/{event_id}/questions/{idx}")
    async def question_edit(
        request: Request,
        event_id: str,
        idx: int,
        question_md: str = Form(""),
        answer_md: str = Form(""),
        accepted_md: str = Form(""),
        comment_md: str = Form(""),
        time_sec: str = Form(""),
        remove_question_image: str = Form(""),
        remove_answer_image: str = Form(""),
        question_image: UploadFile | None = File(None),  # noqa: B008
        answer_image: UploadFile | None = File(None),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        check_csrf(request, csrf)
        ev, user = require_member(request, event_id)
        q_data = (
            await read_limited(question_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if question_image and question_image.filename
            else None
        )
        a_data = (
            await read_limited(answer_image, I.MAX_IMAGE_BYTES + 1, "картинка больше 5 МБ")
            if answer_image and answer_image.filename
            else None
        )
        q_name = question_image.filename or "" if question_image else ""
        a_name = answer_image.filename or "" if answer_image else ""
        raw = {
            "question_md": question_md,
            "answer_md": answer_md,
            "accepted_md": accepted_md,
            "comment_md": comment_md,
            "time_sec": time_sec,
            "remove_question_image": remove_question_image,
            "remove_answer_image": remove_answer_image,
        }
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            q = db().get_question(event_id, user, idx)
            if q is None:
                raise HTTPException(404, "вопрос не найден")
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            return _save_question(
                request,
                ev,
                m,
                user,
                q,
                idx,
                raw,
                q_data,
                q_name,
                a_data,
                a_name,
                "Вопрос обновлён",
            )

    @app.post("/e/{event_id}/questions/{idx}/delete")
    def question_delete(
        event_id: str,
        request: Request,
        idx: int,
        csrf: str = Form("", alias="_csrf"),
    ):
        check_csrf(request, csrf)
        ev, user = require_member(request, event_id)
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            q = db().get_question(event_id, user, idx)
            if q is None:
                raise HTTPException(404, "вопрос не найден")
            db().delete_question(event_id, user, idx)
            db().shift_questions(event_id, user, idx)
            for rel in (q.get("question_image"), q.get("answer_image")):
                I.delete_upload(settings(), rel)
            flash(request, "Вопрос удалён", "ok")
        return RedirectResponse(f"/e/{event_id}/questions", status_code=303)

    def _ensure_questions_editable(event_id: str, ev: dict) -> None:
        """Перестановка вопросов: только при открытом приёме, в SETUP и без начатой игры."""
        if not ev.get("intake_open"):
            raise HTTPException(403, "приём вопросов закрыт")
        row = db().load_game(event_id) or {}
        if (row.get("phase") or "SETUP") != "SETUP" or db().game_activity(event_id):
            raise HTTPException(409, "игра уже началась — порядок вопросов не меняется")

    @app.post("/e/{event_id}/questions/{idx}/move")
    def question_move(
        event_id: str,
        request: Request,
        idx: int,
        dir: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        check_csrf(request, csrf)
        ev, user = require_member(request, event_id)
        with G.LOCK:
            ev = db().get_event(event_id) or ev
            try:
                _ensure_questions_editable(event_id, ev)
            except HTTPException as e:
                flash(request, f"Порядок не изменён: {e.detail}", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            if db().get_question(event_id, user, idx) is None:
                flash(request, "Вопрос не найден", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            new_idx = db().move_question(event_id, user, idx, dir if dir in ("up", "down") else "")
            flash(request, "Порядок изменён" if new_idx is not None else "Порядок не изменён", "ok")
            target = new_idx if new_idx is not None else idx
        return RedirectResponse(f"/e/{event_id}/questions#q{target}", status_code=303)

    def _preview_data_uri(data: bytes | None, name: str, rel: str | None) -> str:
        if data is not None:
            cleaned, ext = I.validate_image(name, data)
            return service.image_bytes_data_uri(cleaned, ext)
        if rel:
            path = Path(settings().data_dir) / rel
            if path.is_file():
                return I.data_uri(path)
        return ""

    @app.get("/e/{event_id}/uploads/{author}/{name}")
    def uploaded_image(event_id: str, request: Request, author: str, name: str):
        """Просмотр собственной загрузки: владелец проверяется по сессии (ТЗ 8)."""
        _, user = require_member(request, event_id)
        if author != user or not I.valid_upload_name(name):
            raise HTTPException(404, "картинка не найдена")
        path = Path(settings().data_dir) / "uploads" / event_id / author / name
        if not path.is_file():
            raise HTTPException(404, "картинка не найдена")
        return FileResponse(path)

    # ---------- управление приёмом в админке (ТЗ 5.3, 9) ----------
    def _close_intake(event_id: str) -> tuple[bool, str]:
        with G.LOCK:
            return _close_intake_locked(event_id)

    def _close_intake_locked(event_id: str) -> tuple[bool, str]:
        row = db().load_game(event_id) or {}
        if (row.get("phase") or "SETUP") != "SETUP":
            return False, "Сначала сбросьте игру"
        # приём закрываем до сборки: иначе ensure_fallback соберёт черновик вместо чистового
        # комплекта; при ошибке сборки возвращаем приём обратно
        db().update_event(event_id, intake_open=0)
        report = service.build_questions_from_db(settings(), db(), event_id)
        if not report["ok"]:
            db().update_event(event_id, intake_open=1)
            return False, "; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"])
        message = "Приём закрыт, вопросы собраны"
        warnings = report.get("warnings") or []
        if warnings:
            message += "; предупреждения: " + "; ".join(
                f"{w['id']}: {w['problem']}" for w in warnings
            )
        return True, message

    @app.post("/admin/events/{event_id}/intake/close")
    def admin_intake_close(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            if not ev.get("intake_open"):
                flash(request, "Приём уже закрыт", "bad")
            else:
                ok, message = _close_intake(event_id)
                flash(request, message, "ok" if ok else "bad")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

    @app.post("/admin/events/{event_id}/intake/open")
    def admin_intake_open(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Сначала сбросьте игру", "bad")
            else:
                db().update_event(event_id, intake_open=1)
                flash(request, "Приём вопросов открыт", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

    @app.post("/admin/events/{event_id}/intake/rebuild")
    def admin_intake_rebuild(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Сначала сбросьте игру", "bad")
            elif ev.get("intake_open"):
                flash(request, "Сначала закройте приём", "bad")
            else:
                ok, message = _close_intake(event_id)
                flash(request, "Пересобрано: " + message, "ok" if ok else "bad")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

    # ---------- безопасное превью (админ): ТВ, игрок, тестовый комплект (часть 2) ----------
    def _preview_data(event_id: str):
        with G.LOCK:
            ev = event(event_id)
            try:
                return build_preview_data(settings(), db(), ev)
            except PreviewError as e:
                raise HTTPException(409, str(e)) from e

    def _preview_no_store(html: str | bytes, status: int = 200) -> HTMLResponse:
        return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get(
        "/admin/events/{event_id}/preview/placeholder.svg", dependencies=[Depends(require_admin)]
    )
    def admin_preview_placeholder(event_id: str, w: int = 800, h: int = 600):
        with G.LOCK:
            event(event_id)
        return placeholder_response(w, h)

    def _preview_login(pd) -> str:
        """Кого «изображает» превью игрока по умолчанию: первый по алфавиту игрок."""
        return pd.players[0]["login"] if pd.players else "player"

    def _preview_player_args(pd, captain: int, team: int, login: str | None = None):
        return {
            "login": login or _preview_login(pd),
            "captain": bool(captain),
            "team": team or None,
        }

    @app.get("/admin/events/{event_id}/preview/{role}/frag", dependencies=[Depends(require_admin)])
    def admin_preview_frag(
        event_id: str,
        request: Request,
        role: str,
        step: int = 0,
        captain: int = 1,
        team: int = 1,
        login: str = "",
    ):
        """Тот же #app (шапка игрока + сцена / ТВ), что отдаёт реальный /play/frag или /tv/frag."""
        if role not in ("tv", "player"):
            raise HTTPException(404, "неизвестная роль превью")
        pd = _preview_data(event_id)
        all_steps = preview_steps(pd)
        if not 0 <= step < len(all_steps):
            raise HTTPException(404, "нет такого шага превью")
        nav = nav_context(request)
        html = render_step(
            pd,
            all_steps[step],
            role,
            settings=settings(),
            nav=nav,
            **(_preview_player_args(pd, captain, team, login) if role == "player" else {}),
        )
        return _preview_no_store(html)

    def _preview_page(request: Request, event_id: str, role: str) -> HTMLResponse:
        pd = _preview_data(event_id)
        all_steps = preview_steps(pd)
        nav = nav_context(request)
        player_args = _preview_player_args(pd, captain=1, team=1) if role == "player" else {}
        v = step_view(pd, all_steps[0], role, settings=settings(), nav=nav, **player_args)
        v.update(
            {
                "title": f"Превью — {pd.event['name']}",
                "event_id": event_id,
                "event_name": pd.event["name"],
                "role": role,
                "default_login": player_args.get("login", ""),
                "steps": [
                    {"n": st["n"], "label": st["label"], "group": st["group"], "phase": st["phase"]}
                    for st in all_steps
                ],
                "teams": pd.teams,
            }
        )
        return _preview_no_store(bytes(page("preview.html", v).body))

    @app.get("/admin/events/{event_id}/preview/tv", response_class=HTMLResponse)
    def admin_preview_tv(event_id: str, request: Request):
        require_admin(request)
        return _preview_page(request, event_id, "tv")

    @app.get("/admin/events/{event_id}/preview/player", response_class=HTMLResponse)
    def admin_preview_player(event_id: str, request: Request):
        require_admin(request)
        return _preview_page(request, event_id, "player")

    @app.get(
        "/admin/events/{event_id}/preview/fallback.html", dependencies=[Depends(require_admin)]
    )
    def admin_preview_fallback(event_id: str):
        with G.LOCK:
            ev = event(event_id)
            try:
                html = build_test_kit(settings(), db(), ev)
            except PreviewError as e:
                raise HTTPException(409, str(e)) from e
        return Response(
            content=html,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{event_id}_preview_game.html"',
                "Cache-Control": "no-store",
            },
        )

    # ---------- QR и картинки ----------
    @app.get("/e/{event_id}/qr/join.svg")
    def qr_join(event_id: str):
        event(event_id)
        return qr_svg_response(settings().join_url(event_id))

    return app


app = create_app()
