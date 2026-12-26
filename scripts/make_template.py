#!/usr/bin/env python
"""Генерирует template.pptx — шаблон презентации для авторов вопросов (раздел 5.1 ТЗ).

Файл уже лежит в корне проекта; скрипт нужен, чтобы пересоздать его после правок.
Поля ищутся скриптом import_pptx.py по именам фигур: question, question_image, answer,
accepted, comment, answer_image, time. Подписи — отдельные фигуры с именами label_*.
"""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "template.pptx"

DARK = RGBColor(0x1F, 0x2A, 0x44)
ACCENT = RGBColor(0xC9, 0x3B, 0x3B)
HIDDEN = RGBColor(0x6B, 0x72, 0x80)
LIGHT = RGBColor(0xF4, 0xF4, 0xF0)
UPPER_BG = RGBColor(0xFF, 0xFF, 0xFF)
LOWER_BG = RGBColor(0xEE, 0xF3, 0xF8)
LABEL = RGBColor(0x55, 0x5F, 0x70)

INSTRUCTIONS = [
    ("ЧГК с кротами: шаблон для авторов", 30, True),
    ("", 12, False),
    ("Как пользоваться", 18, True),
    ("1. Сохраните копию этого файла под именем <login>.pptx (например, alice.pptx).", 14, False),
    ("2. Слайд 2 — образец. Скопируйте его 5–6 раз (по одному вопросу на слайд).", 14, False),
    ("3. Заполняйте текст в фигурах с подписями: Вопрос, Ответ, Допустимые варианты,", 14, False),
    ("   Комментарий, Время. Картинки вставляйте вместо рамок «Картинка к вопросу» и", 14, False),
    ("   «Картинка к ответу» (по желанию, по одной).", 14, False),
    ("", 12, False),
    ("Правила", 18, True),
    ("• 5–6 вопросов, один вопрос на слайд. Титульный слайд не заполняется.", 14, False),
    (
        "• Не подписывайте слайды своим именем и не оставляйте метаданные автора в картинках.",
        14,
        False,
    ),
    ("• Без анимации и видео. Только текст и статичные картинки.", 14, False),
    (
        "• Ответ — короткий (слово, число, фраза). Зато в «Допустимых вариантах» перечислите",
        14,
        False,
    ),
    ("   синонимы и написания, которые вы готовы засчитать.", 14, False),
    ("• Время — число секунд на обсуждение, от 15 до 300 (по умолчанию 60).", 14, False),
    ("• Верхняя часть слайда (Вопрос, Картинка к вопросу) видна во время вопроса.", 14, False),
    ("   Нижняя (Ответ, Допустимые варианты, Комментарий, Картинка к ответу, Время)", 14, False),
    ("   скрыта до проверки.", 14, False),
    (
        "• Не переименовывайте фигуры: конвертер находит поля по именам (см. docs/TEMPLATE.md).",
        14,
        False,
    ),
    ("• Лучшая сложность: на вопрос отвечают примерно 50–75 % команд.", 14, False),
]

SAMPLE = {
    "question": "Сколько секунд в одном часе?",
    "answer": "3600",
    "accepted": "3600 секунд; три тысячи шестьсот",
    "comment": "В минуте 60 секунд, в часе 60 минут: 60 × 60 = 3600.",
    "time": "60",
}

FIELDS = [  # (имя фигуры, подпись, x, y, w, h)
    ("question", "Вопрос — показывается командам (обязательно)", 0.45, 0.95, 7.4, 2.25),
    (
        "question_image",
        "Картинка к вопросу (по желанию): замените рамку изображением",
        8.15,
        0.95,
        4.7,
        2.25,
    ),
    ("answer", "Ответ — коротко (обязательно)", 0.45, 4.15, 5.9, 1.05),
    ("accepted", "Допустимые варианты — по одному в строке", 0.45, 5.6, 5.9, 1.55),
    ("comment", "Комментарий — показывается при проверке", 6.6, 4.15, 4.4, 3.0),
    ("answer_image", "Картинка к ответу (по желанию)", 11.2, 4.15, 1.75, 1.75),
    ("time", "Время, сек (15–300)", 11.2, 6.25, 1.75, 0.9),
]


