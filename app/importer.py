"""Импорт вопросов из презентаций авторов (<login>.pptx по шаблону docs/TEMPLATE.md).

Детерминированная замена «агента-конвертера»: фигуры находятся по именам, текст превращается
в HTML, совместимый с app/sanitize.py, картинки перекодируются без метаданных, результат —
events/<id>/questions.json (+ assets/), который затем проверяется loader.load_event. В выход
не попадает ничего из метаданных pptx (автор документа, заметки докладчика, комментарии).
"""

import json
import re
import shutil
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_COLOR_TYPE
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.text.text import _Run

from .loader import DEFAULT_TIME, LOGIN_RE, MAX_TIME, MIN_TIME, load_event
from .sanitize import sanitize_html, text_of

FIELDS = ("question", "question_image", "answer", "accepted", "comment", "answer_image", "time")
REQUIRED = ("question", "answer")
# оформление слайда и подписи полей — игнорируются (текст в них не импортируется)
IGNORED = {
    "separator",
    "upper_bg",
    "lower_bg",
    "header",
    "hidden_note",
    "number",
    "title_bg",
    "instructions",
}
IMAGE_PLACEHOLDER_RE = re.compile(r"Картинка:\s*вставьте изображение", re.I)


@dataclass
class ImportResult:
    questions: list[dict] = field(default_factory=list)  # в порядке слайдов, по всем авторам
    authors: list[str] = field(default_factory=list)
    assets: dict[str, bytes] = field(default_factory=dict)  # assets/<login>-<n>-q.png -> bytes
    warnings: list[dict] = field(default_factory=list)  # {"id", "problem"} — для questions.json
    errors: list[dict] = field(default_factory=list)  # {"id", "problem"} — без текста вопросов

    @property
    def ok(self) -> bool:
        return not self.errors


def _run_html(run) -> str:
    """Один run → HTML: b/i/u/sup/sub и цвет (как в sanitize._clean_style)."""
    text = escape(run.text)
    if not text:
        return ""
    html = text
    font = run.font
    if font.color is not None and font.color.type == MSO_COLOR_TYPE.RGB:
        try:
            rgb = font.color.rgb
        except (AttributeError, ValueError):
            rgb = None
        if isinstance(rgb, RGBColor):
            html = f'<span style="color:#{str(rgb)}">{html}</span>'
    rpr = run._r.get_or_add_rPr()  # noqa: SLF001 — baseline доступен только через XML
    baseline = rpr.get("baseline")
    if baseline and int(baseline) > 0:
        html = f"<sup>{html}</sup>"
    elif baseline and int(baseline) < 0:
        html = f"<sub>{html}</sub>"
    if font.underline:
        html = f"<u>{html}</u>"
    if font.italic:
        html = f"<i>{html}</i>"
    if font.bold:
        html = f"<b>{html}</b>"
    return html


def _paragraph_html(paragraph) -> tuple[str, bool]:
    """Абзац → (HTML, это_маркированный_пункт). Перенос строки внутри абзаца → <br>."""
    parts = []
    for child in paragraph._p:  # noqa: SLF001
        tag = child.tag.split("}", 1)[-1]
        if tag == "r":
            parts.append(_run_html(_Run(child, paragraph)))
        elif tag == "br":
            parts.append("<br>")
    ppr = paragraph._p.pPr  # noqa: SLF001
    bulleted = ppr is not None and (
        ppr.find(qn("a:buChar")) is not None or ppr.find(qn("a:buAutoNum")) is not None
    )
    return "".join(parts), bulleted


def text_to_html(text_frame, one_line: bool = False) -> str:
    """Текст фигуры → HTML: абзацы в <p>, маркированные — в <ul><li>; затем sanitize_html.

    one_line: каждую непустую строку считать отдельным пунктом списка (для «Допустимых вариантов»).
    """
    paragraphs = [_paragraph_html(p) for p in text_frame.paragraphs]
    out: list[str] = []
    items: list[str] = []

    def flush_items():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()

    for html, bulleted in paragraphs:
        html = html.strip()
        if one_line:
            for line in re.split(r"<br\s*/?>|\n", html):
                if line.strip():
                    items.append(line.strip())
            continue
        if not html:
            continue
        if bulleted:
            items.append(html)
        else:
            flush_items()
            out.append(f"<p>{html}</p>")
    flush_items()
    return sanitize_html("\n".join(out))


