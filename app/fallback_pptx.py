"""Резервная презентация events/<id>/fallback/<id>_game.pptx (раздел 10.1).

Авторов нет ни на слайдах, ни в заметках, ни в свойствах файла, ни в alt-тексте картинок. Таймеры —
GIF через Pillow (один проход, 1 кадр/с, кэш по длительности), автопереходы — p:transition advTm.
"""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from .service import EventData

GIF_DIR: Path | None = None  # задаётся в build(): data/timer_gifs
DARK = RGBColor(0x1F, 0x2A, 0x44)
ACCENT = RGBColor(0xC9, 0x3B, 0x3B)
MUTED = RGBColor(0x6B, 0x72, 0x80)


# ---------- GIF-таймер ----------
def _font(size: int):
    try:
        return ImageFont.load_default(size=size)  # Pillow >= 10.1: масштабируемый шрифт
    except TypeError:
        return ImageFont.load_default()


def timer_gif(seconds: int, cache_dir: Path) -> Path:
    """Обратный отсчёт цифрами и полосой; красный на последних 10 с; кэш по длительности."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = (
        cache_dir / f"timer2_{seconds}.gif"
    )  # новое имя: старый кэш с мелкими цифрами не используется
    if path.is_file():
        return path
    w, h = 480, 160
    font = _font(84)
    frames = []
    for left in range(seconds, -1, -1):
        img = Image.new("RGB", (w, h), (255, 255, 255))
        d = ImageDraw.Draw(img)
        red = left <= 10
        color = (200, 40, 40) if red else (40, 60, 90)
        text = str(left)
        x0, y0, x1, y1 = d.textbbox((0, 0), text, font=font)
        d.text(
            ((w - (x1 - x0)) // 2 - x0, (100 - (y1 - y0)) // 2 - y0), text, fill=color, font=font
        )
        d.rectangle((20, 110, w - 20, 140), outline=(200, 200, 200))
        frac = left / max(1, seconds)
        d.rectangle((22, 112, 22 + int((w - 44) * frac), 138), fill=color)
        frames.append(img)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=1000)
    return path


# ---------- HTML -> форматированный текст ----------
@dataclass
class Para:
    runs: list[dict] = field(default_factory=list)
    bullet: bool = False
    level: int = 0
    size: int = 24


class _Runs(HTMLParser):
    """Собирает абзацы из разрешённого HTML: b/i/u/sub/sup, списки, цвет span, br, img."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paras: list[Para] = []
        self.cur = Para()
        self.style = {"b": False, "i": False, "u": False, "sub": False, "sup": False, "color": None}
        self.images: list[str] = []
        self.depth = 0

    def _flush(self):
        if self.cur.runs:
            self.paras.append(self.cur)
        self.cur = Para()

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("p", "ul", "ol", "div", "li", "table"):
            self.depth += 1
            if tag == "li":
                self._flush()
                self.cur.bullet = True
            elif tag in ("p", "div"):
                self._flush()
        elif tag == "br":
            self.cur.runs.append({"text": "\n"})
        elif tag in ("b", "strong"):
            self.style["b"] = True
        elif tag in ("i", "em"):
            self.style["i"] = True
        elif tag == "u":
            self.style["u"] = True
        elif tag == "sub":
            self.style["sub"] = True
        elif tag == "sup":
            self.style["sup"] = True
        elif tag == "span":
            m = re.search(r"color:\s*(#[0-9a-fA-F]{3,6}|[a-zA-Z]+)", a.get("style", ""))
            if m:
                self.style["color"] = m.group(1)
        elif tag == "img":
            self.images.append(a.get("src", ""))

    def handle_endtag(self, tag):
        if tag in ("p", "ul", "ol", "div", "li", "table"):
            self._flush()
            self.depth = max(0, self.depth - 1)
        elif tag in ("b", "strong"):
            self.style["b"] = False
        elif tag in ("i", "em"):
            self.style["i"] = False
        elif tag == "u":
            self.style["u"] = False
        elif tag == "sub":
            self.style["sub"] = False
        elif tag == "sup":
            self.style["sup"] = False
        elif tag == "span":
            self.style["color"] = None

    def handle_data(self, data):
        self.cur.runs.append({"text": data, **self.style})

    def result(self) -> list[Para]:
        self._flush()
        return self.paras


def parse_html(html: str) -> tuple[list[Para], list[str]]:
    p = _Runs()
    p.feed(html or "")
    p.close()
    return p.result(), p.images


def _color(value: str | None) -> RGBColor | None:
    if not value:
        return None
    v = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return RGBColor.from_string(v[1:].upper())
    if re.fullmatch(r"#[0-9a-fA-F]{3}", v):
        return RGBColor.from_string("".join(c * 2 for c in v[1:]).upper())
    names = {
        "red": "FF0000",
        "blue": "0000FF",
        "green": "008000",
        "gray": "808080",
        "grey": "808080",
    }
    key = names.get(v.lower())
    return RGBColor.from_string(key) if key else None


