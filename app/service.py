"""Мероприятия: создание, чтение questions.json с раундами по seed, сброс, мок, ссылки."""

import io
import json
import logging
import os
import random
import re
import secrets
import shutil
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import accounts as A
from . import loader
from .db import Database
from .loader import Question
from .sanitize import sanitize_html, text_of
from .textutil import md_to_html

log = logging.getLogger("spy_quiz")

EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULT_RULES = (Path(__file__).with_name("default_rules.md")).read_text(encoding="utf-8")


class RuleError(Exception):
    """Нарушение правил: текст показывается ведущему или игроку."""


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


_SVG_AUTHOR_HINTS = re.compile(r"<metadata|<title|<desc|<!--|inkscape|sodipodi|adobe|creator", re.I)
_KEEP_INFO = (
    "transparency",
)  # остальное (exif, icc_profile, comment, xmp) в публичную копию не попадает


_RASTER = {
    "JPEG": (".jpg", {"quality": 92, "optimize": True}),
    "PNG": (".png", {}),
    "GIF": (".gif", {}),
    "WEBP": (".webp", {"quality": 90}),
}


def clean_image_bytes(src: Path) -> tuple[bytes, str]:
    """Файл картинки без метаданных автора и её расширение (см. clean_image_data)."""
    return clean_image_data(src.read_bytes(), src.suffix.lower())


def clean_image_data(data: bytes, suffix: str) -> tuple[bytes, str]:
    """Байты картинки без метаданных автора и её расширение.

    Растровые файлы перекодируются Pillow (EXIF, ICC, комментарии не переносятся).
    Анимированный GIF и SVG копируются как есть, только если в них нет метаданных автора.
    """
    from PIL import Image

    suffix = suffix.lower()
    if suffix == ".svg":
        text = data.decode("utf-8", errors="replace")
        if _SVG_AUTHOR_HINTS.search(text):
            raise PublishError("SVG содержит metadata/title/desc — уберите метаданные автора")
        return data, ".svg"
    with Image.open(io.BytesIO(data)) as im:
        if getattr(im, "n_frames", 1) > 1:
            boring = {
                "duration",
                "loop",
                "transparency",
                "background",
                "disposal",
                "disposal_method",
                "version",
                "palette",
            }
            suspicious = {k: v for k, v in im.info.items() if k not in boring}
            if suspicious:
                raise PublishError(
                    "анимированный GIF с метаданными — пересохраните без комментариев/EXIF"
                )
            return data, ".gif"
        fmt = (im.format or "").upper()
        if fmt not in _RASTER:
            raise PublishError(f"формат {fmt or suffix} не поддерживается")
        im.load()
        keep = {k: im.info[k] for k in _KEEP_INFO if k in im.info}
        im.info.clear()
        im.info.update(keep)
        ext, options = _RASTER[fmt]
        if fmt == "JPEG" and im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, fmt, **options)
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
    return mapping, warnings


def build_rounds(
    questions: list[Question], seed: int, min_round_size: int = 4
) -> list[list[Question]]:
    """Раунды по естественным группам: k-й вопрос каждого автора, кто его написал.

    Естественные раунды идут по порядку; группа закрывается, когда в ней не меньше
    эффективного минимума (min(min_round_size, число авторов)). Остаток присоединяется
    к последней группе. Внутри группы порядок детерминированно перемешивается по seed.
    """
    by_author: dict[str, list[Question]] = {}
    for q in questions:
        by_author.setdefault(q.author, []).append(q)
    for lst in by_author.values():
        lst.sort(key=lambda q: q.index)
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
    """Авторы, вопросы в порядке показа и раунды, собранные по seed мероприятия."""
    authors, questions, warnings = read_questions(events_dir, event["id"])
    rounds = build_rounds(
        [replace(q) for q in questions], int(event["seed"]), int(event["min_round_size"])
    )
    return EventData(authors, [q for rnd in rounds for q in rnd], rounds, warnings)


