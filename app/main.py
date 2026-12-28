"""FastAPI-приложение: пути-роли, опрос HTML-фрагментов, POST-команды, QR, статика (дизайн v2.1)."""

import base64
import io
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote

import segno
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import accounts as A
from . import config, exports, service, transfer
from . import game as G
from . import intake as I
from .config import Settings, get_settings
from .db import Database
from .fallback import ensure_fallback
from .loader import LOGIN_RE
from .render import build_view, render_fragment, templates
from .sanitize import sanitize_html
from .snapshot import write_snapshot
from .textutil import md_to_html

STATIC_DIR = Path(__file__).resolve().with_name("static")
log = logging.getLogger("spy_quiz")  # /frag: phase+version; LOG_LEVEL=DEBUG — каждый опрос


async def read_limited(upload: UploadFile, limit: int, message: str) -> bytes:
    """Читает загрузку чанками не более limit байт; при превышении — 413."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total >= limit:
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
        _autoclose_attempts.clear()
        _autoclose_errors.clear()
        service.migrate_managed(settings, app.state.db)
        service.migrate_open_events(settings, app.state.db)
        # публичные копии картинок (токены вместо имён с логинами авторов)
        public_dir = settings.data_dir / "public"
        public_dir.mkdir(parents=True, exist_ok=True)
        app.router.routes = [r for r in app.router.routes if getattr(r, "name", "") != "public"]
        app.mount("/public", StaticFiles(directory=str(public_dir)), name="public")
        print(f"Адрес для QR (PUBLIC_URL): {settings.public_url}", flush=True)
        config.warn_if_loopback(settings.public_url, out=sys.stdout)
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
        session_cookie="spyquiz_admin",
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

    def host_event(event_id: str, slug: str) -> dict:
        ev = event(event_id)
        expected = ev["host_slug"] or ""
        if not expected or not secrets.compare_digest(slug.encode(), expected.encode()):
            raise HTTPException(403, "ссылка ведущего недействительна")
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
            return do_host_core(event_id, cmd, args, v_param)

    def do_host_core(
        event_id: str, cmd: str, args: dict, v_param: int | None, session: bool = False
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
            v = (
                session_host_view(g, error)
                if session
                else build_view(g, "host", settings(), error=error)
            )
            return fragment(v, "_app_host.html", v_param if error is None else None)

    def do_player(
        event_id: str,
        login: str,
        action: str,
        args: dict,
        v_param: int | None,
        session: bool = False,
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
            v = (
                session_player_view(g, login, error)
                if session
                else build_view(g, "player", settings(), login=login, error=error)
            )
            return fragment(v, "_app_player.html", v_param if error is None else None)

    # ---------- главная и вход участника (ТЗ 4.3, 6) ----------
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, next: str = ""):
        user = current_user(request)
        if not user:
            return page("login.html", user_view(request, next=safe_user_next(next), error=""))
        cards = []
        with G.LOCK:
            memberships = {m["event_id"]: m for m in db().list_user_memberships(user)}
            hosted = {ev["id"] for ev in db().list_events() if ev.get("host_login") == user}
            ids = list(dict.fromkeys([*memberships.keys(), *hosted]))
            for event_id in ids:
                ev = db().get_event(event_id)
                if ev is None or ev.get("access_mode") != "accounts":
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
                        "is_host": event_id in hosted,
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
        user = db().get_user(login_norm)
        if not A.verify_password(password, user["password_hash"] if user else None):
            login_failed(key)
            return page(
                "login.html",
                user_view(request, error="Неверный логин или пароль.", next=safe_user_next(next)),
                status_code=401,
            )
        login_ok(key)
        request.session["user"] = login_norm
        return RedirectResponse(safe_user_next(next), status_code=303)

    @app.post("/logout")
    def user_logout(request: Request, csrf: str = Form("", alias="_csrf")):
        check_csrf(request, csrf)
        request.session.pop("user", None)
        return RedirectResponse("/", status_code=303)

    # ---------- админка ----------
    class AdminLoginRequired(Exception):
        def __init__(self, next_url: str):
            self.next_url = next_url

    @app.exception_handler(AdminLoginRequired)
    async def _admin_login_required(request: Request, exc: AdminLoginRequired):
        return RedirectResponse(
            f"/admin/login?next={quote(exc.next_url, safe='/')}", status_code=303
        )

    class UserLoginRequired(Exception):
        def __init__(self, next_url: str):
            self.next_url = next_url

    @app.exception_handler(UserLoginRequired)
    async def _user_login_required(request: Request, exc: UserLoginRequired):
        return RedirectResponse(f"/?next={quote(exc.next_url, safe='/')}", status_code=303)

    def csrf_token(request: Request) -> str:
        token = request.session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            request.session["csrf_token"] = token
        return token

    def check_csrf(request: Request, token: str | None) -> None:
        expected = request.session.get("csrf_token") or ""
        if (
            not expected
            or not token
            or not secrets.compare_digest(token.encode(), expected.encode())
        ):
            raise HTTPException(403, "неверный CSRF-токен")

    def check_session_csrf(request: Request, token: str | None = None) -> None:
        """CSRF для сессионных POST: заголовок X-CSRF-Token или поле _csrf."""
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
        v["admin_username"] = settings().admin_username or ""
        v["flash"] = request.session.pop("_flash", [])
        return v

    # ---------- аккаунты участников (ТЗ 4, 6) ----------
    def current_user(request: Request) -> str | None:
        return request.session.get("user") or None

    def user_view(request: Request, **kwargs) -> dict:
        v = dict(kwargs)
        v["csrf"] = csrf_token(request)
        v["user"] = current_user(request)
        v["is_admin"] = bool(request.session.get("admin"))
        v["admin_username"] = settings().admin_username or ""
        v["flash"] = request.session.pop("_flash", [])
        return v

    def safe_user_next(value: str) -> str:
        """Только относительный путь без // и обратных слешей (защита от открытого редиректа)."""
        if not value or not value.startswith("/") or value.startswith("//"):
            return "/"
        if "\\" in value or "\n" in value or "\r" in value:
            return "/"
        return value

    def parse_tz_offset(value: str | None) -> int | None:
        """Смещение из JS getTimezoneOffset() (минуты); пусто = UTC."""
        value = (value or "").strip()
        if not value:
            return None
        try:
            return int(value)
        except ValueError as e:
            raise HTTPException(400, "неверный часовой пояс") from e

    def parse_deadline(value: str, tz_offset_min: int | None = None) -> float | None:
        """Срок приёма из datetime-local: локальное время браузера -> UTC.

        getTimezoneOffset() возвращает минуты назад относительно UTC (для UTC+3 это −180),
        поэтому UTC = локальное время + смещение. Без смещения время трактуется как UTC.
        """
        value = (value or "").strip()
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value)
        except ValueError as e:
            raise HTTPException(400, "неверный срок приёма") from e
        if dt.tzinfo is not None:
            return dt.timestamp()
        dt = dt.replace(tzinfo=UTC)
        if tz_offset_min is not None:
            dt += timedelta(minutes=int(tz_offset_min))
        return dt.timestamp()

    def request_target(request: Request) -> str:
        query = request.url.query
        return request.url.path + (f"?{query}" if query else "")

    def require_member(request: Request, event_id: str) -> tuple[dict, str]:
        """Участник accounts-мероприятия: сессия + запись в memberships."""
        user = current_user(request)
        if not user:
            raise UserLoginRequired(request_target(request))
        ev = event(event_id)
        if ev.get("access_mode") != "accounts":
            raise HTTPException(404, "мероприятие не найдено")
        if db().get_membership(event_id, user) is None:
            raise HTTPException(403, "вы не участник этого мероприятия")
        return ev, user

    def host_session_allowed(request: Request, ev: dict) -> bool:
        if request.session.get("admin"):
            return True
        user = current_user(request)
        return bool(user and ev.get("host_login") and user == ev["host_login"])

    def bump_game_version(event_id: str) -> None:
        """Повышает версию игры, чтобы опрос ведущего/ТВ получил новое лобби."""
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
            host_qr_visible=(
                int(row["host_qr_visible"]) if row.get("host_qr_visible") is not None else 1
            ),
            version=int(row.get("version") or 0) + 1,
        )

    def activate_member(event_id: str, login: str) -> None:
        """Участник accounts-мероприятия сразу становится активным игроком (без pending)."""
        row = next((p for p in db().list_players(event_id) if p["login"] == login), None)
        changed = False
        if row is None:
            db().upsert_player(event_id, login, status="active")
            changed = True
        elif row["status"] != "active":
            db().upsert_player(
                event_id,
                login,
                team=row["team"],
                is_captain=bool(row["is_captain"]),
                status="active",
            )
            changed = True
        if changed:
            bump_game_version(event_id)

    def accounts_members(event_id: str) -> list[dict]:
        """Участники с числом вопросов и ролью ведущего — для таблицы админки."""
        rows = []
        for m in db().list_memberships(event_id):
            count = db().count_questions(event_id, m["login"])
            rows.append(
                {
                    **m,
                    "min": int(m["min_questions"]),
                    "max": int(m["max_questions"]),
                    "count": count,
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
        if ev.get("access_mode") == "accounts":
            if not members_count:
                return "Подготовка"
            if ev.get("intake_open"):
                return "Сбор вопросов"
            if phase == "SETUP":
                return "Приём закрыт"
            return "Игра"
        return ("Готово" if questions else "Черновик") if phase == "SETUP" else phase

    _autoclose_attempts: dict[str, float] = {}
    _autoclose_errors: dict[str, str] = {}
    AUTOCLOSE_RETRY_SEC = 60

    def maybe_autoclose(event_id: str) -> None:
        """Ленивое закрытие приёма по сроку (ТЗ 5.3): сборка не чаще раза в минуту."""
        ev = db().get_event(event_id)
        if not ev or ev.get("access_mode") != "accounts" or not ev.get("intake_open"):
            return
        deadline = ev.get("intake_deadline_ts")
        if not deadline or time.time() < float(deadline):
            return
        now = time.time()
        if now - _autoclose_attempts.get(event_id, 0) < AUTOCLOSE_RETRY_SEC:
            return
        _autoclose_attempts[event_id] = now
        report = service.build_questions_from_db(settings(), db(), event_id)
        if report["ok"]:
            db().update_event(event_id, intake_open=0)
            _autoclose_errors.pop(event_id, None)
        else:
            _autoclose_errors[event_id] = "; ".join(
                f"{e['id']}: {e['problem']}" for e in report["errors"]
            )

    def questions_missing(event_id: str) -> bool:
        ev = db().get_event(event_id)
        return bool(
            ev
            and ev.get("access_mode") == "accounts"
            and not (settings().events_dir / event_id / "questions.json").is_file()
        )

    def collecting_page(event_id: str) -> HTMLResponse:
        ev = db().get_event(event_id) or {"name": event_id}
        return page(
            "collecting.html",
            {"event_name": ev["name"], "event_id": event_id, "title": "Вопросы ещё собираются"},
        )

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
                    raw.get("question_md"), 4000, "Текст вопроса", required=True
                ),
                "answer_md": I.md_field(raw.get("answer_md"), 1000, "Ответ", required=True),
                "accepted_md": I.md_field(raw.get("accepted_md"), 1000, "Зачётные ответы"),
                "comment_md": I.md_field(raw.get("comment_md"), 4000, "Комментарий"),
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

    def _question_error_page(
        request: Request,
        ev: dict,
        m: dict,
        values: dict,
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
                values=values,
                error=error,
                count=db().count_questions(ev["id"], request.session.get("user") or ""),
                min_questions=int(m["min_questions"]),
                max_questions=int(m["max_questions"]),
                q_image_url=I.upload_url(ev["id"], (q or {}).get("question_image")),
                a_image_url=I.upload_url(ev["id"], (q or {}).get("answer_image")),
                title="Вопрос",
            ),
            status_code=400,
        )

    def session_player_view(g: G.Game, login: str, error: str | None = None) -> dict:
        v = build_view(g, "player", settings(), login=login, error=error)
        base = f"/e/{g.event['id']}/play"
        v["base"] = base
        v["frag_url"] = f"{base}/frag"
        v["cmd_url"] = base
        return v

    def session_host_view(g: G.Game, error: str | None = None) -> dict:
        v = build_view(g, "host", settings(), error=error)
        base = f"/e/{g.event['id']}/host"
        v["base"] = base
        v["host_base"] = base
        v["frag_url"] = f"{base}/frag"
        v["cmd_url"] = f"{base}/cmd"
        return v

    def require_admin(request: Request) -> None:
        if not settings().admin_configured:
            raise HTTPException(
                503, "Админка не настроена: задайте ADMIN_USERNAME и ADMIN_PASSWORD."
            )
        if not request.session.get("admin"):
            next_url = request.url.path
            if request.headers.get("HX-Request") == "true":
                raise HTTPException(
                    401,
                    "Требуется вход",
                    headers={"HX-Redirect": f"/admin/login?next={quote(next_url, safe='/')}"},
                )
            raise AdminLoginRequired(next_url)

    def safe_next(value: str) -> str:
        return value if value.startswith("/admin") and not value.startswith("//") else "/admin"

    MAX_UPLOAD_FILES = 50
    MAX_UPLOAD_BYTES = config.MAX_UPLOAD_BYTES
    MAX_UNPACKED_BYTES = config.MAX_UNPACKED_BYTES

    def _validate_upload(filename: str, data: bytes) -> tuple[str, str | None]:
        """Возвращает (login, ошибка). Проверка имени, размера и zip-бомбы."""
        name = Path(filename or "").name
        if not name.lower().endswith(".pptx"):
            return "", "нужен файл .pptx"
        login = Path(name).stem.strip().lower()
        if not LOGIN_RE.match(login):
            return "", "имя файла не является логином (латиница, цифры, . _ -)"
        if len(data) > MAX_UPLOAD_BYTES:
            return login, "файл больше 50 МБ"
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total = sum(info.file_size for info in zf.infolist())
                if total > MAX_UNPACKED_BYTES:
                    return login, "распакованный размер больше 200 МБ"
        except (zipfile.BadZipFile, OSError):
            return login, "файл не является корректным pptx (zip)"
        return login, None

    def _validate_uploads(
        event_id: str, payloads: list[tuple[str, bytes]], replace_login: str | None = None
    ) -> tuple[dict[str, bytes], list[dict]]:
        """Проверяет файлы без записи в source: имя, размер, zip, пробный import_folder."""
        if not payloads:
            return {}, [{"id": event_id, "problem": "нет файлов"}]
        if len(payloads) > MAX_UPLOAD_FILES:
            return {}, [{"id": event_id, "problem": "больше 50 файлов за раз"}]
        staged: dict[str, bytes] = {}
        for filename, data in payloads:
            login, error = _validate_upload(filename, data)
            if error:
                return {}, [{"id": Path(filename or "").name, "problem": error}]
            if replace_login is not None and login != replace_login:
                return {}, [{"id": login, "problem": "имя файла должно совпадать с логином автора"}]
            if login in staged:
                return {}, [{"id": login, "problem": "повторяющийся логин в загрузке"}]
            staged[login] = data
        with tempfile.TemporaryDirectory(prefix="spyquiz-upload-") as tmp:
            tmp_source = Path(tmp)
            for login, data in staged.items():
                (tmp_source / f"{login}.pptx").write_bytes(data)
            from .importer import import_folder

            probe = import_folder(tmp_source)
            if probe.errors:
                return {}, [dict(e) for e in probe.errors]
        return staged, []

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
    def admin_login_page(request: Request, next: str = "/admin", error: str = ""):
        if not settings().admin_configured:
            return page(
                "admin_login.html",
                admin_view(
                    request,
                    error="Админка не настроена: задайте ADMIN_USERNAME и ADMIN_PASSWORD.",
                    next="/admin",
                    disabled=True,
                ),
                status_code=503,
            )
        if request.session.get("admin"):
            return RedirectResponse(safe_next(next), status_code=303)
        return page("admin_login.html", admin_view(request, error=error, next=next, disabled=False))

    @app.post("/admin/login")
    def admin_login(
        request: Request,
        username: str = Form(""),
        password: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
        next: str = Form("/admin"),
    ):
        if not settings().admin_configured:
            raise HTTPException(503, "Админка не настроена")
        check_csrf(request, csrf)
        ip = client_ip(request)
        key = f"admin:{ip}"
        if login_blocked(key):
            return page(
                "admin_login.html",
                admin_view(
                    request,
                    error="Слишком много попыток, подождите минуту",
                    next=next,
                    disabled=False,
                ),
                status_code=429,
            )
        ok_user = secrets.compare_digest(
            username.encode(), (settings().admin_username or "").encode()
        )
        ok_pass = secrets.compare_digest(
            password.encode(), (settings().admin_password or "").encode()
        )
        if not (ok_user and ok_pass):
            login_failed(key)
            return page(
                "admin_login.html",
                admin_view(request, error="Неверный логин или пароль.", next=next, disabled=False),
                status_code=401,
            )
        login_ok(key)
        request.session.clear()
        request.session["admin"] = True
        request.session["csrf_token"] = secrets.token_urlsafe(32)
        request.session["preview_unlocked"] = 0
        return RedirectResponse(safe_next(next), status_code=303)

    @app.post("/admin/logout")
    def admin_logout(request: Request, csrf: str = Form("", alias="_csrf")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/admin/login", status_code=303)

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def admin_events(request: Request):
        with G.LOCK:
            events = []
            for ev in db().list_events():
                row = db().load_game(ev["id"]) or {}
                authors = questions = warnings = 0
                rounds_count = 0
                round_sizes: list[int] = []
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
                        "status": ("Готово" if questions else "Черновик")
                        if (row.get("phase") or "SETUP") == "SETUP"
                        else (row.get("phase") or "SETUP"),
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
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            row = db().load_game(event_id) or {}
            phase = row.get("phase") or "SETUP"
            is_accounts = ev.get("access_mode") == "accounts"
            is_file_source = (ev.get("questions_source") or "form") == "file"
            if is_file_source and tab in ("questions", "presentations"):
                tab = "overview"
            if not is_file_source and tab in ("preview", "presentations"):
                tab = "questions"
            if not is_accounts and tab in ("members", "questions"):
                tab = "overview"
            data = None
            authors = questions = 0
            warnings: list[dict] = []
            round_sizes: list[int] = []
            members: list[dict] = []
            if is_accounts:
                members = accounts_members(event_id)
                questions = sum(m["count"] for m in members)
                authors = len({m["login"] for m in members if m["count"]})
                try:
                    data = service.event_data(settings().events_dir, ev)
                    round_sizes = [len(rnd) for rnd in data.rounds]
                except Exception:  # noqa: BLE001 — до сборки questions.json ещё нет
                    data = None
            else:
                try:
                    data = service.event_data(settings().events_dir, ev)
                    authors, questions = len(data.authors), len(data.questions)
                    warnings = list(data.warnings)
                    round_sizes = [len(rnd) for rnd in data.rounds]
                except Exception as e:  # noqa: BLE001 — ошибки импорта показываем, но не тексты
                    warnings = [{"id": "-", "problem": str(e)}]
            fallback = (
                settings().events_dir / event_id / "fallback" / f"{event_id}_game.html"
            ).is_file()
            source_dir = settings().events_dir / event_id / "source"
            sources = []
            if source_dir.is_dir():
                for path in sorted(source_dir.glob("*.pptx")):
                    if path.name.startswith("~$"):
                        continue
                    login = path.stem.strip().lower()
                    count = sum(1 for q in (data.questions if data else []) if q.author == login)
                    sources.append(
                        {
                            "login": login,
                            "name": path.name,
                            "count": count,
                            "size": path.stat().st_size,
                            "mtime": path.stat().st_mtime,
                            "date": datetime.fromtimestamp(path.stat().st_mtime).strftime(
                                "%d.%m.%Y %H:%M"
                            ),
                            "warn": sum(
                                1 for w in warnings if str(w.get("id", "")).startswith(login + "-")
                            ),
                        }
                    )
            rules = service.rules_text(settings().events_dir, event_id)
            snapshot = (
                settings().events_dir / event_id / "fallback" / f"{event_id}_state.json"
            ).is_file()
            status = event_status(ev, phase, len(members) if is_accounts else None, questions)
        return page(
            "admin_event.html",
            admin_view(
                request,
                event=ev,
                phase=phase,
                status=status,
                tab=tab,
                is_accounts=is_accounts,
                data=data,
                authors=authors,
                questions=questions,
                warnings=warnings,
                rounds_count=len(round_sizes),
                round_sizes=round_sizes,
                fallback=fallback,
                sources=sources,
                rules=rules,
                rules_html=md_to_html(rules),
                snapshot=snapshot,
                members=members,
                intake_open=bool(ev.get("intake_open")),
                intake_deadline=ev.get("intake_deadline_ts"),
                intake_error=_autoclose_errors.get(event_id, ""),
                questions_source=ev.get("questions_source") or "form",
                is_file_source=(ev.get("questions_source") or "form") == "file",
                host_login=ev.get("host_login") or "",
                title=ev["name"],
            ),
        )

    @app.post("/admin/create")
    def admin_create(
        request: Request,
        id: str = Form(...),
        name: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            try:
                ev, created = service.create_event_from_questions_json(
                    db(),
                    settings().events_dir,
                    id.strip().lower(),
                    name.strip() or None,
                )
            except service.RuleError as e:
                flash(request, str(e), "bad")
                return RedirectResponse("/admin", status_code=303)
            ensure_fallback(settings(), ev, db())
            rows = [
                {
                    "login": login,
                    "password": password or "",
                    "status": "created" if password else "existing",
                }
                for login, password in created
            ]
            return page(
                "admin_members_created.html",
                admin_view(
                    request,
                    event=ev,
                    rows=rows,
                    note="Мероприятие создано из questions.json. Пароли показываются один раз.",
                    title="Мероприятие создано",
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
                    note="Демо-мероприятие: пароль 1234 для u1–u4.",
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
                host_qr_visible=1,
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
            exports.regenerate_fallback(settings(), db(), event(event_id))
        flash(request, "Резервный комплект пересоздан", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=fallback", status_code=303)

    @app.post("/admin/events/{event_id}/regen-slug")
    def admin_regen_slug(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            service.regen_host_slug(db(), event_id)
        flash(request, "Ссылка ведущего перевыпущена", "ok")
        return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

    @app.get("/admin/events/{event_id}/totals.csv", dependencies=[Depends(require_admin)])
    def admin_totals_csv(event_id: str):
        with G.LOCK:
            event(event_id)
            g = load_ticked(event_id)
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
            load_ticked(event_id)
            return exports.state_response(settings(), event_id)

    @app.post("/admin/events/{event_id}/sources")
    async def admin_sources_upload(
        request: Request,
        event_id: str,
        files: list[UploadFile] = File(...),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        payloads: list[tuple[str, bytes]] = []
        for upload in files:
            payloads.append((upload.filename or "", await upload.read()))

        def work():
            with G.LOCK:
                row = db().load_game(event_id) or {}
                if (row.get("phase") or "SETUP") != "SETUP":
                    raise service.RuleError("презентации можно менять только в фазе SETUP")
                uploads, errors = _validate_uploads(event_id, payloads)
                if errors:
                    return {}, errors, None
                report = service.apply_source_change(
                    settings(), event_id, event(event_id), upload=uploads
                )
                if report["ok"]:
                    ensure_fallback(settings(), event(event_id), db())
                return uploads, [], report

        try:
            saved, errors, report = await run_in_threadpool(work)
        except service.RuleError as e:
            flash(request, str(e), "bad")
            return RedirectResponse(f"/admin/events/{event_id}?tab=presentations", status_code=303)
        if errors:
            flash(
                request,
                "Файлы не сохранены: " + "; ".join(f"{e['id']}: {e['problem']}" for e in errors),
                "bad",
            )
        elif not report or not report["ok"]:
            flash(
                request,
                "Файлы не сохранены: "
                + "; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"]),
                "bad",
            )
        else:
            flash(request, f"Загружено авторов: {len(saved)}. Вопросы пересобраны.", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=presentations", status_code=303)

    @app.post("/admin/events/{event_id}/sources/{login}/replace")
    async def admin_source_replace(
        request: Request,
        event_id: str,
        login: str,
        files: list[UploadFile] = File(...),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        payloads = [(upload.filename or "", await upload.read()) for upload in files]

        def work():
            with G.LOCK:
                row = db().load_game(event_id) or {}
                if (row.get("phase") or "SETUP") != "SETUP":
                    raise service.RuleError("презентации можно менять только в фазе SETUP")
                uploads, errors = _validate_uploads(event_id, payloads, replace_login=login.lower())
                if errors:
                    return errors, None
                report = service.apply_source_change(
                    settings(), event_id, event(event_id), upload=uploads
                )
                if report["ok"]:
                    ensure_fallback(settings(), event(event_id), db())
                return [], report

        try:
            errors, report = await run_in_threadpool(work)
        except service.RuleError as e:
            flash(request, str(e), "bad")
            return RedirectResponse(f"/admin/events/{event_id}?tab=presentations", status_code=303)
        if errors:
            flash(
                request,
                "Файл не заменён: " + "; ".join(f"{e['id']}: {e['problem']}" for e in errors),
                "bad",
            )
        elif not report or not report["ok"]:
            flash(
                request,
                "Файл не заменён: "
                + "; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"]),
                "bad",
            )
        else:
            flash(request, "Презентация заменена, вопросы пересобраны", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=presentations", status_code=303)

    @app.post("/admin/events/{event_id}/sources/{login}/delete")
    def admin_source_delete(
        request: Request, event_id: str, login: str, csrf: str = Form("", alias="_csrf")
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Сначала сбросьте игру", "bad")
                return RedirectResponse(
                    f"/admin/events/{event_id}?tab=presentations", status_code=303
                )
            report = service.apply_source_change(
                settings(), event_id, event(event_id), remove={login.lower()}
            )
            if report["ok"]:
                ensure_fallback(settings(), event(event_id), db())
                flash(request, "Автор удалён, вопросы пересобраны", "ok")
            else:
                flash(
                    request,
                    "Автор не удалён: "
                    + "; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"]),
                    "bad",
                )
        return RedirectResponse(f"/admin/events/{event_id}?tab=presentations", status_code=303)

    @app.get("/admin/new", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def admin_new_page(request: Request):
        return page("admin_new.html", admin_view(request, title="Новое мероприятие", report=None))

    @app.post("/admin/new")
    async def admin_new_event(
        request: Request,
        name: str = Form(""),
        id: str = Form(""),
        min_round_size: int = Form(4),
        access_mode: str = Form("accounts"),
        intake_deadline: str = Form(""),
        tz_offset_min: str = Form(""),
        files: list[UploadFile] = File([]),  # noqa: B008
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        event_id = id.strip().lower()
        if not service.EVENT_ID_RE.match(event_id):
            flash(request, "Недопустимый id мероприятия", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if db().get_event(event_id):
            flash(request, "Мероприятие уже существует", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if not 1 <= int(min_round_size) <= 20:
            flash(request, "Минимум вопросов в раунде должен быть от 1 до 20", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if (settings().events_dir / event_id / "questions.json").is_file():

            def create_from_json():
                with G.LOCK:
                    return service.create_event_from_questions_json(
                        db(),
                        settings().events_dir,
                        event_id,
                        name.strip() or None,
                        int(min_round_size),
                    )

            try:
                ev, created = await run_in_threadpool(create_from_json)
            except service.RuleError as e:
                flash(request, str(e), "bad")
                return RedirectResponse("/admin/new", status_code=303)
            with G.LOCK:
                ensure_fallback(settings(), ev, db())
            rows = [
                {
                    "login": login,
                    "password": password or "",
                    "status": "created" if password else "existing",
                }
                for login, password in created
            ]
            return page(
                "admin_members_created.html",
                admin_view(
                    request,
                    event=ev,
                    rows=rows,
                    note="Мероприятие создано из questions.json. Пароли показываются один раз.",
                    title="Мероприятие создано",
                ),
            )
        mode = access_mode if access_mode in ("accounts", "open") else "accounts"
        try:
            deadline = parse_deadline(intake_deadline, parse_tz_offset(tz_offset_min))
        except HTTPException:
            flash(request, "Неверный срок приёма или часовой пояс", "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if mode == "accounts":

            def create_accounts():
                with G.LOCK:
                    return service.create_accounts_event(
                        db(),
                        settings().events_dir,
                        event_id,
                        name=name.strip() or None,
                        min_round_size=int(min_round_size),
                        intake_deadline_ts=deadline,
                    )

            try:
                await run_in_threadpool(create_accounts)
            except service.RuleError as e:
                flash(request, str(e), "bad")
                return RedirectResponse("/admin/new", status_code=303)
            flash(request, "Мероприятие создано", "ok")
            return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
        payloads = [(upload.filename or "", await upload.read()) for upload in files]

        def work():
            with G.LOCK:
                root = service.event_dir(settings().events_dir, event_id)
                if root.exists():
                    raise service.RuleError("папка мероприятия уже существует")
                root.mkdir(parents=True)
                (root / "source").mkdir()
                created = False
                ok = False
                try:
                    uploads, errors = _validate_uploads(event_id, payloads)
                    if errors:
                        return errors, None
                    for login, data in uploads.items():
                        (root / "source" / f"{login}.pptx").write_bytes(data)
                    report = service.rebuild_event_from_sources(
                        settings(), event_id, name=name.strip() or None
                    )
                    if not report["ok"]:
                        return report["errors"], report
                    ev = service.create_event(
                        db(),
                        settings().events_dir,
                        event_id,
                        name=name.strip() or None,
                        min_round_size=min_round_size,
                    )
                    created = True
                    db().update_event(event_id, managed=1)
                    ensure_fallback(settings(), ev, db())
                    ok = True
                    return [], report
                finally:
                    if not ok:
                        if created:
                            db().delete_event(event_id)
                        shutil.rmtree(root, ignore_errors=True)

        try:
            errors, report = await run_in_threadpool(work)
        except service.RuleError as e:
            flash(request, str(e), "bad")
            return RedirectResponse("/admin/new", status_code=303)
        if errors:
            flash(
                request,
                "Мероприятие не создано: "
                + "; ".join(f"{e['id']}: {e['problem']}" for e in errors),
                "bad",
            )
            return RedirectResponse("/admin/new", status_code=303)
        flash(request, "Мероприятие создано", "ok")
        return RedirectResponse(f"/admin/events/{event_id}", status_code=303)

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
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            error = _limits_error(int(min_questions), int(max_questions))
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            login_norm = A.normalize_login(login)
            rows = []
            if not A.valid_login(login_norm):
                rows.append(
                    {
                        "login": login_norm or "-",
                        "password": "",
                        "status": "error",
                        "note": "логин: латиница, цифры, . _ -, длина 2–32",
                    }
                )
            elif login_norm == (settings().admin_username or "").lower():
                rows.append(
                    {
                        "login": login_norm,
                        "password": "",
                        "status": "error",
                        "note": (
                            "зарезервированный логин админа; используйте «Добавить меня участником»"
                        ),
                    }
                )
            else:
                user = db().get_user(login_norm)
                password = ""
                if user is None:
                    try:
                        password = A.generate_password(password_length, password_charset)
                    except ValueError as e:
                        flash(request, str(e), "bad")
                        return RedirectResponse(
                            f"/admin/events/{event_id}?tab=members", status_code=303
                        )
                    db().create_user(login_norm, A.hash_password(password))
                    status = "created"
                else:
                    status = "existing"
                db().add_membership(event_id, login_norm, int(min_questions), int(max_questions))
                rows.append({"login": login_norm, "password": password, "status": status})
            return _password_page(request, ev, rows, note="Пароль показывается один раз.")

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
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            error = _limits_error(int(min_questions), int(max_questions))
            if error:
                flash(request, error, "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            rows: list[dict] = []
            seen: set[str] = set()
            for raw in logins.splitlines():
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
                            "note": "недопустимый логин",
                        }
                    )
                    continue
                if login_norm == (settings().admin_username or "").lower():
                    rows.append(
                        {
                            "login": login_norm,
                            "password": "",
                            "status": "error",
                            "note": "зарезервированный логин админа",
                        }
                    )
                    continue
                user = db().get_user(login_norm)
                password = ""
                if user is None:
                    try:
                        password = A.generate_password(password_length, password_charset)
                    except ValueError as e:
                        flash(request, str(e), "bad")
                        return RedirectResponse(
                            f"/admin/events/{event_id}?tab=members", status_code=303
                        )
                    db().create_user(login_norm, A.hash_password(password))
                    status = "created"
                else:
                    status = "existing"
                db().add_membership(event_id, login_norm, int(min_questions), int(max_questions))
                rows.append({"login": login_norm, "password": password, "status": status})
            return _password_page(
                request,
                ev,
                rows,
                note=("Новые пароли показываются один раз; существующие аккаунты не менялись."),
            )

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
            if (
                ev.get("access_mode") != "accounts"
                or db().get_membership(event_id, login_norm) is None
            ):
                raise HTTPException(404, "участник не найден")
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
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            rows = []
            for raw in logins:
                login_norm = A.normalize_login(raw)
                if db().get_membership(event_id, login_norm) is None:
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
            if (
                ev.get("access_mode") != "accounts"
                or db().get_membership(event_id, login_norm) is None
            ):
                raise HTTPException(404, "участник не найден")
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Удаление участников доступно только до начала игры", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
            count = db().count_questions(event_id, login_norm)
            if not ev.get("intake_open") and count:
                flash(
                    request,
                    "Сначала откройте приём: у участника есть вопросы в собранном questions.json",
                    "bad",
                )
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
        admin_login = (settings().admin_username or "").lower()
        if not admin_login:
            raise HTTPException(503, "Админка не настроена")
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            password = ""
            if db().get_user(admin_login) is None:
                password = A.generate_password()
                db().create_user(admin_login, A.hash_password(password))
            if db().get_membership(event_id, admin_login) is None:
                db().add_membership(event_id, admin_login, 0, 10)
            rows = [
                {
                    "login": admin_login,
                    "password": password,
                    "status": "created" if password else "existing",
                }
            ]
            return _password_page(
                request,
                ev,
                rows,
                note="Запись админа-участника готова. Пароль показан один раз.",
            )

    @app.post("/admin/events/{event_id}/members/login-as-me")
    def admin_member_login_as_me(
        request: Request, event_id: str, csrf: str = Form("", alias="_csrf")
    ):
        require_admin(request)
        check_csrf(request, csrf)
        admin_login = (settings().admin_username or "").lower()
        if not admin_login:
            raise HTTPException(503, "Админка не настроена")
        with G.LOCK:
            ev = event(event_id)
            if (
                ev.get("access_mode") != "accounts"
                or db().get_membership(event_id, admin_login) is None
            ):
                flash(request, "Сначала добавьте себя участником", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=members", status_code=303)
        request.session["user"] = admin_login
        return RedirectResponse("/", status_code=303)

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
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            if host_norm and db().get_membership(event_id, host_norm) is None:
                flash(request, "Ведущий должен быть участником мероприятия", "bad")
            else:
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
        "/admin/events/{event_id}/preview",
        response_class=HTMLResponse,
        dependencies=[Depends(require_admin)],
    )
    def admin_preview(request: Request, event_id: str):
        from .render import html_with_images

        with G.LOCK:
            ev = event(event_id)
            g = load_ticked(event_id)
            urls = g.public_images
            all_questions = []
            for q in g.data.questions:
                all_questions.append(
                    {
                        "num": q.num,
                        "round": q.round,
                        "author": q.author,
                        "html": html_with_images(g, q.question_html, urls),
                        "image": urls.get(q.question_image or ""),
                        "answer": html_with_images(g, q.answer_html, urls),
                        "accepted": html_with_images(g, q.accepted_html, urls),
                        "comment": html_with_images(g, q.comment_html, urls),
                        "answer_image": urls.get(q.answer_image or ""),
                        "time": q.time_sec,
                    }
                )
            authors = sorted(g.data.authors)
            rounds = list(range(1, len(g.data.rounds) + 1))
        show_authors = request.query_params.get("authors") == "1"
        # фильтр по автору раскрывает авторство: применяется только при показе авторов
        author = request.query_params.get("author", "") if show_authors else ""
        round_filter = request.query_params.get("round", "")
        questions = [
            q
            for q in all_questions
            if (not author or q["author"] == author)
            and (not round_filter or str(q["round"]) == round_filter)
        ]
        return page(
            "admin_preview.html",
            admin_view(
                request,
                event=ev,
                unlocked=_preview_unlocked(request),
                questions=questions,
                authors=authors,
                rounds=rounds,
                show_authors=show_authors,
                selected_author=author,
                selected_round=round_filter,
                title=f"Просмотр — {ev['name']}",
            ),
        )

    @app.get(
        "/admin/events/{event_id}/questions-preview",
        response_class=HTMLResponse,
        dependencies=[Depends(require_admin)],
    )
    def admin_questions_preview(request: Request, event_id: str):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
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
            ev = event(event_id)
        target = "questions-preview" if ev.get("access_mode") == "accounts" else "preview"
        request.session["preview_unlocked"] = time.time()
        return RedirectResponse(f"/admin/events/{event_id}/{target}", status_code=303)

    @app.post("/admin/events/{event_id}/preview/hide")
    def admin_preview_hide(request: Request, event_id: str, csrf: str = Form("", alias="_csrf")):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
        target = "questions-preview" if ev.get("access_mode") == "accounts" else "preview"
        request.session["preview_unlocked"] = 0
        return RedirectResponse(f"/admin/events/{event_id}/{target}", status_code=303)

    @app.post("/admin/events/{event_id}/settings")
    def admin_settings(
        request: Request,
        event_id: str,
        name: str = Form(""),
        min_round_size: int = Form(4),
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
            fields: dict = {
                "name": name.strip() or ev["name"],
                "min_round_size": int(min_round_size),
            }
            fields["seed"] = secrets.randbits(31) if shuffle else ev["seed"]
            db().update_event(event_id, **fields)
            service._CACHE.clear()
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
            service._CACHE.clear()
            try:
                ensure_fallback(settings(), event(event_id), db())
            except service.RuleError as e:
                flash(request, f"Правила сохранены, но комплект не пересобран: {e}", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)
        flash(request, "Правила сброшены" if reset else "Правила сохранены", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=settings", status_code=303)

    @app.get("/admin/events/{event_id}/export.zip", dependencies=[Depends(require_admin)])
    def admin_export_zip(event_id: str, include_optional: int = 0):
        with G.LOCK:
            try:
                data = transfer.export_event(
                    settings(), db(), event_id, include_optional=bool(include_optional)
                )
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
        message = (
            "Мероприятие восстановлено: пользователей создано "
            f"{report['created_users']}, уже существовало {len(report['existing_users'])}, "
            f"вопросов {report['questions']}, фаза {report['phase']}"
        )
        if report.get("migrated_accounts"):
            message += (
                f"; аккаунты созданы со случайными паролями ({report['migrated_users']}) — "
                "сбросьте пароли на вкладке «Участники»"
            )
        flash(request, message, "ok")
        return RedirectResponse(f"/admin/events/{report['event_id']}", status_code=303)

    @app.get("/admin/events/{event_id}/fallback/game.html", dependencies=[Depends(require_admin)])
    def admin_fallback_download(event_id: str):
        with G.LOCK:
            return exports.fallback_response(settings(), db(), event_id)

    @app.get("/admin/template.pptx", dependencies=[Depends(require_admin)])
    def admin_template():
        path = Path(__file__).resolve().parent.parent / "template.pptx"
        return FileResponse(
            path,
            filename="template.pptx",
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )

    # ---------- экраны ----------
    def require_host_session(request: Request, event_id: str) -> dict:
        """Ведущий accounts-мероприятия: host_login или админ (ТЗ 10)."""
        if request.session.get("admin"):
            return event(event_id)
        user = current_user(request)
        if not user:
            raise UserLoginRequired(request_target(request))
        ev = event(event_id)
        if ev.get("access_mode") != "accounts":
            raise HTTPException(404, "мероприятие не найдено")
        if not (ev.get("host_login") and user == ev["host_login"]):
            raise HTTPException(403, "вы не ведущий этого мероприятия")
        return ev

    @app.get("/e/{event_id}/tv", response_class=HTMLResponse)
    def tv(event_id: str):
        with G.LOCK:
            event(event_id)
            if questions_missing(event_id):
                return collecting_page(event_id)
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
            if questions_missing(event_id):
                return collecting_page(event_id)
            g = load_ticked(event_id)
            return page("host.html", build_view(g, "host", settings()))

    @app.get("/e/{event_id}/h/{slug}/frag")
    def host_frag(event_id: str, slug: str, v: int = -1):
        with G.LOCK:
            host_event(event_id, slug)
            if questions_missing(event_id):
                return HTMLResponse(
                    '<div class="notice">Вопросы ещё собираются</div>',
                    headers={"Cache-Control": "no-store"},
                )
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            return fragment(build_view(g, "host", settings()), "_app_host.html", v)

    @app.post("/e/{event_id}/h/{slug}/cmd/{cmd}")
    async def host_cmd(event_id: str, slug: str, cmd: str, request: Request, v: int = -1):
        form = {k: val for k, val in (await request.form()).items() if val not in (None, "")}
        try:
            return await run_in_threadpool(
                do_host, event_id, slug, cmd, form, v
            )  # LOCK и БД — вне event loop
        except service.RuleError as e:
            if questions_missing(event_id):
                raise HTTPException(409, "Вопросы ещё собираются") from e
            raise

    @app.get("/e/{event_id}/h/{slug}/totals.csv")
    def host_totals_csv(event_id: str, slug: str):
        """Итоги таблицей: «;», UTF-8 с BOM (Excel открывает кириллицу); только данные таблицы."""
        with G.LOCK:
            host_event(event_id, slug)
            g = load_ticked(event_id)
            if g.phase != "TOTALS":
                raise HTTPException(409, "итоги ещё не подведены")
            data = exports.totals_csv(g)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{event_id}_totals.csv"'},
        )

    @app.get("/e/{event_id}/h/{slug}/fallback/game.html")
    def host_fallback(event_id: str, slug: str):
        with G.LOCK:
            host_event(event_id, slug)
            return exports.fallback_response(settings(), db(), event_id)

    @app.get("/e/{event_id}/h/{slug}/fallback/state.json")
    def host_state(event_id: str, slug: str):
        """Снимок состояния для продолжения игры в резервном HTML (пишется после каждой команды)."""
        host_event(event_id, slug)
        with G.LOCK:
            load_ticked(event_id)  # дотянуть фазу по дедлайну и записать снимок
            return exports.state_response(settings(), event_id)

    @app.post("/e/{event_id}/h/{slug}/fallback")
    def host_fallback_regen(event_id: str, slug: str):
        host_event(event_id, slug)
        with G.LOCK:
            exports.regenerate_fallback(settings(), db(), event(event_id))
        return RedirectResponse(f"/e/{event_id}/h/{slug}", status_code=303)

    # --- ведущий по аккаунту (ТЗ 10): те же экраны, идентичность из сессии ---
    @app.get("/e/{event_id}/host", response_class=HTMLResponse)
    def host_session_page(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            if questions_missing(event_id):
                return collecting_page(event_id)
            g = load_ticked(event_id)
            view = session_host_view(g)
            view["csrf"] = csrf_token(request)
            return page("host.html", view)

    @app.get("/e/{event_id}/host/frag")
    def host_session_frag(event_id: str, request: Request, v: int = -1):
        require_host_session(request, event_id)
        with G.LOCK:
            if questions_missing(event_id):
                return HTMLResponse(
                    '<div class="notice">Вопросы ещё собираются</div>',
                    headers={"Cache-Control": "no-store"},
                )
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            view = session_host_view(g)
            view["csrf"] = csrf_token(request)
            return fragment(view, "_app_host.html", v)

    @app.post("/e/{event_id}/host/cmd/{cmd}")
    async def host_session_cmd(event_id: str, cmd: str, request: Request, v: int = -1):
        require_host_session(request, event_id)
        form = {k: val for k, val in (await request.form()).items() if val not in (None, "")}
        check_session_csrf(request, str(form.get("_csrf", "")))
        try:
            return await run_in_threadpool(do_host_core, event_id, cmd, form, v, True)
        except service.RuleError as e:
            if questions_missing(event_id):
                raise HTTPException(409, "Вопросы ещё собираются") from e
            raise

    @app.get("/e/{event_id}/host/totals.csv")
    def host_session_totals_csv(event_id: str, request: Request):
        require_host_session(request, event_id)
        with G.LOCK:
            g = load_ticked(event_id)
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
            load_ticked(event_id)
            return exports.state_response(settings(), event_id)

    @app.post("/e/{event_id}/host/fallback")
    def host_session_fallback_regen(event_id: str, request: Request):
        require_host_session(request, event_id)
        check_session_csrf(request)
        with G.LOCK:
            exports.regenerate_fallback(settings(), db(), event(event_id))
        return RedirectResponse(f"/e/{event_id}/host", status_code=303)

    @app.get("/e/{event_id}/join", response_class=HTMLResponse)
    def join_page(request: Request, event_id: str, error: str = ""):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                if current_user(request):
                    return RedirectResponse(f"/e/{event_id}/play", status_code=303)
                return RedirectResponse(
                    f"/?next={quote(f'/e/{event_id}/play', safe='/')}", status_code=303
                )
            return page(
                "join.html", {"event_name": ev["name"], "event_id": event_id, "error": error}
            )

    @app.post("/e/{event_id}/join")
    def join(event_id: str, login: str = Form(...)):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                raise HTTPException(403, "вход по логину без пароля отключён")
            g = load_ticked(event_id)
            try:
                g.join(db(), login.strip())
            except service.RuleError as e:
                return RedirectResponse(f"/e/{event_id}/join?error={e}", status_code=303)
        return RedirectResponse(f"/e/{event_id}/p/{login.strip().lower()}", status_code=303)

    @app.get("/e/{event_id}/p/{login}", response_class=HTMLResponse)
    def player(event_id: str, login: str):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                return RedirectResponse(f"/e/{event_id}/play", status_code=303)
            g = load_ticked(event_id)
            if g.player(login) is None:
                return RedirectResponse(f"/e/{event_id}/join", status_code=303)
            return page("player.html", build_view(g, "player", settings(), login=login))

    @app.get("/e/{event_id}/p/{login}/frag")
    def player_frag(event_id: str, login: str, v: int = -1):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                raise HTTPException(403, "вход по логину из URL отключён")
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            if g.player(login) is None:
                raise HTTPException(404)
            return fragment(build_view(g, "player", settings(), login=login), "_app_player.html", v)

    @app.post("/e/{event_id}/p/{login}/answer")
    async def player_answer(event_id: str, login: str, request: Request, v: int = -1):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                raise HTTPException(403, "вход по логину из URL отключён")
        form = await request.form()
        return await run_in_threadpool(do_player, event_id, login, "answer", dict(form), v)

    @app.post("/e/{event_id}/p/{login}/accuse")
    async def player_accuse(event_id: str, login: str, request: Request, v: int = -1):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                raise HTTPException(403, "вход по логину из URL отключён")
        form = await request.form()
        return await run_in_threadpool(do_player, event_id, login, "accuse", dict(form), v)

    @app.post("/e/{event_id}/p/{login}/skip")
    def player_skip(event_id: str, login: str, v: int = -1):
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") == "accounts":
                raise HTTPException(403, "вход по логину из URL отключён")
        return do_player(event_id, login, "skip", {}, v)

    # --- игрок по аккаунту (ТЗ 4.4, 10): /e/{id}/play и действия по сессии ---
    @app.get("/e/{event_id}/play", response_class=HTMLResponse)
    def play(event_id: str, request: Request):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            if ev.get("intake_open"):
                raise HTTPException(403, "приём вопросов ещё открыт")
            activate_member(event_id, user)
            g = load_ticked(event_id)
            view = session_player_view(g, user)
            view["csrf"] = csrf_token(request)
            return page("player.html", view)

    @app.get("/e/{event_id}/play/frag")
    def play_frag(event_id: str, request: Request, v: int = -1):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            if ev.get("intake_open"):
                raise HTTPException(403, "приём вопросов ещё открыт")
            activate_member(event_id, user)
            if unchanged(event_id, v):
                return Response(status_code=304)
            g = load_ticked(event_id)
            view = session_player_view(g, user)
            view["csrf"] = csrf_token(request)
            return fragment(view, "_app_player.html", v)

    @app.post("/e/{event_id}/play/answer")
    async def play_answer(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        form = await request.form()
        check_session_csrf(request, str(form.get("_csrf", "")))
        return await run_in_threadpool(do_player, event_id, user, "answer", dict(form), v, True)

    @app.post("/e/{event_id}/play/accuse")
    async def play_accuse(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        form = await request.form()
        check_session_csrf(request, str(form.get("_csrf", "")))
        return await run_in_threadpool(do_player, event_id, user, "accuse", dict(form), v, True)

    @app.post("/e/{event_id}/play/skip")
    def play_skip(event_id: str, request: Request, v: int = -1):
        _, user = require_member(request, event_id)
        check_session_csrf(request)
        return do_player(event_id, user, "skip", {}, v, True)

    # ---------- форма вопросов участника (ТЗ 7) ----------
    @app.get("/e/{event_id}/questions", response_class=HTMLResponse)
    def questions_list(event_id: str, request: Request):
        ev, user = require_member(request, event_id)
        with G.LOCK:
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            rows = db().list_questions(event_id, user)
            file_source = (ev.get("questions_source") or "form") == "file"
            return page(
                "questions.html",
                user_view(
                    request,
                    event=ev,
                    membership=m,
                    file_source=file_source,
                    questions=[] if file_source else rows,
                    count=0 if file_source else len(rows),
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
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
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
                    values=question_form_values(),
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
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            if db().count_questions(event_id, user) >= int(m["max_questions"]):
                flash(request, "Достигнут максимум вопросов", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            fields, error, saved, to_delete = _process_question_sync(
                event_id, user, None, raw, q_data, q_name, a_data, a_name
            )
            if error:
                values = question_form_values()
                values.update(
                    {
                        "question_md": question_md,
                        "answer_md": answer_md,
                        "accepted_md": accepted_md,
                        "comment_md": comment_md,
                        "time_sec": time_sec,
                    }
                )
                return _question_error_page(request, ev, m, values, error)
            try:
                idx = db().next_question_idx(event_id, user)
                db().upsert_question(event_id, user, idx, **fields)
            except Exception:
                for rel in saved:
                    I.delete_upload(settings(), rel)
                raise
            for rel in to_delete:
                I.delete_upload(settings(), rel)
            flash(request, "Вопрос сохранён", "ok")
            return RedirectResponse(f"/e/{event_id}/questions", status_code=303)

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
        accepted_html = sanitize_html(md_to_html(accepted_md or ""))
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
            "qr_host_src": None,
            "host_url": None,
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
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            q = db().get_question(event_id, user, idx)
            if q is None or (ev.get("questions_source") or "form") == "file":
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
                    values=question_form_values(q),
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
            maybe_autoclose(event_id)
            ev = db().get_event(event_id) or ev
            m = db().get_membership(event_id, user)
            if m is None:
                raise HTTPException(403, "вы не участник этого мероприятия")
            q = db().get_question(event_id, user, idx)
            if q is None or (ev.get("questions_source") or "form") == "file":
                raise HTTPException(404, "вопрос не найден")
            if not ev.get("intake_open"):
                flash(request, "Приём вопросов закрыт", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
            fields, error, saved, to_delete = _process_question_sync(
                event_id, user, q, raw, q_data, q_name, a_data, a_name
            )
            if error:
                values = question_form_values(q)
                values.update(
                    {
                        "question_md": question_md,
                        "answer_md": answer_md,
                        "accepted_md": accepted_md,
                        "comment_md": comment_md,
                        "time_sec": time_sec,
                    }
                )
                return _question_error_page(request, ev, m, values, error, q)
            try:
                db().upsert_question(event_id, user, idx, **fields)
            except Exception:
                for rel in saved:
                    I.delete_upload(settings(), rel)
                raise
            for rel in to_delete:
                I.delete_upload(settings(), rel)
            flash(request, "Вопрос обновлён", "ok")
            return RedirectResponse(f"/e/{event_id}/questions", status_code=303)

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
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/e/{event_id}/questions", status_code=303)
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

    def _preview_data_uri(data: bytes | None, name: str, rel: str | None) -> str:
        if data is not None:
            cleaned, ext = I.validate_image(name, data)
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
            }[ext]
            return f"data:{mime};base64,{base64.b64encode(cleaned).decode('ascii')}"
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
        row = db().load_game(event_id) or {}
        if (row.get("phase") or "SETUP") != "SETUP":
            return False, "Сначала сбросьте игру"
        report = service.build_questions_from_db(settings(), db(), event_id)
        if not report["ok"]:
            return False, "; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"])
        db().update_event(event_id, intake_open=0)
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
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)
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
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)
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
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            if (ev.get("questions_source") or "form") == "file":
                flash(request, "Вопросы загружены из файла", "bad")
                return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)
            row = db().load_game(event_id) or {}
            if (row.get("phase") or "SETUP") != "SETUP":
                flash(request, "Сначала сбросьте игру", "bad")
            elif ev.get("intake_open"):
                flash(request, "Сначала закройте приём", "bad")
            else:
                ok, message = _close_intake(event_id)
                flash(request, "Пересобрано: " + message, "ok" if ok else "bad")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

    @app.post("/admin/events/{event_id}/intake/deadline")
    def admin_intake_deadline(
        request: Request,
        event_id: str,
        intake_deadline: str = Form(""),
        tz_offset_min: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        try:
            deadline = parse_deadline(intake_deadline, parse_tz_offset(tz_offset_min))
        except HTTPException:
            flash(request, "Неверный срок приёма", "bad")
            return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            db().update_event(event_id, intake_deadline_ts=deadline)
            flash(request, "Срок приёма обновлён", "ok")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

    @app.post("/admin/events/{event_id}/intake")
    def admin_intake_toggle(
        request: Request,
        event_id: str,
        intake_open: str = Form(""),
        csrf: str = Form("", alias="_csrf"),
    ):
        require_admin(request)
        check_csrf(request, csrf)
        with G.LOCK:
            ev = event(event_id)
            if ev.get("access_mode") != "accounts":
                raise HTTPException(404, "мероприятие не найдено")
            if intake_open:
                row = db().load_game(event_id) or {}
                if (row.get("phase") or "SETUP") != "SETUP":
                    flash(request, "Сначала сбросьте игру", "bad")
                else:
                    db().update_event(event_id, intake_open=1)
                    flash(request, "Приём вопросов открыт", "ok")
            else:
                ok, message = _close_intake(event_id)
                flash(request, message, "ok" if ok else "bad")
        return RedirectResponse(f"/admin/events/{event_id}?tab=questions", status_code=303)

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
