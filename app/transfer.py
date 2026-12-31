"""ZIP-выгрузка и урезанный импорт мероприятия: участники, игроки, команды, вопросы.

Ход игры (фаза, ответы, отметки, обвинения, skips) не переносится: после импорта мероприятие
в фазе SETUP. Старые архивы с game.json читаются только ради players/teams.
"""

import io
import json
import re
import shutil
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from . import service
from .config import MAX_IMPORT_BYTES, MAX_UNPACKED_BYTES
from .game import MAX_TEAM_NAME
from .loader import LOGIN_RE, MAX_TIME, MIN_TIME
from .service import DEFAULT_TEAM_NAMES, effective_host

FORMAT = 1
MAX_ZIP_FILES = 2000
ALLOWED_FILES = {
    "manifest.json",
    "event.json",
    "rules.md",
    "users.json",
    "memberships.json",
    "questions_db.json",
    "players.json",
    "game.json",  # совместимость: только players/teams
    "questions.json",
}
ALLOWED_DIRS = {"uploads", "assets"}
EVENT_FIELDS = (
    "id",
    "name",
    "seed",
    "min_round_size",
    "host_login",
    "intake_open",
    "is_mock",
    "round_mode",
)


class TransferError(ValueError):
    """Ошибка архива: текст показывается администратору."""


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


def _row(row: dict, keys) -> dict:
    return {k: row[k] for k in keys if k in row}


