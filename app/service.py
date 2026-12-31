"""Мероприятия: создание, чтение questions.json с раундами по seed, демо и удаление."""

import base64
import io
import json
import logging
import os
import random
import re
import secrets
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import accounts as A
from . import loader
from .db import Database
from .loader import Question
from .sanitize import sanitize_html, text_of
from .textutil import lines_to_list_html, md_to_html

log = logging.getLogger("spy_quiz")

EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULT_RULES = (Path(__file__).with_name("default_rules.md")).read_text(encoding="utf-8")


DEFAULT_TEAM_NAMES = ("Команда 1", "Команда 2")
QUESTION_MD_LIMITS = {
    "question_md": 4000,
    "answer_md": 1000,
    "accepted_md": 1000,
    "comment_md": 4000,
}


class RuleError(Exception):
    """Нарушение правил: текст показывается ведущему или игроку."""


def effective_host(ev: dict, admin_login: str | None) -> str | None:
    """Эффективный ведущий: host_login мероприятия, а если он пуст — логин админа."""
    host = (ev.get("host_login") or "").strip().lower()
    if host:
        return host
    admin = (admin_login or "").strip().lower()
    return admin or None


@dataclass
class EventData:
    """Вопросы мероприятия (из questions.json) и раунды, собранные по seed."""

    authors: list[str]
    questions: list[Question]  # в порядке показа; у каждого round, pos, num
    rounds: list[list[Question]]
    warnings: list[dict] = field(default_factory=list)

    def author_of(self, question_id: str) -> str | None:
        return next((q.author for q in self.questions if q.id == question_id), None)

    def by_num(self, num: int) -> Question | None:
        return self.questions[num - 1] if 1 <= num <= len(self.questions) else None


def event_dir(events_dir: Path, event_id: str) -> Path:
    if not EVENT_ID_RE.match(event_id or ""):
        raise RuleError("недопустимый id мероприятия")
    root = Path(events_dir).resolve()
    path = (root / event_id).resolve()
    if path.parent != root:
        raise RuleError("недопустимый id мероприятия")
    return path


class PublishError(Exception):
    """Картинку нельзя показать публично без метаданных автора."""


_RASTER = {
    "JPEG": (".jpg", {"quality": 92, "optimize": True}),
    "PNG": (".png", {}),
    "GIF": (".gif", {}),
    "WEBP": (".webp", {"quality": 90}),
}


IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def image_bytes_data_uri(data: bytes, ext: str) -> str:
    mime = IMAGE_MIME.get(str(ext).lower())
    if not mime:
        raise PublishError("неподдерживаемый формат картинки")
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def image_data_uri(path: Path) -> str:
    data, ext = clean_image_bytes(Path(path))
    return image_bytes_data_uri(data, ext)


def html_with_images(html: str, urls: dict[str, str]) -> str:
    """Заменяет src="assets/..." на публичные адреса; отклонённая картинка не показывается."""
    return re.sub(
        r'src="(assets/[^"]+)"',
        lambda m: f'src="{urls.get(m.group(1))}"' if urls.get(m.group(1)) else "",
        sanitize_html(html),
    )


def clean_image_bytes(src: Path) -> tuple[bytes, str]:
    """Файл картинки без метаданных автора и её расширение (см. clean_image_data)."""
    return clean_image_data(src.read_bytes(), src.suffix.lower())


def clean_image_data(data: bytes, suffix: str) -> tuple[bytes, str]:
    """Байты картинки без метаданных автора и её расширение.

    Всегда перекодируется Pillow в тот же формат, первый кадр: анимация не поддерживается.
    """
    from PIL import Image

    suffix = suffix.lower()
    if suffix == ".svg":
        raise PublishError("SVG не поддерживается")
    with Image.open(io.BytesIO(data)) as im:
        fmt = (im.format or "").upper()
        if fmt not in _RASTER:
            raise PublishError(f"формат {fmt or suffix} не поддерживается")
        im.seek(0)
        im.load()
        transparency = im.info.get("transparency")
        im.info.clear()
        if transparency is not None:
            im.info["transparency"] = transparency
        ext, options = _RASTER[fmt]
        save_options = dict(options)
        if transparency is not None and fmt in ("PNG", "GIF"):
            save_options["transparency"] = transparency
        if fmt == "JPEG" and im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, fmt, **save_options)
        return buf.getvalue(), ext