def _text(shape, text: str, size: int, bold: bool = False, color=DARK, align=PP_ALIGN.LEFT) -> None:
    tf = shape.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.TOP
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color


def _box(
    slide,
    name,
    x,
    y,
    w,
    h,
    text="",
    size=12,
    bold=False,
    color=DARK,
    fill=None,
    line=None,
    align=PP_ALIGN.LEFT,
    shape=MSO_SHAPE.RECTANGLE,
):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    s.name = name
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(1.25)
    if text:
        _text(s, text, size, bold, color, align)
    s.text_frame.margin_left = s.text_frame.margin_right = Inches(0.12)
    s.text_frame.margin_top = s.text_frame.margin_bottom = Inches(0.08)
    return s


def _label(slide, name, x, y, w, text):
    return _box(slide, f"label_{name}", x, y - 0.32, w, 0.3, text, size=10, color=LABEL)


def build(path: Path = TEMPLATE) -> Path:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # --- слайд 1: инструкция ---
    title = prs.slides.add_slide(blank)
    _box(title, "title_bg", 0, 0, 13.333, 7.5, fill=DARK)
    body = _box(title, "instructions", 0.7, 0.5, 12, 6.6, fill=None)
    tf = body.text_frame
    tf.word_wrap = True
    first = True
    for text, size, bold in INSTRUCTIONS:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        run = p.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = (
            RGBColor(0xFF, 0xFF, 0xFF) if size >= 18 else RGBColor(0xE6, 0xE9, 0xEF)
        )
        if size >= 18:
            p.space_after = Pt(6)

    # --- слайд 2: образец вопроса ---
    q = prs.slides.add_slide(blank)
    _box(q, "upper_bg", 0, 0, 13.333, 3.5, fill=UPPER_BG)
    _box(q, "lower_bg", 0, 3.5, 13.333, 4.0, fill=LOWER_BG)
    _box(
        q,
        "header",
        0.45,
        0.25,
        7,
        0.5,
        "ОБРАЗЕЦ: скопируйте этот слайд для каждого вопроса",
        size=11,
        bold=True,
        color=ACCENT,
    )
    for name, label, x, y, w, h in FIELDS:
        lower = name in {"answer", "accepted", "comment", "answer_image", "time"}
        _label(q, name, x, y, w, label)
        if name in {"question_image", "answer_image"}:
            s = _box(
                q,
                name,
                x,
                y,
                w,
                h,
                "Картинка: вставьте изображение",
                size=11,
                color=HIDDEN,
                fill=None,
                line=HIDDEN,
                align=PP_ALIGN.CENTER,
            )
            s.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        else:
            text = SAMPLE.get(name, "")
            size = 24 if name == "question" else 18 if name == "answer" else 14
            bold = name in {"question", "answer"}
            color = DARK if not lower else RGBColor(0x1A, 0x1A, 0x1A)
            _box(
                q,
                name,
                x,
                y,
                w,
                h,
                text,
                size=size,
                bold=bold,
                color=color,
                fill=None if not lower else RGBColor(0xFF, 0xFF, 0xFF),
                line=HIDDEN,
            )
    # разделитель и подпись к скрытой части
    sep = q.shapes.add_connector(1, Inches(0), Inches(3.5), Inches(13.333), Inches(3.5))
    sep.name = "separator"
    sep.line.color.rgb = ACCENT
    sep.line.width = Pt(2)
    _box(
        q,
        "hidden_note",
        8.4,
        3.08,
        4.6,
        0.38,
        "▼ нижняя часть скрыта до проверки",
        size=10,
        bold=True,
        color=ACCENT,
        align=PP_ALIGN.RIGHT,
    )
    _box(
        q, "number", 10.6, 0.25, 2.3, 0.5, "Вопрос № __", size=12, color=LABEL, align=PP_ALIGN.RIGHT
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return path


if __name__ == "__main__":
    print(f"Шаблон записан: {build()}")