def create_event(
    db: Database,
    events_dir: Path,
    event_id: str,
    name: str | None = None,
    is_mock: bool = False,
    min_round_size: int = 4,
    seed: int | None = None,
) -> dict:
    if db.get_event(event_id):
        raise RuleError("мероприятие уже существует")
    folder = event_dir(events_dir, event_id)
    if not folder.is_dir():
        raise RuleError("папка мероприятия не найдена")
    probe = loader.load_event(folder)
    if not probe.ok:
        raise RuleError(
            "questions.json: "
            + "; ".join(f"{e['id'] or '-'}: {e['problem']}" for e in probe.errors)
        )
    return db.create_event(
        event_id,
        name or event_id,
        host_slug=secrets.token_urlsafe(24),
        seed=int(seed if seed is not None else secrets.randbits(31)),
        min_round_size=int(min_round_size),
        is_mock=is_mock,
    )


def migrate_open_events(settings, db: Database) -> int:
    """Переводит старые open-мероприятия в accounts с источником файла (Д2).

    Для авторов questions.json и игроков создаются users со случайным паролем (хранится только
    хэш) и memberships. pending-игроки удаляются. Идемпотентно.
    """
    converted = 0
    for ev in db.list_events():
        if ev.get("access_mode") != "open":
            continue
        try:
            data = event_data(settings.events_dir, ev)
        except RuleError as e:
            log.warning("open-мероприятие %s не переведено: %s", ev["id"], e)
            continue
        logins = set(data.authors)
        logins.update(p["login"] for p in db.list_players(ev["id"]))
        for login in logins:
            if db.get_user(login) is None:
                db.create_user(login, A.hash_password(A.generate_password()))
            if db.get_membership(ev["id"], login) is None:
                count = sum(1 for q in data.questions if q.author == login)
                db.add_membership(ev["id"], login, 0, max(10, count))
        for player in db.list_players(ev["id"]):
            if player["status"] == "pending":
                db.delete_player(ev["id"], player["login"])
        db.update_event(
            ev["id"],
            access_mode="accounts",
            questions_source="file",
            intake_open=0,
        )
        converted += 1
    if converted:
        log.info("переведено мероприятий: %d", converted)
    return converted


def create_event_from_questions_json(
    db: Database,
    events_dir: Path,
    event_id: str,
    name: str | None = None,
    min_round_size: int = 4,
) -> tuple[dict, list[tuple[str, str | None]]]:
    """Мероприятие accounts из готовой папки questions.json.

    Возвращает (event, [(login, пароль)]): пароль None, если логин уже существовал.
    """
    if db.get_event(event_id):
        raise RuleError("мероприятие уже существует")
    folder = event_dir(events_dir, event_id)
    probe = loader.load_event(folder)
    if not probe.ok:
        raise RuleError(
            "questions.json: "
            + "; ".join(f"{e['id'] or '-'}: {e['problem']}" for e in probe.errors)
        )
    created: list[tuple[str, str | None]] = []
    for author in probe.authors:
        password = None
        if db.get_user(author) is None:
            password = A.generate_password()
            db.create_user(author, A.hash_password(password))
        count = sum(1 for q in probe.questions if q.author == author)
        db.add_membership(event_id, author, 0, max(10, count))
        created.append((author, password))
    ev = db.create_event(
        event_id,
        name or event_id,
        host_slug=secrets.token_urlsafe(24),
        seed=secrets.randbits(31),
        min_round_size=int(min_round_size),
        managed=True,
        access_mode="accounts",
        intake_open=False,
        questions_source="file",
    )
    _CACHE.clear()
    return ev, created


