"""ZIP-выгрузка и восстановление мероприятия (ТЗ 11)."""

import io
import json
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from . import service
from .config import MAX_IMPORT_BYTES, MAX_UNPACKED_BYTES
from .loader import LOGIN_RE, MAX_TIME, MIN_TIME

FORMAT = 1
MAX_ZIP_FILES = 2000
ALLOWED_FILES = {
    "manifest.json",
    "event.json",
    "rules.md",
    "users.json",
    "memberships.json",
    "questions_db.json",
    "game.json",
    "questions.json",
}
ALLOWED_DIRS = {"uploads", "assets", "source", "fallback"}
GAME_PHASES = {
    "SETUP",
    "READY",
    "Q_DISCUSS",
    "Q_ANSWER",
    "Q_WAIT",
    "MOLE",
    "REVIEW",
    "SCORES",
    "RECAP",
    "TOTALS",
}
EVENT_FIELDS = (
    "id",
    "name",
    "seed",
    "min_round_size",
    "access_mode",
    "host_login",
    "intake_open",
    "intake_deadline_ts",
    "is_mock",
    "questions_source",
)


class TransferError(ValueError):
    """Ошибка архива: текст показывается администратору."""


_UPLOAD_REL_RE = re.compile(
    r"^uploads/([a-z0-9][a-z0-9_-]{0,63})/([a-z0-9_.\-]{2,32})/"
    r"([a-f0-9]{32}\.(?:png|jpg|gif|webp))$"
)


def _check_upload_rel(rel, author: str, old_id: str, new_id: str) -> str:
    """Путь картинки в questions_db.json: strict формат и совпадение автора."""
    if not isinstance(rel, str):
        raise TransferError("questions_db.json: путь картинки должен быть строкой")
    match = _UPLOAD_REL_RE.match(rel)
    if not match:
        raise TransferError(f"questions_db.json: недопустимый путь картинки {rel!r}")
    event_part, author_part, name = match.groups()
    if author_part != author:
        raise TransferError("questions_db.json: автор картинки не совпадает с автором вопроса")
    if event_part not in (old_id, new_id):
        raise TransferError("questions_db.json: картинка принадлежит другому мероприятию")
    return name


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


def _row(row: dict, keys) -> dict:
    return {k: row[k] for k in keys if k in row}