def add_html_text(text_frame, html: str, size: int = 24, color=DARK) -> None:
    paras, _ = parse_html(html)
    text_frame.word_wrap = True
    first = True
    for para in paras:
        p = text_frame.paragraphs[0] if first else text_frame.add_paragraph()
        first = False
        p.alignment = PP_ALIGN.LEFT
        text = "".join(r["text"] for r in para.runs)
        if para.bullet:
            text = "• " + text.lstrip()
            p.level = para.level
        run = p.add_run()
        run.text = re.sub(r"\s+", " ", text).strip() if "\n" not in text else text
        if not run.text:
            continue
        run.font.size = Pt(size)
        run.font.color.rgb = color
        flags = para.runs[0] if para.runs else {}
        run.font.bold = bool(flags.get("b"))
        run.font.italic = bool(flags.get("i"))
        run.font.underline = bool(flags.get("u"))
        c = _color(flags.get("color"))
        if c:
            run.font.color.rgb = c
        if flags.get("sup"):
            run.font._rPr.set("baseline", "30000")  # noqa: SLF001
        if flags.get("sub"):
            run.font._rPr.set("baseline", "-25000")  # noqa: SLF001


# ---------- слайды ----------
def _blank(prs):
    return prs.slides.add_slide(prs.slide_layouts[6])


def _box(slide, x, y, w, h, text="", size=28, bold=False, color=DARK, align=PP_ALIGN.LEFT):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.TOP
    p = tf.paragraphs[0]
    p.alignment = align
    r = p.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color
    return tb


def _title(slide, text, sub=None):
    _box(slide, 0.5, 0.3, 12.3, 1.0, text, size=36, bold=True)
    if sub:
        _box(slide, 0.5, 1.2, 12.3, 0.5, sub, size=16, color=MUTED)


def _auto_advance(slide, seconds: float) -> None:
    """Автопереход: p:transition advTm (мс)."""
    sld = slide._element  # noqa: SLF001
    transition = etree.SubElement(sld, qn("p:transition"))
    transition.set("advTm", str(int(seconds * 1000)))
    transition.set("advClick", "1")


def _anon(pic, name: str = "Рисунок"):
    """Убирает имя файла (в нём логин автора) из name/descr картинки."""
    c = pic._element.nvPicPr.cNvPr  # noqa: SLF001
    c.set("descr", "")
    c.set("name", name)
    return pic


def _picture(slide, path: Path | None, x, y, max_w, max_h):
    if path is None or not path.is_file():
        return
    with Image.open(path) as im:
        iw, ih = im.size
    scale = min(max_w / iw, max_h / ih)
    w, h = iw * scale, ih * scale
    _anon(
        slide.shapes.add_picture(
            str(path),
            Inches(x + (max_w - w) / 2),
            Inches(y + (max_h - h) / 2),
            Inches(w),
            Inches(h),
        )
    )


def _asset(events_dir: Path, event_id: str, rel: str | None) -> Path | None:
    if not rel:
        return None
    p = (events_dir / event_id / rel).resolve()
    base = (events_dir / event_id).resolve()
    return p if p.is_relative_to(base) and p.is_file() else None


def _rules_paras(rules: str) -> list[str]:
    return [line.strip() for line in rules.splitlines() if line.strip()]