def export_event(settings, db, event_id: str) -> bytes:
    ev = db.get_event(event_id)
    if ev is None:
        raise TransferError("мероприятие не найдено")
    root = service.event_dir(settings.events_dir, event_id)
    members = db.list_memberships(event_id)
    users = []
    for m in members:
        user = db.get_user(m["login"])
        if user:
            users.append({"login": user["login"], "password_hash": user["password_hash"]})
    players = {
        "teams": [{"idx": idx, "name": name} for idx, name in db.list_teams(event_id).items()],
        "players": [
            {
                "login": p["login"],
                "team": p["team"],
                "is_captain": bool(p["is_captain"]),
            }
            for p in db.list_players(event_id)
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            _json_bytes(
                {
                    "format": FORMAT,
                    "exported_at": datetime.now(UTC).isoformat(),
                    "app": "spy_quiz",
                    "event_id": event_id,
                }
            ),
        )
        zf.writestr("event.json", _json_bytes(_row(ev, EVENT_FIELDS)))
        zf.writestr("rules.md", service.rules_text(settings.events_dir, event_id))
        zf.writestr("users.json", _json_bytes(users))
        zf.writestr(
            "memberships.json",
            _json_bytes(
                [
                    {
                        "login": m["login"],
                        "min_questions": int(m["min_questions"]),
                        "max_questions": int(m["max_questions"]),
                    }
                    for m in members
                ]
            ),
        )
        zf.writestr(
            "questions_db.json",
            _json_bytes(
                [
                    _row(
                        q,
                        (
                            "author",
                            "idx",
                            "question_md",
                            "answer_md",
                            "accepted_md",
                            "comment_md",
                            "question_image",
                            "answer_image",
                            "time_sec",
                        ),
                    )
                    for q in db.list_questions(event_id)
                ]
            ),
        )
        zf.writestr("players.json", _json_bytes(players))
        uploads = Path(settings.data_dir) / "uploads" / event_id
        if uploads.is_dir():
            for path in sorted(uploads.rglob("*")):
                if path.is_file():
                    zf.write(path, Path("uploads") / path.relative_to(uploads))
        for name in ("questions.json",):
            path = root / name
            if path.is_file():
                zf.write(path, name)
        assets = root / "assets"
        if assets.is_dir():
            for path in sorted(assets.rglob("*")):
                if path.is_file():
                    zf.write(path, Path("assets") / path.relative_to(assets))
    return buf.getvalue()


def _check_name(name: str) -> bool:
    if not name or name.startswith("/") or name.startswith("\\") or "\\" in name or ":" in name:
        return False
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in ALLOWED_FILES
    return parts[0] in ALLOWED_DIRS


def _load_json(zf, name: str):
    try:
        return json.loads(zf.read(name).decode("utf-8"))
    except KeyError as e:
        raise TransferError(f"в архиве нет файла {name}") from e
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise TransferError(f"файл {name} не является корректным JSON") from e


def _check_login(login) -> str:
    if not isinstance(login, str) or not LOGIN_RE.match(login) or not 2 <= len(login) <= 32:
        raise TransferError(f"недопустимый логин: {login!r}")
    return login


def _check_hash(password_hash) -> str:
    if not isinstance(password_hash, str) or len(password_hash.split("$")) != 6:
        raise TransferError("некорректный хэш пароля в users.json")
    if not password_hash.startswith("scrypt$"):
        raise TransferError("некорректный хэш пароля в users.json")
    return password_hash


_UPLOAD_REL_RE = re.compile(
    r"^uploads/([a-z0-9][a-z0-9_-]{0,63})/([a-z0-9_.\-]{2,32})/"
    r"([a-f0-9]{32}\.(?:png|jpg|gif|webp))$"
)


def _rewrite_images(questions: list[dict], old_id: str, new_id: str, names: set[str]) -> None:
    for row in questions:
        for field in ("question_image", "answer_image"):
            rel = row.get(field)
            if not rel:
                continue
            match = _UPLOAD_REL_RE.match(rel) if isinstance(rel, str) else None
            if not match:
                raise TransferError(f"questions_db.json: недопустимый путь картинки {rel!r}")
            event_part, author, name = match.groups()
            if author != row["author"]:
                raise TransferError(
                    "questions_db.json: автор картинки не совпадает с автором вопроса"
                )
            if event_part not in (old_id, new_id):
                raise TransferError("questions_db.json: картинка принадлежит другому мероприятию")
            if f"uploads/{author}/{name}" not in names:
                raise TransferError(
                    f"questions_db.json: файл картинки отсутствует в архиве ({rel})"
                )
            row[field] = f"uploads/{new_id}/{author}/{name}"


def _check_questions(rows) -> list[dict]:
    if not isinstance(rows, list):
        raise TransferError("questions_db.json должен быть списком")
    for row in rows:
        if not isinstance(row, dict):
            raise TransferError("строка questions_db.json должна быть объектом")
        _check_login(row.get("author"))
        idx = row.get("idx")
        if not isinstance(idx, int) or idx < 1:
            raise TransferError("questions_db.json: неверный idx")
        for field in ("question_md", "answer_md", "accepted_md", "comment_md"):
            if not isinstance(row.get(field, ""), str):
                raise TransferError(f"questions_db.json: {field} должен быть строкой")
        t = row.get("time_sec")
        if t is not None and (not isinstance(t, int) or not MIN_TIME <= t <= MAX_TIME):
            raise TransferError("questions_db.json: time_sec вне диапазона")
    return rows


def _read_players(payload, member_logins: set[str]) -> tuple[list[dict], list[dict]]:
    """players.json (или старый game.json): только players/teams, остальное игнорируется."""
    if not isinstance(payload, dict):
        raise TransferError("players.json должен быть объектом")
    raw_teams = payload.get("teams", [])
    raw_players = payload.get("players", [])
    if not isinstance(raw_teams, list) or not isinstance(raw_players, list):
        raise TransferError("players.json: teams и players должны быть списками")
    teams = []
    for t in raw_teams:
        if not isinstance(t, dict) or t.get("idx") not in (1, 2):
            raise TransferError("players.json: idx команды должен быть 1 или 2")
        name = t.get("name", "")
        if not isinstance(name, str) or len(name) > MAX_TEAM_NAME:
            raise TransferError("players.json: имя команды слишком длинное")
        teams.append({"idx": int(t["idx"]), "name": name})
    players = []
    for p in raw_players:
        if not isinstance(p, dict):
            raise TransferError("players.json: игрок должен быть объектом")
        login = _check_login(p.get("login"))
        if login not in member_logins:
            raise TransferError(f"игрок {login} не состоит в мероприятии")
        team = p.get("team")
        if team not in (None, 1, 2):
            raise TransferError("players.json: team должен быть 1, 2 или null")
        players.append(
            {
                "login": login,
                "team": team,
                "is_captain": bool(p.get("is_captain")) and team is not None,
            }
        )
    # не более одного капитана на команду: остаётся первый
    seen: set[int] = set()
    for p in players:
        if p["team"] in (1, 2) and p["is_captain"]:
            if p["team"] in seen:
                p["is_captain"] = False
            else:
                seen.add(p["team"])
    return teams, players


def import_event(settings, db, data: bytes, event_id: str) -> dict:
    """Урезанный импорт: мероприятие, участники, игроки, команды, вопросы; фаза SETUP."""
    if len(data) > MAX_IMPORT_BYTES:
        raise TransferError("архив больше 500 МБ")
    event_id = (event_id or "").strip().lower()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as e:
        raise TransferError("файл не является корректным ZIP") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_FILES:
            raise TransferError("в архиве слишком много файлов")
        if sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
            raise TransferError("распакованный размер больше 200 МБ")
        for info in infos:
            if info.is_dir():
                continue
            if not _check_name(info.filename):
                raise TransferError(f"недопустимое имя файла в архиве: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise TransferError(f"симлинк в архиве: {info.filename}")
            if info.flag_bits & 0x1:
                raise TransferError(f"зашифрованный файл в архиве: {info.filename}")
        manifest = _load_json(zf, "manifest.json")
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise TransferError("manifest.json должен быть объектом с format=1")
        event = _load_json(zf, "event.json")
        if not isinstance(event, dict):
            raise TransferError("event.json должен быть объектом")
        name = event.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise TransferError("event.json: name должен быть непустой строкой до 200 символов")
        seed = event.get("seed")
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise TransferError("event.json: seed должен быть целым числом")
        min_round_size = event.get("min_round_size")
        if (
            not isinstance(min_round_size, int)
            or isinstance(min_round_size, bool)
            or not 1 <= min_round_size <= 20
        ):
            raise TransferError("event.json: min_round_size должен быть целым от 1 до 20")
        if not event_id:
            event_id = str(event.get("id") or "").strip().lower()
        if not service.EVENT_ID_RE.match(event_id):
            raise TransferError("недопустимый id мероприятия")
        if db.get_event(event_id) is not None:
            raise TransferError("id мероприятия уже занят")
        names = {info.filename for info in infos if not info.is_dir()}
        old_id = str(event.get("id") or event_id).strip().lower()
        users = _load_json(zf, "users.json")
        memberships = _load_json(zf, "memberships.json")
        questions = _check_questions(_load_json(zf, "questions_db.json"))
        if not isinstance(users, list) or not isinstance(memberships, list):
            raise TransferError("users.json и memberships.json должны быть списками")
        user_logins: set[str] = set()
        for user in users:
            if not isinstance(user, dict):
                raise TransferError("users.json: строка должна быть объектом")
            user_logins.add(_check_login(user.get("login")))
            _check_hash(user.get("password_hash"))
        member_logins: set[str] = set()
        for m in memberships:
            if not isinstance(m, dict):
                raise TransferError("memberships.json: строка должна быть объектом")
            login = _check_login(m.get("login"))
            if login not in user_logins:
                raise TransferError(f"участник {login} без записи в users.json")
            member_logins.add(login)
        for row in questions:
            if row["author"] not in member_logins:
                raise TransferError(f"автор {row['author']} не состоит в мероприятии")
        _rewrite_images(questions, old_id, event_id, names)
        if "players.json" in names:
            teams, players = _read_players(_load_json(zf, "players.json"), member_logins)
        elif "game.json" in names:
            teams, players = _read_players(_load_json(zf, "game.json"), member_logins)
        else:
            teams, players = [], []
        with tempfile.TemporaryDirectory(prefix="spyquiz-import-") as tmp:
            stage = Path(tmp)
            zf.extractall(stage)
            event_dir = settings.events_dir / event_id
            uploads_dir = Path(settings.data_dir) / "uploads" / event_id
            if event_dir.exists():
                raise TransferError("папка мероприятия уже существует")
            event_dir.mkdir(parents=True)
            uploads_dir.mkdir(parents=True, exist_ok=True)
            try:
                for name in ("questions.json", "rules.md"):
                    src = stage / name
                    if src.is_file():
                        shutil.copy2(src, event_dir / name)
                for folder in ("assets",):
                    src = stage / folder
                    if src.is_dir():
                        shutil.copytree(src, event_dir / folder)
                src_uploads = stage / "uploads"
                if src_uploads.is_dir():
                    shutil.copytree(src_uploads, uploads_dir, dirs_exist_ok=True)
                existing_users: list[str] = []
                created_users = 0
                with db.conn:
                    db.create_event(
                        event_id,
                        str(event["name"]),
                        seed=int(event["seed"]),
                        min_round_size=int(event["min_round_size"]),
                        is_mock=bool(event.get("is_mock")),
                        managed=True,
                        host_login=event.get("host_login") or None,
                        intake_open=False,
                        # старые архивы без поля — by_order
                        round_mode=(
                            event.get("round_mode")
                            if event.get("round_mode") in service.ROUND_MODES
                            else "by_order"
                        ),
                        commit=False,
                    )
                    for user in users:
                        login = user["login"]
                        if db.get_user(login) is not None:
                            existing_users.append(login)
                            continue
                        db.conn.execute(
                            "INSERT INTO users(login,password_hash,created_at) VALUES(?,?,?)",
                            (login, user["password_hash"], time.time()),
                        )
                        created_users += 1
                    for m in memberships:
                        db.conn.execute(
                            "INSERT INTO memberships(event_id,login,min_questions,max_questions)"
                            " VALUES(?,?,?,?)",
                            (
                                event_id,
                                m["login"],
                                int(m.get("min_questions", 0)),
                                int(m.get("max_questions", 10)),
                            ),
                        )
                    for row in questions:
                        db.conn.execute(
                            "INSERT INTO questions(event_id,author,idx,question_md,answer_md,"
                            "accepted_md,comment_md,question_image,answer_image,time_sec,updated_at)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                event_id,
                                row["author"],
                                int(row["idx"]),
                                row.get("question_md", ""),
                                row.get("answer_md", ""),
                                row.get("accepted_md", ""),
                                row.get("comment_md", ""),
                                row.get("question_image"),
                                row.get("answer_image"),
                                row.get("time_sec"),
                                time.time(),
                            ),
                        )
                    for t in teams:
                        db.conn.execute(
                            "INSERT INTO teams(event_id,idx,name) VALUES(?,?,?)",
                            (event_id, int(t["idx"]), t["name"]),
                        )
                    for idx, default_name in enumerate(DEFAULT_TEAM_NAMES, start=1):
                        if all(int(t["idx"]) != idx for t in teams):
                            db.conn.execute(
                                "INSERT INTO teams(event_id,idx,name) VALUES(?,?,?)",
                                (event_id, idx, default_name),
                            )
                    host = effective_host(
                        {"host_login": event.get("host_login") or None},
                        (settings.admin_username or "").lower(),
                    )
                    host_captain_removed = False
                    for p in players:
                        if host and p["login"] == host and p["is_captain"]:
                            p["is_captain"] = False  # ведущий не может быть капитаном
                            host_captain_removed = True
                        db.conn.execute(
                            "INSERT INTO players(event_id,login,team,is_captain) VALUES(?,?,?,?)",
                            (event_id, p["login"], p["team"], int(p["is_captain"])),
                        )
                    for login in member_logins:
                        if all(p["login"] != login for p in players):
                            db.conn.execute(
                                "INSERT INTO players(event_id,login,team,is_captain)"
                                " VALUES(?,?,?,?)",
                                (event_id, login, None, 0),
                            )
                    ev = db.get_event(event_id)
                    assert ev is not None
                    if (event_dir / "questions.json").is_file():
                        service._clear_caches()
                        from .fallback import ensure_fallback

                        ensure_fallback(settings, ev, db)
            except Exception:
                shutil.rmtree(event_dir, ignore_errors=True)
                shutil.rmtree(uploads_dir, ignore_errors=True)
                shutil.rmtree(Path(settings.data_dir) / "public" / event_id, ignore_errors=True)
                raise
            service._clear_caches()
            return {
                "ok": True,
                "event_id": event_id,
                "created_users": created_users,
                "existing_users": existing_users,
                "questions": len(questions),
                "players": len(players),
                "teams_transferred": bool(teams),
                "host_captain_removed": host_captain_removed,
                "phase": "SETUP",
            }