def export_event(settings, db, event_id: str, include_optional: bool = False) -> bytes:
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
    answers = [
        {"question_id": qid, "team": team, "text": text or ""}
        for (qid, team), text in db.list_answers(event_id).items()
    ]
    marks = [
        {"question_id": qid, "team": team, "correct": int(bool(value))}
        for (qid, team), value in db.list_marks(event_id).items()
    ]
    accusations = [
        _row(a, ("round", "accuser", "question_id", "suspect"))
        for a in db.list_accusations(event_id)
    ]
    skips = [{"round": rnd, "player": login} for rnd, login in db.list_skips(event_id)]
    game = {
        "players": [
            _row(p, ("login", "team", "is_captain", "status")) for p in db.list_players(event_id)
        ],
        "teams": [{"idx": idx, "name": name} for idx, name in db.list_teams(event_id).items()],
        "game": _row(
            db.load_game(event_id) or {},
            (
                "phase",
                "round",
                "pos",
                "step",
                "deadline_ts",
                "paused_left",
                "auto_step_ts",
                "host_qr_visible",
                "version",
            ),
        ),
        "answers": answers,
        "marks": marks,
        "accusations": accusations,
        "skips": skips,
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
        questions_rows = (
            []
            if (ev.get("questions_source") or "form") == "file"
            else [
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
        )
        zf.writestr("questions_db.json", _json_bytes(questions_rows))
        zf.writestr("game.json", _json_bytes(game))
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
        if include_optional:
            for folder in ("source", "fallback"):
                base = root / folder
                if base.is_dir():
                    for path in sorted(base.rglob("*")):
                        if path.is_file():
                            zf.write(path, Path(folder) / path.relative_to(base))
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
        for field in ("question_image", "answer_image"):
            rel = row.get(field)
            if rel is not None and (
                not isinstance(rel, str)
                or not rel.startswith("uploads/")
                or rel.startswith("/")
                or ".." in Path(rel).parts
            ):
                raise TransferError(f"questions_db.json: недопустимый путь {field}")
        t = row.get("time_sec")
        if t is not None and (not isinstance(t, int) or not MIN_TIME <= t <= MAX_TIME):
            raise TransferError("questions_db.json: time_sec вне диапазона")
    return rows


def _validate_game(game: dict) -> None:
    """Структурная проверка game.json: игроки, команды, ответы, отметки, обвинения, skips, фаза."""
    for p in game["players"]:
        if not isinstance(p, dict):
            raise TransferError("game.json: игрок должен быть объектом")
        _check_login(p.get("login"))
        if p.get("team") not in (None, 1, 2):
            raise TransferError("game.json: team должен быть 1, 2 или null")
        if p.get("status", "active") not in ("active", "pending"):
            raise TransferError("game.json: status должен быть active или pending")
    for t in game["teams"]:
        if not isinstance(t, dict) or t.get("idx") not in (1, 2):
            raise TransferError("game.json: idx команды должен быть 1 или 2")
        if not isinstance(t.get("name", ""), str):
            raise TransferError("game.json: имя команды должно быть строкой")
    for a in game["answers"]:
        if not isinstance(a, dict) or not isinstance(a.get("question_id"), str):
            raise TransferError("game.json: answers должен содержать question_id")
        if a.get("team") not in (1, 2) or not isinstance(a.get("text", ""), str):
            raise TransferError("game.json: answers содержит неверные поля")
    for m in game["marks"]:
        if not isinstance(m, dict) or not isinstance(m.get("question_id"), str):
            raise TransferError("game.json: marks должен содержать question_id")
        if m.get("team") not in (1, 2) or not isinstance(m.get("correct"), int | bool):
            raise TransferError("game.json: marks содержит неверные поля")
    for a in game["accusations"]:
        if not isinstance(a, dict) or not isinstance(a.get("round"), int):
            raise TransferError("game.json: accusations должен содержать round")
        _check_login(a.get("accuser"))
        _check_login(a.get("suspect"))
        if not isinstance(a.get("question_id"), str):
            raise TransferError("game.json: accusations должен содержать question_id")
    for s in game["skips"]:
        if not isinstance(s, dict) or not isinstance(s.get("round"), int):
            raise TransferError("game.json: skips должен содержать round")
        _check_login(s.get("player"))
    g = game["game"]
    if g.get("phase", "SETUP") not in GAME_PHASES:
        raise TransferError("game.json: неизвестная фаза игры")
    for key in ("round", "pos"):
        if g.get(key) is not None and not isinstance(g[key], int):
            raise TransferError(f"game.json: {key} должен быть целым или null")
    if not isinstance(g.get("step", 0), int):
        raise TransferError("game.json: step должен быть целым")


def import_event(settings, db, data: bytes, event_id: str) -> dict:
    """Восстанавливает мероприятие из ZIP. Все проверки до записи; откат при любой ошибке."""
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
        if manifest.get("format") != FORMAT:
            raise TransferError("manifest.format должен быть 1")
        event = _load_json(zf, "event.json")
        if not isinstance(event, dict):
            raise TransferError("event.json должен быть объектом")
        for field in ("name", "seed", "min_round_size"):
            if field not in event:
                raise TransferError(f"event.json: нет поля {field}")
        access_mode = event.get("access_mode") or "open"
        if access_mode not in ("open", "accounts"):
            raise TransferError("event.json: неверный access_mode")
        questions_source = event.get("questions_source") or (
            "file" if access_mode == "open" else "form"
        )
        if questions_source not in ("form", "file"):
            raise TransferError("event.json: неверный questions_source")
        if not event_id:
            event_id = str(event.get("id") or "").strip().lower()
        if not service.EVENT_ID_RE.match(event_id):
            raise TransferError("недопустимый id мероприятия")
        if db.get_event(event_id) is not None:
            raise TransferError("id мероприятия уже занят")
        users = _load_json(zf, "users.json")
        memberships = _load_json(zf, "memberships.json")
        questions = _check_questions(_load_json(zf, "questions_db.json"))
        game = _load_json(zf, "game.json")
        if not isinstance(users, list) or not isinstance(memberships, list):
            raise TransferError("users.json и memberships.json должны быть списками")
        if not isinstance(game, dict):
            raise TransferError("game.json должен быть объектом")
        _validate_game(game)
        for key in ("players", "teams", "answers", "marks", "accusations", "skips"):
            if not isinstance(game.get(key), list):
                raise TransferError(f"game.json: поле {key} должно быть списком")
        if not isinstance(game.get("game"), dict):
            raise TransferError("game.json: поле game должно быть объектом")
        user_logins: set[str] = set()
        for user in users:
            if not isinstance(user, dict):
                raise TransferError("users.json: строка должна быть объектом")
            login = _check_login(user.get("login"))
            _check_hash(user.get("password_hash"))
            user_logins.add(login)
        member_logins: set[str] = set()
        for m in memberships:
            if not isinstance(m, dict):
                raise TransferError("memberships.json: строка должна быть объектом")
            login = _check_login(m.get("login"))
            if login not in user_logins:
                raise TransferError(f"участник {login} без записи в users.json")
            member_logins.add(login)
        archive_names = {info.filename for info in infos if not info.is_dir()}
        old_id = str(event["id"])
        for row in questions:
            if row["author"] not in member_logins:
                raise TransferError(f"автор {row['author']} не состоит в мероприятии")
            for field in ("question_image", "answer_image"):
                rel = row.get(field)
                if not rel:
                    continue
                name = _check_upload_rel(rel, row["author"], old_id, event_id)
                if f"uploads/{row['author']}/{name}" not in archive_names:
                    raise TransferError(
                        f"questions_db.json: файл картинки отсутствует в архиве ({rel})"
                    )
                row[field] = f"uploads/{event_id}/{row['author']}/{name}"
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
                for folder in ("assets", "source", "fallback"):
                    src = stage / folder
                    if src.is_dir():
                        shutil.copytree(src, event_dir / folder)
                src_uploads = stage / "uploads"
                if src_uploads.is_dir():
                    shutil.copytree(src_uploads, uploads_dir, dirs_exist_ok=True)
                existing_users: list[str] = []
                created_users = 0
                with db.conn:
                    db.conn.execute(
                        "INSERT INTO events(id,name,host_slug,seed,min_round_size,is_mock,managed,"
                        " access_mode,host_login,intake_open,intake_deadline_ts,questions_source)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            event_id,
                            str(event["name"]),
                            secrets.token_urlsafe(24),
                            int(event["seed"]),
                            int(event["min_round_size"]),
                            int(bool(event.get("is_mock"))),
                            1,
                            access_mode,
                            event.get("host_login") or None,
                            int(bool(event.get("intake_open"))),
                            event.get("intake_deadline_ts"),
                            questions_source,
                        ),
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
                    for p in game["players"]:
                        db.conn.execute(
                            "INSERT INTO players(event_id,login,team,is_captain,status)"
                            " VALUES(?,?,?,?,?)",
                            (
                                event_id,
                                p["login"],
                                p.get("team"),
                                int(bool(p.get("is_captain"))),
                                p.get("status", "active"),
                            ),
                        )
                    for t in game["teams"]:
                        db.conn.execute(
                            "INSERT INTO teams(event_id,idx,name) VALUES(?,?,?)",
                            (event_id, int(t["idx"]), t.get("name", "")),
                        )
                    g = game["game"]
                    db.conn.execute(
                        "INSERT INTO game(event_id,phase,round,pos,step,deadline_ts,paused_left,"
                        "auto_step_ts,host_qr_visible,version) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            event_id,
                            g.get("phase", "SETUP"),
                            g.get("round"),
                            g.get("pos"),
                            g.get("step", 0),
                            g.get("deadline_ts"),
                            g.get("paused_left"),
                            g.get("auto_step_ts"),
                            int(bool(g.get("host_qr_visible", 1))),
                            int(g.get("version", 0)),
                        ),
                    )
                    for a in game["answers"]:
                        db.conn.execute(
                            "INSERT INTO answers(event_id,question_id,team,text) VALUES(?,?,?,?)",
                            (event_id, a["question_id"], int(a["team"]), a.get("text", "")),
                        )
                    for m in game["marks"]:
                        db.conn.execute(
                            "INSERT INTO marks(event_id,question_id,team,correct) VALUES(?,?,?,?)",
                            (event_id, m["question_id"], int(m["team"]), int(m["correct"])),
                        )
                    for a in game["accusations"]:
                        db.conn.execute(
                            "INSERT INTO accusations(event_id,round,accuser,question_id,suspect)"
                            " VALUES(?,?,?,?,?)",
                            (
                                event_id,
                                int(a["round"]),
                                a["accuser"],
                                a["question_id"],
                                a["suspect"],
                            ),
                        )
                    for s in game["skips"]:
                        db.conn.execute(
                            "INSERT INTO skips(event_id,round,player) VALUES(?,?,?)",
                            (event_id, int(s["round"]), s["player"]),
                        )
                    migrated_accounts = False
                    migrated_users = 0
                    if access_mode == "open":
                        probe = service.loader.load_event(stage)
                        if not probe.ok:
                            raise TransferError(
                                "questions.json: "
                                + "; ".join(
                                    f"{e['id'] or '-'}: {e['problem']}" for e in probe.errors
                                )
                            )
                        logins = set(probe.authors)
                        logins.update(p["login"] for p in game["players"])
                        for login in logins:
                            if db.get_user(login) is None:
                                password = service.A.generate_password()
                                db.conn.execute(
                                    "INSERT INTO users(login,password_hash,created_at)"
                                    " VALUES(?,?,?)",
                                    (login, service.A.hash_password(password), time.time()),
                                )
                                migrated_users += 1
                            if db.get_membership(event_id, login) is None:
                                count = sum(1 for q in probe.questions if q.author == login)
                                db.conn.execute(
                                    "INSERT INTO memberships("
                                    "event_id,login,min_questions,max_questions)"
                                    " VALUES(?,?,?,?)",
                                    (event_id, login, 0, max(10, count)),
                                )
                        for player in game["players"]:
                            if player.get("status") == "pending":
                                db.conn.execute(
                                    "DELETE FROM players WHERE event_id=? AND login=?",
                                    (event_id, player["login"]),
                                )
                        db.conn.execute(
                            "UPDATE events SET access_mode='accounts', questions_source='file',"
                            " intake_open=0 WHERE id=?",
                            (event_id,),
                        )
                        migrated_accounts = True
                    ev = db.get_event(event_id)
                    assert ev is not None
                    if (event_dir / "questions.json").is_file():
                        service._CACHE.clear()
                        from .fallback import ensure_fallback

                        ensure_fallback(settings, ev, db)
            except Exception:
                shutil.rmtree(event_dir, ignore_errors=True)
                shutil.rmtree(uploads_dir, ignore_errors=True)
                shutil.rmtree(Path(settings.data_dir) / "public" / event_id, ignore_errors=True)
                raise
            service._CACHE.clear()
            return {
                "ok": True,
                "event_id": event_id,
                "created_users": created_users,
                "existing_users": existing_users,
                "questions": len(questions),
                "phase": game["game"].get("phase", "SETUP"),
                "migrated_accounts": migrated_accounts,
                "migrated_users": migrated_users,
            }