def build(
    path: Path,
    event: dict,
    data: EventData,
    rules: str,
    events_dir: Path,
    gif_dir: Path,
    team_names: tuple[str, str] = ("Команда А", "Команда Б"),
) -> Path:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    eid = event["id"]

    # --- вводные ---
    s = _blank(prs)
    _box(s, 0.5, 2.3, 12.3, 1.2, event["name"], size=48, bold=True, align=PP_ALIGN.CENTER)
    _box(s, 0.5, 3.6, 12.3, 0.8, "ЧГК с кротами", size=24, color=MUTED, align=PP_ALIGN.CENTER)
    s = _blank(prs)
    _title(s, "Правила")
    tb = s.shapes.add_textbox(Inches(0.6), Inches(1.3), Inches(12.1), Inches(5.8))
    tf = tb.text_frame
    tf.word_wrap = True
    first = True
    for line in _rules_paras(rules):
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        r = p.add_run()
        is_head = line.startswith("#")
        r.text = line.lstrip("# ").strip()
        r.font.size = Pt(22 if is_head else 16)
        r.font.bold = is_head
        r.font.color.rgb = DARK
    s = _blank(prs)
    _title(s, "Команды", "Составы и капитаны — на листе «Команды» таблицы")
    for i, name in enumerate(team_names):
        _box(s, 0.7 + i * 6.3, 2.6, 5.8, 1.4, name, size=44, bold=True, align=PP_ALIGN.CENTER)

    # --- раунды ---
    for r, qs in enumerate(data.rounds, start=1):
        s = _blank(prs)
        _box(s, 0.5, 2.5, 12.3, 1.5, f"Раунд {r}", size=64, bold=True, align=PP_ALIGN.CENTER)
        for q in qs:
            s = _blank(prs)
            _box(s, 0.5, 0.2, 12.3, 0.6, f"Вопрос №{q.num}", size=24, bold=True, color=ACCENT)
            tb = s.shapes.add_textbox(Inches(0.5), Inches(0.9), Inches(7.6), Inches(4.5))
            add_html_text(tb.text_frame, q.question_html, size=26)
            _picture(s, _asset(events_dir, eid, q.question_image), 8.3, 0.9, 4.5, 3.4)
            gif = timer_gif(q.time_sec, gif_dir)
            _anon(
                s.shapes.add_picture(str(gif), Inches(9.0), Inches(4.5), Inches(3.6), Inches(1.2)),
                "Таймер",
            )
            _box(
                s, 0.5, 5.9, 7.6, 0.8, f"Время на обсуждение: {q.time_sec} с", size=22, color=MUTED
            )
            _auto_advance(s, q.time_sec)
            s = _blank(prs)
            _box(s, 0.5, 0.4, 12.3, 1.0, f"Вопрос №{q.num}. Запись ответов", size=32, bold=True)
            _box(s, 0.5, 1.5, 12.3, 0.8, "Капитаны, впишите ответ на листок", size=24, color=MUTED)
            gif = timer_gif(10, gif_dir)
            _anon(
                s.shapes.add_picture(str(gif), Inches(4.9), Inches(2.6), Inches(3.6), Inches(1.2)),
                "Таймер",
            )
            _box(s, 0.5, 4.2, 12.3, 0.8, "10 секунд", size=28, bold=True, align=PP_ALIGN.CENTER)
            _auto_advance(s, 10)
        s = _blank(prs)
        _title(s, "Выбор крота", "После раунда: один жетон на раунд, можно пропустить")
        _box(
            s,
            0.7,
            1.9,
            12,
            3.6,
            "На листке напишите: номер вопроса и логин участника своей команды,\n"
            "которого вы считаете автором.\n"
            "Либо «пропускаю».\n"
            "Листки сдаются ведущему и вскрываются только в конце игры.",
            size=22,
        )
        for q in qs:
            s = _blank(prs)
            _box(s, 0.5, 0.2, 12.3, 0.6, f"Ответ на №{q.num}", size=24, bold=True, color=ACCENT)
            tb = s.shapes.add_textbox(Inches(0.5), Inches(0.9), Inches(7.6), Inches(2.6))
            add_html_text(tb.text_frame, q.question_html, size=18, color=MUTED)
            tb = s.shapes.add_textbox(Inches(0.5), Inches(3.4), Inches(7.6), Inches(1.4))
            add_html_text(tb.text_frame, q.answer_html, size=28)
            tb = s.shapes.add_textbox(Inches(0.5), Inches(4.6), Inches(7.6), Inches(2.4))
            add_html_text(tb.text_frame, q.comment_html, size=16, color=MUTED)
            _picture(s, _asset(events_dir, eid, q.answer_image), 8.3, 0.9, 4.5, 3.0)
        s = _blank(prs)
        _title(s, f"Счёт раунда {r}", "Заполняет ведущий по таблице")
        rows, cols = 3, 3
        table = s.shapes.add_table(
            rows, cols, Inches(2.5), Inches(2.0), Inches(8.3), Inches(2.2)
        ).table
        for j, name in enumerate(("", team_names[0], team_names[1])):
            table.cell(0, j).text = name
        table.cell(1, 0).text = f"Раунд {r}"
        table.cell(2, 0).text = "Итого"

    # --- финал ---
    for caption in ("Разбор вопросов", "Итоги", "Победитель"):
        s = _blank(prs)
        _box(s, 0.5, 2.6, 12.3, 1.4, caption, size=60, bold=True, align=PP_ALIGN.CENTER)
        if caption == "Разбор вопросов":
            _box(
                s,
                0.5,
                4.2,
                12.3,
                0.6,
                "Показывайте по таблице: авторы, ответы, обвинения",
                size=20,
                color=MUTED,
                align=PP_ALIGN.CENTER,
            )

    # свойства файла чистим: авторов быть не должно нигде
    cp = prs.core_properties
    cp.author = ""
    cp.last_modified_by = ""
    cp.title = event["name"]
    cp.subject = ""
    cp.comments = ""
    cp.keywords = ""
    cp.category = ""
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return path


def slide_texts(path: Path) -> list[str]:
    """Весь текст слайдов и заметок (для проверки отсутствия авторов)."""
    prs = Presentation(str(path))
    out = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                out.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        out.append(cell.text)
        if slide.has_notes_slide:
            out.append(slide.notes_slide.notes_text_frame.text)
    return out