def create_accounts_event(
    db: Database,
    events_dir: Path,
    event_id: str,
    name: str | None = None,
    min_round_size: int = 4,
    intake_deadline_ts: float | None = None,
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
    return db.create_event(
        event_id,
        name or event_id,
        host_slug=secrets.token_urlsafe(24),
        seed=int(seed if seed is not None else secrets.randbits(31)),
        min_round_size=int(min_round_size),
        managed=True,
        access_mode="accounts",
        intake_open=True,
        intake_deadline_ts=intake_deadline_ts,
    )


def regen_host_slug(db: Database, event_id: str) -> str:
    if db.get_event(event_id) is None:
        raise RuleError("мероприятие не найдено")
    slug = secrets.token_urlsafe(24)
    db.update_event(event_id, host_slug=slug)
    return slug


def delete_event(
    db: Database, events_dir: Path, event_id: str, data_dir: Path | None = None
) -> None:
    root = event_dir(events_dir, event_id)  # проверяет id и не даёт выйти за пределы каталога
    ev = db.get_event(event_id)
    if ev is None:
        raise RuleError("мероприятие не найдено")
    db.delete_event(event_id)
    _CACHE.clear()
    if data_dir is not None:
        shutil.rmtree(Path(data_dir) / "public" / event_id, ignore_errors=True)
        shutil.rmtree(Path(data_dir) / "uploads" / event_id, ignore_errors=True)
    managed = bool(ev["managed"])
    if managed:
        # демо и мероприятия, созданные из админки, удаляются целиком
        shutil.rmtree(root, ignore_errors=True)
    else:
        # папка создана вручную: исходники (source/, assets/, questions.json, rules.md)
        # не трогаем — это единственная копия вопросов; удаляем только fallback
        shutil.rmtree(root / "fallback", ignore_errors=True)


def rebuild_event_from_sources(
    settings,
    event_id: str,
    name: str | None = None,
    source_dir: Path | None = None,
) -> dict:
    """Пересобирает questions.json и assets из source/<login>.pptx.

    Атомарно: сначала во временную папку, валидация, затем подмена. При ошибках текущее
    состояние мероприятия не меняется. Отчёт содержит только id и тип проблемы, без текстов.
    """
    from .importer import import_folder, validate, write_event

    root = event_dir(settings.events_dir, event_id)
    source = Path(source_dir) if source_dir is not None else root / "source"
    files = (
        sorted(
            p
            for p in source.glob("*.pptx")
            if not p.name.startswith("~$") and p.name.lower() != "template.pptx"
        )
        if source.is_dir()
        else []
    )
    if not files:
        return {
            "ok": False,
            "authors": [],
            "questions": 0,
            "warnings": [],
            "errors": [{"id": event_id, "problem": "в source нет файлов <login>.pptx"}],
        }
    result = import_folder(source)
    report = {
        "ok": not result.errors,
        "authors": list(result.authors),
        "questions": len(result.questions),
        "warnings": [dict(w) for w in result.warnings],
        "errors": [dict(e) for e in result.errors],
    }
    if result.errors:
        return report
    with tempfile.TemporaryDirectory(prefix="spyquiz-rebuild-") as tmp:
        tmp_events = Path(tmp)
        write_event(tmp_events, event_id, result, name=name)
        errors = validate(tmp_events, event_id)
        if errors:
            report["ok"] = False
            report["errors"] = [dict(e) for e in errors]
            return report
        # подмена результатов импорта в реальной папке
        shutil.rmtree(root / "assets", ignore_errors=True)
        (root / "assets").mkdir(parents=True, exist_ok=True)
        for item in (tmp_events / event_id / "assets").iterdir():
            shutil.copy2(item, root / "assets" / item.name)
        shutil.copy2(tmp_events / event_id / "questions.json", root / "questions.json")
    # публичные копии картинок пересоздаются с новыми токенами/содержимым
    shutil.rmtree(Path(settings.data_dir) / "public" / event_id, ignore_errors=True)
    _CACHE.clear()
    return report


QUESTION_MD_LIMITS = {
    "question_md": 4000,
    "answer_md": 1000,
    "accepted_md": 1000,
    "comment_md": 4000,
}


def _question_from_row(row: dict) -> dict:
    return {
        "id": f"{row['author']}-{int(row['idx'])}",
        "author": row["author"],
        "index": int(row["idx"]),
        "question_html": sanitize_html(md_to_html(row["question_md"] or "")),
        "answer_html": sanitize_html(md_to_html(row["answer_md"] or "")),
        "accepted_html": sanitize_html(md_to_html(row["accepted_md"] or "")),
        "comment_html": sanitize_html(md_to_html(row["comment_md"] or "")),
        "question_image": None,
        "answer_image": None,
        "time_sec": int(row["time_sec"] or 60),
    }


def build_questions_from_db(settings, db: Database, event_id: str) -> dict:
    """Собирает questions.json и assets/ из таблицы questions (ТЗ 9).

    Валидирует результат через loader.load_event во временной папке; при ошибке текущие
    файлы не меняются. При успехе атомарно подменяет questions.json и assets/, очищает
    data/public/<id>, сбрасывает кэш и пересоздаёт резервный HTML.
    """
    ev = db.get_event(event_id)
    if ev is None:
        return {
            "ok": False,
            "errors": [{"id": event_id, "problem": "мероприятие не найдено"}],
            "warnings": [],
        }
    rows = db.list_questions(event_id)
    if not rows:
        return {
            "ok": False,
            "errors": [{"id": event_id, "problem": "нечего собирать: нет ни одного вопроса"}],
            "warnings": [],
        }
    questions: list[dict] = []
    authors: list[str] = []
    assets: dict[str, bytes] = {}
    errors: list[dict] = []
    warnings: list[dict] = []
    for row in rows:
        qid = f"{row['author']}-{int(row['idx'])}"
        q = _question_from_row(row)
        if not text_of(q["question_html"]) and not row.get("question_image"):
            errors.append({"id": qid, "problem": "пустой вопрос"})
            continue
        if not text_of(q["answer_html"]):
            errors.append({"id": qid, "problem": "пустой ответ"})
            continue
        for field_name, kind in (("question_image", "q"), ("answer_image", "a")):
            rel = row.get(field_name)
            if not rel:
                continue
            src = (Path(settings.data_dir) / rel).resolve()
            uploads_root = (Path(settings.data_dir) / "uploads").resolve()
            try:
                src.relative_to(uploads_root)
            except ValueError:
                errors.append(
                    {"id": qid, "problem": f"картинка {field_name} вне каталога загрузок"}
                )
                continue
            if not src.is_file():
                errors.append({"id": qid, "problem": f"картинка {field_name} не найдена"})
                continue
            target = f"assets/{row['author']}-{int(row['idx'])}-{kind}{src.suffix.lower()}"
            assets[target] = src.read_bytes()
            q[field_name] = target
        if errors and errors[-1]["id"] == qid:
            continue
        questions.append(q)
        if row["author"] not in authors:
            authors.append(row["author"])
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings}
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
    root = event_dir(Path(settings.events_dir), event_id)
    root.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    build_dir = root / f".build-{token}"
    build_dir.mkdir()
    try:
        (build_dir / "assets").mkdir()
        for rel, data in assets.items():
            (build_dir / rel).write_bytes(data)
        (build_dir / "questions.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        loaded = loader.load_event(build_dir)
        if not loaded.ok:
            return {"ok": False, "errors": [dict(e) for e in loaded.errors], "warnings": warnings}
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
    _CACHE.clear()
    from .fallback import ensure_fallback

    try:
        ensure_fallback(settings, ev, db)
    except Exception as e:  # noqa: BLE001 — файлы собраны, комплект можно пересоздать вручную
        log.warning("fallback не пересоздан для %s: %s", event_id, e)
        warnings.append(
            {"id": event_id, "problem": f"резервный комплект не пересоздан: {type(e).__name__}"}
        )
    return {
        "ok": True,
        "errors": [],
        "warnings": warnings,
        "questions": len(questions),
        "authors": len(authors),
    }


def apply_source_change(
    settings,
    event_id: str,
    ev: dict,
    upload: dict[str, bytes] | None = None,
    remove=(),
) -> dict:
    """Применяет добавление/замену/удаление pptx транзакционно.

    Сначала изменения применяются к временной копии source и запускается пересборка.
    Только при успешном отчёте файлы записываются в реальный source; при ошибке source
    и questions.json остаются нетронутыми.
    """
    root = event_dir(settings.events_dir, event_id)
    source = root / "source"
    upload = dict(upload or {})
    remove = {str(login).lower() for login in remove}
    with tempfile.TemporaryDirectory(prefix="spyquiz-source-") as tmp:
        stage = Path(tmp)
        if source.is_dir():
            for path in source.glob("*.pptx"):
                if path.name.startswith("~$") or path.name.lower() == "template.pptx":
                    continue
                shutil.copy2(path, stage / path.name)
        for login in remove:
            (stage / f"{login}.pptx").unlink(missing_ok=True)
        for login, data in upload.items():
            (stage / f"{login.lower()}.pptx").write_bytes(data)
        report = rebuild_event_from_sources(settings, event_id, name=ev["name"], source_dir=stage)
        if not report["ok"]:
            return report
        source.mkdir(parents=True, exist_ok=True)
        for login in remove:
            (source / f"{login}.pptx").unlink(missing_ok=True)
        for login, data in upload.items():
            (source / f"{login.lower()}.pptx").write_bytes(data)
    return report


def rules_text(events_dir: Path, event_id: str) -> str:
    path = event_dir(events_dir, event_id) / "rules.md"
    return path.read_text(encoding="utf-8") if path.is_file() else DEFAULT_RULES


def host_url(public_url: str, event_id: str, slug: str) -> str:
    return f"{public_url}/e/{event_id}/h/{slug}"


def announce_host_link(public_url: str, event_id: str, slug: str, out=None) -> str:
    """Печатает ссылку ведущего и её ASCII-QR (segno) в логи — только адрес, без вопросов."""
    import segno

    url = host_url(public_url, event_id, slug)
    out = out or sys.stdout
    print(f"Мероприятие «{event_id}». Вход ведущего по QR: {url}", file=out, flush=True)
    try:
        segno.make(url, error="l").terminal(out=out, border=1)
    except Exception as e:  # noqa: BLE001 — QR в логах — удобство, не критичная функция
        print(f"(ASCII-QR не построен: {e})", file=out)
    return url


def create_mock_event(
    db: Database,
    events_dir: Path,
    event_id: str = "mock",
    players: int = 4,
    authors: int = 4,
    per_author: int = 2,
    name: str = "Моковое мероприятие",
) -> dict:
    """Создаёт (или пересоздаёт) мок: файлы, мероприятие, игроки и команды — как в разделе 9."""
    from . import mock

    if players < authors:
        raise RuleError("авторов не может быть больше, чем игроков")
    folder = event_dir(events_dir, event_id)
    mock.build(folder, players=players, authors=authors, per_author=per_author)
    (folder / "rules.md").write_text(DEFAULT_RULES, encoding="utf-8")
    if db.get_event(event_id) is None:
        db.create_event(
            event_id,
            name,
            host_slug=secrets.token_urlsafe(24),
            seed=mock.MOCK_SEED,
            min_round_size=mock.MOCK_MIN_ROUND_SIZE,
            is_mock=True,
            managed=True,
            access_mode="accounts",
            intake_open=False,
            questions_source="file",
        )
    else:
        db.clear_game(event_id)
        db.update_event(
            event_id,
            name=name,
            seed=mock.MOCK_SEED,
            is_mock=True,
            min_round_size=mock.MOCK_MIN_ROUND_SIZE,
            managed=True,
            access_mode="accounts",
            intake_open=False,
            questions_source="file",
        )
        db.conn.execute("DELETE FROM teams WHERE event_id=?", (event_id,))
        db.conn.commit()
    _CACHE.clear()
    read_questions(events_dir, event_id)  # проверка
    for i in range(1, players + 1):
        login = f"u{i}"
        if db.get_user(login) is None:
            db.create_user(login, A.hash_password("1234"))
        db.add_membership(event_id, login, 0, 10)
        db.upsert_player(event_id, login, team=1 if i % 2 else 2, is_captain=(i in (1, 2)))
    db.set_team(event_id, 1, mock.MOCK_TEAM_NAMES[0])
    db.set_team(event_id, 2, mock.MOCK_TEAM_NAMES[1])
    ev = db.get_event(event_id)
    assert ev is not None  # только что создан или обновлён
    return ev


def setup_demo_event(
    settings,
    db: Database,
    event_id: str,
    players: int,
    authors: int,
    per_author: int,
    *,
    announce: bool = True,
) -> dict:
    """Демо-мероприятие: мок + managed-метка + резервный комплект + ссылка ведущего."""
    ev = create_mock_event(db, settings.events_dir, event_id, players, authors, per_author)
    db.update_event(event_id, managed=1)
    from .fallback import ensure_fallback

    ensure_fallback(settings, ev, db)
    if announce:
        announce_host_link(settings.public_url, event_id, ev["host_slug"])
    return ev


def migrate_managed(settings, db: Database) -> None:
    """Миграция старых баз: .managed/is_mock -> events.managed; файл больше не нужен."""
    for ev in db.list_events():
        root = event_dir(settings.events_dir, ev["id"])
        marker = root / ".managed"
        if ev["is_mock"] or marker.is_file():
            db.update_event(ev["id"], managed=1)
            marker.unlink(missing_ok=True)