def _publish_copy(src: Path, public_dir: Path, token: str) -> str:
    """Копирует картинку в public_dir/<token>.<ext> без метаданных; возвращает имя файла."""
    public_dir.mkdir(parents=True, exist_ok=True)
    data, ext = clean_image_bytes(src)
    name = f"{token}{ext}"
    (public_dir / name).write_bytes(data)
    return name


def publish_images(
    events_dir: Path, data_dir: Path, event_id: str, data: EventData
) -> tuple[dict[str, str], list[dict]]:
    """Публичные копии картинок: data/public/<event>/<token>.<ext> и map.json адресов.

    Исходные имена содержат логин автора, поэтому наружу отдаётся только адрес с случайным токеном.
    Токены стабильны: уже опубликованные файлы не пересоздаются. Возвращает предупреждения импорта.
    """
    public_dir = Path(data_dir) / "public" / event_id
    map_path = public_dir / "map.json"
    questions_path = Path(events_dir) / event_id / "questions.json"
    mtime = questions_path.stat().st_mtime_ns if questions_path.is_file() else 0
    cache_key = (
        event_id,
        mtime,
        tuple(sorted((q.id, q.question_image or "", q.answer_image or "") for q in data.questions)),
    )
    cached = _IMAGES_CACHE.get(event_id)
    if cached is not None and cached[0] == cache_key:
        return dict(cached[1][0]), [dict(w) for w in cached[1][1]]
    mapping: dict[str, str] = {}
    if map_path.is_file():
        try:
            mapping = json.loads(map_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mapping = {}
    root = Path(events_dir) / event_id
    warnings: list[dict] = []
    changed = False
    for q in data.questions:
        for rel in (q.question_image, q.answer_image):
            if not rel:
                continue
            current = mapping.get(rel)
            if current and (public_dir / current.rsplit("/", 1)[-1]).is_file():
                continue
            src = root / rel
            try:
                if not src.is_file():
                    raise PublishError("файл не найден")
                public_dir.mkdir(parents=True, exist_ok=True)
                name = _publish_copy(src, public_dir, secrets.token_hex(8))
            except PublishError as e:
                if current:
                    mapping.pop(rel, None)
                    changed = True
                warnings.append({"id": q.id, "problem": f"картинка {rel}: {e}"})
                continue
            except Exception as e:  # noqa: BLE001 — битый файл не должен ломать загрузку мероприятия
                warnings.append(
                    {"id": q.id, "problem": f"картинка {rel}: не обработана ({type(e).__name__})"}
                )
                continue
            mapping[rel] = f"/public/{event_id}/{name}"
            changed = True
    if changed:
        public_dir.mkdir(parents=True, exist_ok=True)
        map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    _IMAGES_CACHE[event_id] = (cache_key, (dict(mapping), [dict(w) for w in warnings]))
    return mapping, warnings


ROUND_MODES = ("by_order", "shuffle")


def build_rounds(
    questions: list[Question],
    seed: int,
    min_round_size: int = 4,
    round_mode: str = "by_order",
) -> list[list[Question]]:
    """Раунды по естественным группам: k-й вопрос каждого автора, кто его написал.

    Естественные раунды идут по порядку; группа закрывается, когда в ней не меньше
    эффективного минимума (min(min_round_size, число авторов)). Остаток присоединяется
    к последней группе. Внутри группы порядок детерминированно перемешивается по seed.

    round_mode: 'by_order' — вопросы автора идут по index (порядок, заданный автором);
    'shuffle' — вопросы каждого автора перемешиваются своим генератором
    random.Random(f"{seed}:{author}") (стабельно для seed, меняется «Перемешать раунды»).
    Размеры раундов в обоих режимах одинаковы, различается только состав.
    """
    by_author: dict[str, list[Question]] = {}
    for q in questions:
        by_author.setdefault(q.author, []).append(q)
    for author, lst in by_author.items():
        lst.sort(key=lambda q: q.index)
        if round_mode == "shuffle":
            random.Random(f"{seed}:{author}").shuffle(lst)
    if not by_author:
        return []
    max_len = max(len(lst) for lst in by_author.values())
    natural = [
        [lst[k - 1] for lst in by_author.values() if len(lst) >= k] for k in range(1, max_len + 1)
    ]
    effective_min = max(1, min(int(min_round_size), len(by_author)))
    groups: list[list[Question]] = []
    current: list[Question] = []
    for rnd in natural:
        current.extend(rnd)
        if len(current) >= effective_min:
            groups.append(current)
            current = []
    if current:
        if groups:
            groups[-1].extend(current)
        else:
            groups.append(current)
    rng = random.Random(seed)
    rounds: list[list[Question]] = []
    num = 0
    for round_no, group in enumerate(groups, start=1):
        rng.shuffle(group)
        for pos, q in enumerate(group, start=1):
            num += 1
            q.round, q.pos, q.num = round_no, pos, num
        rounds.append(group)
    return rounds


_CACHE: dict[tuple[str, int], tuple[list[str], list[Question], list[dict]] | str] = {}
_ROUNDS_CACHE: dict[str, tuple[tuple, list[list[Question]]]] = {}
_IMAGES_CACHE: dict[str, tuple[tuple, tuple[dict[str, str], list[dict]]]] = {}


def _clear_caches() -> None:
    _CACHE.clear()
    _ROUNDS_CACHE.clear()
    _IMAGES_CACHE.clear()


def read_questions(events_dir: Path, event_id: str) -> tuple[list[str], list[Question], list[dict]]:
    """Читает и проверяет questions.json (кэш по mtime).

    Ошибки импорта содержат только id и тип проблемы, без текста вопросов.
    """
    path = event_dir(events_dir, event_id) / "questions.json"
    mtime = path.stat().st_mtime_ns if path.is_file() else 0
    key = (str(path), mtime)
    cached = _CACHE.get(key)
    if cached is not None:
        if isinstance(cached, str):
            raise RuleError(cached)
        return cached
    res = loader.load_event(path.parent)
    if not res.ok:
        message = "questions.json: " + "; ".join(
            f"{e['id'] or '-'}: {e['problem']}" for e in res.errors
        )
        _CACHE[key] = message
        raise RuleError(message)
    data = (list(res.authors), list(res.questions), [dict(w) for w in res.warnings])
    _CACHE[key] = data
    return data


def event_data(events_dir: Path, event: dict) -> EventData:
    """Авторы, вопросы и раунды; раунды кэшируются по mtime questions.json и настройкам."""
    authors, questions, warnings = read_questions(events_dir, event["id"])
    path = event_dir(events_dir, event["id"]) / "questions.json"
    mtime = path.stat().st_mtime_ns if path.is_file() else 0
    round_mode = event.get("round_mode") or "by_order"
    key = (event["id"], mtime, int(event["seed"]), int(event["min_round_size"]), round_mode)
    cached = _ROUNDS_CACHE.get(event["id"])
    if cached is not None and cached[0] == key:
        rounds = [[replace(q) for q in rnd] for rnd in cached[1]]
    else:
        built = build_rounds(
            [replace(q) for q in questions],
            int(event["seed"]),
            int(event["min_round_size"]),
            round_mode,
        )
        _ROUNDS_CACHE[event["id"]] = (key, built)
        rounds = [[replace(q) for q in rnd] for rnd in built]
    return EventData(list(authors), [q for rnd in rounds for q in rnd], rounds, list(warnings))


def create_accounts_event(
    db: Database,
    events_dir: Path,
    event_id: str,
    name: str | None = None,
    min_round_size: int = 4,
    seed: int | None = None,
) -> dict:
    """Мероприятие accounts: папка, правила и запись БД; questions.json появится при закрытии."""
    if db.get_event(event_id):
        raise RuleError("мероприятие уже существует")
    folder = event_dir(events_dir, event_id)
    if folder.exists():
        raise RuleError("папка мероприятия уже существует")
    folder.mkdir(parents=True)
    (folder / "rules.md").write_text(DEFAULT_RULES, encoding="utf-8")
    ev = db.create_event(
        event_id,
        name or event_id,
        seed=int(seed if seed is not None else secrets.randbits(31)),
        min_round_size=int(min_round_size),
        managed=True,
        intake_open=True,
    )
    for idx, name_ in enumerate(DEFAULT_TEAM_NAMES, start=1):
        db.set_team(event_id, idx, name_)
    return ev


def create_mock_event(
    settings,
    db: Database,
    event_id: str = "mock",
    players: int = 4,
    authors: int = 4,
    per_author: int = 2,
    name: str = "Моковое мероприятие",
) -> dict:
    """Демо-мероприятие: вопросы в БД, сборка questions.json, игроки и команды."""
    from . import mock

    events_dir = Path(settings.events_dir)
    if players < authors:
        raise RuleError("авторов не может быть больше, чем игроков")
    folder = event_dir(events_dir, event_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rules.md").write_text(DEFAULT_RULES, encoding="utf-8")
    if db.get_event(event_id) is None:
        db.create_event(
            event_id,
            name,
            seed=mock.MOCK_SEED,
            min_round_size=mock.MOCK_MIN_ROUND_SIZE,
            is_mock=True,
            managed=True,
            intake_open=False,
            round_mode="by_order",
        )
    else:
        db.clear_game(event_id)
        db.delete_questions(event_id)
        db.update_event(
            event_id,
            name=name,
            seed=mock.MOCK_SEED,
            is_mock=True,
            min_round_size=mock.MOCK_MIN_ROUND_SIZE,
            managed=True,
            intake_open=False,
        )
        db.conn.execute("DELETE FROM teams WHERE event_id=?", (event_id,))
        db.conn.commit()
    for row in mock.question_rows(settings, event_id, players, authors, per_author):
        db.upsert_question(
            event_id,
            row["author"],
            row["idx"],
            question_md=row["question_md"],
            answer_md=row["answer_md"],
            accepted_md=row["accepted_md"],
            comment_md=row["comment_md"],
            question_image=row.get("question_image"),
            answer_image=row.get("answer_image"),
            time_sec=row["time_sec"],
        )
    ev = db.get_event(event_id)
    assert ev is not None
    host = effective_host(ev, getattr(settings, "admin_username", None))
    for i in range(1, players + 1):
        login = f"u{i}"
        if db.get_user(login) is None:
            db.create_user(login, A.hash_password("1234"))
        if db.get_membership(event_id, login) is None:
            db.add_membership(event_id, login, 0, 10)
        captain = i in (1, 2) and login != host  # ведущий не бывает капитаном
        db.upsert_player(event_id, login, team=1 if i % 2 else 2, is_captain=captain)
    for idx, team_name in enumerate(mock.MOCK_TEAM_NAMES, start=1):
        db.set_team(event_id, idx, team_name)
    _clear_caches()
    report = build_questions_from_db(settings, db, event_id)
    if not report["ok"]:
        raise RuleError("; ".join(f"{e['id']}: {e['problem']}" for e in report["errors"]))
    ev = db.get_event(event_id)
    assert ev is not None
    return ev


def setup_demo_event(
    settings, db: Database, event_id: str, players: int, authors: int, per_author: int
) -> dict:
    """Демо-мероприятие с managed-меткой и резервным комплектом."""
    ev = create_mock_event(settings, db, event_id, players, authors, per_author)
    db.update_event(event_id, managed=1)
    from .fallback import ensure_fallback

    ensure_fallback(settings, ev, db)
    return ev


def delete_event(
    db: Database, events_dir: Path, event_id: str, data_dir: Path | None = None
) -> None:
    root = event_dir(events_dir, event_id)  # проверяет id и не даёт выйти за пределы каталога
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    mock_logins = [m["login"] for m in db.list_memberships(event_id)] if ev.get("is_mock") else []
    db.delete_event(event_id)
    for login in mock_logins:
        if re.fullmatch(r"u\d+", login) and not db.list_user_memberships(login):
            db.delete_user(login)
    _clear_caches()
    if data_dir is not None:
        shutil.rmtree(Path(data_dir) / "public" / event_id, ignore_errors=True)
        shutil.rmtree(Path(data_dir) / "uploads" / event_id, ignore_errors=True)
    shutil.rmtree(root, ignore_errors=True)


def _question_from_row(row: dict) -> dict:
    return {
        "id": f"{row['author']}-{int(row['idx'])}",
        "author": row["author"],
        "index": int(row["idx"]),
        "question_html": sanitize_html(md_to_html(row["question_md"] or "")),
        "answer_html": sanitize_html(md_to_html(row["answer_md"] or "")),
        "accepted_html": sanitize_html(lines_to_list_html(row["accepted_md"] or "")),
        "comment_html": sanitize_html(md_to_html(row["comment_md"] or "")),
        "question_image": None,
        "answer_image": None,
        "time_sec": int(row["time_sec"] or 60),
    }


@dataclass
class CompiledQuestions:
    """Результат компиляции вопросов из БД — без записи в events/<id>/."""

    ok: bool
    payload: dict | None  # содержимое questions.json
    assets: dict[str, bytes]  # assets/<author>-<idx>-<kind>.<ext> -> байты
    errors: list[dict]
    warnings: list[dict]
    skipped: list[dict]  # пропущенные невалидные вопросы (только в режиме skip_invalid)
    questions: int = 0
    authors: int = 0
    image_sizes: dict = field(default_factory=dict)  # uploads/… -> (w, h) — для превью

    def report(self) -> dict:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "questions": self.questions,
            "authors": self.authors,
        }


def image_size(path: Path) -> tuple[int, int]:
    """Размеры картинки из заголовка файла (Pillow без загрузки пикселей)."""
    from PIL import Image

    with Image.open(path) as im:
        return im.size


def compile_questions(
    settings,
    db: Database,
    event_id: str,
    skip_invalid: bool = False,
    load_assets: bool = True,
) -> CompiledQuestions:
    """Собирает содержимое questions.json и assets/ из таблицы questions — чистая функция.

    Строгий режим (skip_invalid=False) — для закрытия приёма: любая ошибка вопроса даёт ok=False.
    Режим skip_invalid=True — для черновика комплекта и безопасного превью: невалидные
    вопросы пропускаются и перечисляются в skipped (id и причина, без текстов).
    load_assets=False — картинки не читаются (только размеры из заголовка → image_sizes),
    в payload остаются пути uploads/…: для превью, которое не показывает файлы.
    """
    ev = db.get_event(event_id)
    if ev is None:
        return CompiledQuestions(
            False, None, {}, [{"id": event_id, "problem": "мероприятие не найдено"}], [], []
        )
    rows = db.list_questions(event_id)
    if not rows:
        return CompiledQuestions(
            False,
            None,
            {},
            [{"id": event_id, "problem": "нечего собирать: нет ни одного вопроса"}],
            [],
            [],
        )
    questions: list[dict] = []
    authors: list[str] = []
    assets: dict[str, bytes] = {}
    errors: list[dict] = []
    warnings: list[dict] = []
    skipped: list[dict] = []
    image_sizes: dict[str, tuple[int, int]] = {}
    for row in rows:
        qid = f"{row['author']}-{int(row['idx'])}"
        q = _question_from_row(row)
        problems: list[str] = []
        if not text_of(q["question_html"]) and not row.get("question_image"):
            problems.append("пустой вопрос")
        if not text_of(q["answer_html"]):
            problems.append("пустой ответ")
        for field_name, kind in (("question_image", "q"), ("answer_image", "a")):
            rel = row.get(field_name)
            if not rel:
                continue
            src = (Path(settings.data_dir) / rel).resolve()
            uploads_root = (Path(settings.data_dir) / "uploads").resolve()
            try:
                src.relative_to(uploads_root)
            except ValueError:
                problems.append(f"картинка {field_name} вне каталога загрузок")
                continue
            if not src.is_file():
                problems.append(f"картинка {field_name} не найдена")
                continue
            try:
                image_sizes[rel] = image_size(src)
            except Exception:  # noqa: BLE001 — битый файл невалиден
                problems.append(f"картинка {field_name} не открывается")
                continue
            if not load_assets:
                q[field_name] = rel  # превью: путь и размеры, без байтов
                continue
            target = f"assets/{row['author']}-{int(row['idx'])}-{kind}{src.suffix.lower()}"
            assets[target] = src.read_bytes()
            q[field_name] = target
        if problems:
            entry = {"id": qid, "problem": "; ".join(problems)}
            (skipped if skip_invalid else errors).append(entry)
            continue
        questions.append(q)
        if row["author"] not in authors:
            authors.append(row["author"])
    if errors or not questions:
        if skip_invalid and not questions:
            errors = [{"id": event_id, "problem": "нет ни одного готового вопроса"}]
        return CompiledQuestions(False, None, {}, errors, warnings, skipped)
    for m in db.list_memberships(event_id):
        count = db.count_questions(event_id, m["login"])
        if count < int(m["min_questions"]):
            warnings.append(
                {
                    "id": m["login"],
                    "problem": f"вопросов {count} меньше минимума {m['min_questions']}",
                }
            )
    payload = {
        "event": ev["name"],
        "authors": authors,
        "questions": questions,
        "warnings": [{"source": "intake", **w} for w in warnings],
    }
    return CompiledQuestions(
        True,
        payload,
        assets,
        [],
        warnings,
        skipped,
        len(questions),
        len(authors),
        image_sizes,
    )


def write_compiled(root: Path, compiled: CompiledQuestions) -> None:
    """Кладёт questions.json и assets/ в каталог root (без валидации)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "assets").mkdir(exist_ok=True)
    for rel, data in compiled.assets.items():
        (root / rel).write_bytes(data)
    (root / "questions.json").write_text(
        json.dumps(compiled.payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def validate_compiled(compiled: CompiledQuestions) -> list[dict]:
    """Валидирует скомпилированный набор через loader во временной папке; ошибки — списком."""
    if not compiled.ok:
        return list(compiled.errors)
    import tempfile

    with tempfile.TemporaryDirectory(prefix="spyquiz-validate-") as tmp:
        root = Path(tmp) / "event"
        write_compiled(root, compiled)
        loaded = loader.load_event(root)
        if not loaded.ok:
            return [dict(e) for e in loaded.errors]
    return []


def build_questions_from_db(settings, db: Database, event_id: str) -> dict:
    """Собирает questions.json и assets/ из таблицы вопросов (ТЗ 9), строгий режим.

    Валидирует результат через loader.load_event во временной папке; при ошибке текущие
    файлы не меняются. При успехе атомарно подменяет questions.json и assets/, очищает
    data/public/<id>, сбрасывает кэш и пересоздаёт резервный HTML (чистовой режим).
    """
    compiled = compile_questions(settings, db, event_id, skip_invalid=False)
    errors = validate_compiled(compiled)
    if errors or not compiled.ok:
        return {
            "ok": False,
            "errors": errors or compiled.errors,
            "warnings": compiled.warnings,
        }
    assert compiled.payload is not None
    warnings = compiled.warnings
    root = event_dir(Path(settings.events_dir), event_id)
    root.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    build_dir = root / f".build-{token}"
    try:
        write_compiled(build_dir, compiled)
        assets_dir = root / "assets"
        backup_assets = root / f".assets-bak-{token}"
        backup_questions = root / f".questions-bak-{token}"
        questions_path = root / "questions.json"
        swapped = False
        try:
            if assets_dir.exists():
                os.replace(assets_dir, backup_assets)
                swapped = True
            os.replace(build_dir / "assets", assets_dir)
            if questions_path.exists():
                shutil.copy2(questions_path, backup_questions)
            os.replace(build_dir / "questions.json", questions_path)
        except Exception:
            shutil.rmtree(assets_dir, ignore_errors=True)
            if swapped and backup_assets.exists():
                os.replace(backup_assets, assets_dir)
            if backup_questions.exists():
                os.replace(backup_questions, questions_path)
            raise
        finally:
            shutil.rmtree(backup_assets, ignore_errors=True)
            backup_questions.unlink(missing_ok=True)
            shutil.rmtree(build_dir, ignore_errors=True)
    except Exception as e:  # noqa: BLE001 — любая ошибка сборки не должна ломать мероприятие
        shutil.rmtree(build_dir, ignore_errors=True)
        return {
            "ok": False,
            "errors": [{"id": event_id, "problem": f"ошибка сборки: {type(e).__name__}"}],
            "warnings": warnings,
        }
    shutil.rmtree(Path(settings.data_dir) / "public" / event_id, ignore_errors=True)
    _clear_caches()
    from .fallback import ensure_fallback

    ev = db.get_event(event_id)
    assert ev is not None  # мероприятие существовало при компиляции
    try:
        ensure_fallback(settings, ev, db, draft=False)  # questions.json только что собран
    except Exception as e:  # noqa: BLE001 — файлы собраны, комплект можно пересоздать вручную
        log.warning("fallback не пересоздан для %s: %s", event_id, e)
        warnings.append(
            {"id": event_id, "problem": f"резервный комплект не пересоздан: {type(e).__name__}"}
        )
    return {
        "ok": True,
        "errors": [],
        "warnings": warnings,
        "questions": compiled.questions,
        "authors": compiled.authors,
    }


def rules_text(events_dir: Path, event_id: str) -> str:
    path = event_dir(events_dir, event_id) / "rules.md"
    return path.read_text(encoding="utf-8") if path.is_file() else DEFAULT_RULES