def _shape_by_name(slide, name: str):
    """Фигура поля по имени; среди одноимённых предпочитаем картинку (заменённая рамка)."""
    candidates = [s for s in slide.shapes if s.name == name]
    pictures = [s for s in candidates if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    return pictures[0] if pictures else (candidates[0] if candidates else None)


def _picture_bytes(shape) -> tuple[bytes, str] | None:
    """Картинка фигуры → (байты без метаданных, расширение); None, если это рамка-заглушка."""
    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
        from .service import clean_image_data

        image = shape.image
        return clean_image_data(image.blob, f".{image.ext}")
    if shape.has_text_frame and IMAGE_PLACEHOLDER_RE.search(shape.text_frame.text or ""):
        return None
    return None


def _time_seconds(shape) -> tuple[int, str | None]:
    if shape is None or not shape.has_text_frame:
        return DEFAULT_TIME, None
    raw = shape.text_frame.text.strip()
    if not raw:
        return DEFAULT_TIME, None
    try:
        value = int(float(raw.replace(",", ".")))
    except ValueError:
        return DEFAULT_TIME, f"time {raw!r} не число — взято {DEFAULT_TIME} с"
    if not MIN_TIME <= value <= MAX_TIME:
        return DEFAULT_TIME, f"time {value} вне {MIN_TIME}–{MAX_TIME} — взято {DEFAULT_TIME} с"
    return value, None


def import_presentation(path: Path) -> ImportResult:
    """Один <login>.pptx → вопросы, картинки и ошибки (id: проблема) без текста вопросов."""
    from pptx import Presentation

    from .service import PublishError

    res = ImportResult()
    login = path.stem.strip().lower()
    if not LOGIN_RE.match(login):
        res.errors.append(
            {"id": path.stem, "problem": "имя файла не является логином (латиница, цифры, . _ -)"}
        )
        return res
    try:
        prs = Presentation(str(path))
    except Exception as e:  # noqa: BLE001 — битый pptx не должен ронять импорт
        res.errors.append({"id": login, "problem": f"не читается как pptx ({type(e).__name__})"})
        return res
    res.authors.append(login)
    slides = list(prs.slides)[1:]  # титульный слайд — инструкция
    if not slides:
        res.errors.append({"id": login, "problem": "нет слайдов с вопросами (только титульный)"})
        return res
    for index, slide in enumerate(slides, start=1):
        qid = f"{login}-{index}"
        shapes = {name: _shape_by_name(slide, name) for name in FIELDS}
        missing = [name for name in REQUIRED if shapes[name] is None]
        if missing:
            res.errors.append({"id": qid, "problem": "нет фигуры " + ", ".join(missing)})
            continue
        question_html = text_to_html(shapes["question"].text_frame)
        answer_html = text_to_html(shapes["answer"].text_frame)
        empty = [
            name
            for name, html in (("question", question_html), ("answer", answer_html))
            if not text_of(html)
        ]
        if empty:
            res.errors.append({"id": qid, "problem": "пустое поле " + ", ".join(empty)})
            continue
        q = {
            "id": qid,
            "author": login,
            "index": index,
            "question_html": question_html,
            "answer_html": answer_html,
            "accepted_html": "",
            "comment_html": "",
            "question_image": None,
            "answer_image": None,
        }
        if shapes["accepted"] is not None:
            q["accepted_html"] = text_to_html(shapes["accepted"].text_frame, one_line=True)
        if shapes["comment"] is not None:
            q["comment_html"] = text_to_html(shapes["comment"].text_frame)
        for field_name, kind in (("question_image", "q"), ("answer_image", "a")):
            try:
                picture = (
                    _picture_bytes(shapes[field_name]) if shapes[field_name] is not None else None
                )
            except PublishError as e:
                res.warnings.append({"id": qid, "problem": f"картинка {field_name}: {e}"})
                picture = None
            except Exception as e:  # noqa: BLE001 — битая картинка не роняет импорт
                problem = f"картинка {field_name}: не обработана ({type(e).__name__})"
                res.warnings.append({"id": qid, "problem": problem})
                picture = None
            if picture:
                data, ext = picture
                rel = f"assets/{login}-{index}-{kind}{ext}"
                res.assets[rel] = data
                q[field_name] = rel
        seconds, warning = _time_seconds(shapes["time"])
        q["time_sec"] = seconds
        if warning:
            res.warnings.append({"id": qid, "problem": warning})
        res.questions.append(q)
    return res


def import_folder(folder: Path) -> ImportResult:
    """Все <login>.pptx в папке (кроме template.pptx и временных файлов ~$...)."""
    folder = Path(folder)
    files = sorted(
        p
        for p in folder.glob("*.pptx")
        if not p.name.startswith("~$") and p.name.lower() != "template.pptx"
    )
    total = ImportResult()
    if not files:
        total.errors.append({"id": folder.name, "problem": "в папке нет файлов <login>.pptx"})
        return total
    for path in files:
        part = import_presentation(path)
        total.questions += part.questions
        total.authors += part.authors
        total.assets.update(part.assets)
        total.warnings += part.warnings
        total.errors += part.errors
    return total


def write_event(
    events_dir: Path, event_id: str, result: ImportResult, name: str | None = None
) -> Path:
    """Пишет events/<id>/questions.json и assets/ (только поля схемы; без метаданных pptx)."""
    folder = Path(events_dir) / event_id
    # assets всегда пересобираются целиком: картинки удалённых/заменённых авторов не остаются
    shutil.rmtree(folder / "assets", ignore_errors=True)
    (folder / "assets").mkdir(parents=True, exist_ok=True)
    for rel, data in result.assets.items():
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    payload = {
        "event": name or event_id,
        "authors": result.authors,
        "questions": result.questions,
        "warnings": [{"source": "import", **w} for w in result.warnings],
    }
    path = folder / "questions.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def validate(events_dir: Path, event_id: str) -> list[dict]:
    """loader.load_event по записанному файлу: ошибки импорта и структуры — «id: проблема»."""
    try:
        loaded = load_event(Path(events_dir) / event_id)
    except Exception as e:  # noqa: BLE001 — любая ошибка загрузки — ошибка импорта
        return [{"id": event_id, "problem": f"questions.json не читается: {type(e).__name__}"}]
    return list(loaded.errors)


__all__ = [
    "FIELDS",
    "IGNORED",
    "ImportResult",
    "import_folder",
    "import_presentation",
    "text_to_html",
    "validate",
    "write_event",
]
