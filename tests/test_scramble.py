"""Скремблирование: длина и разметка сохраняются, буквы и цифры меняются, детерминированность."""

from app.scramble import placeholder_svg, scramble_html, scramble_text


def test_scramble_text_shifts_within_alphabets():
    assert scramble_text("а") == "ж"  # +7
    assert scramble_text("А") == "Ж"
    assert scramble_text("ё") == "м"
    assert scramble_text("a") == "h"
    assert scramble_text("z") == "g"  # по кругу
    assert scramble_text("Z") == "G"
    assert scramble_text("0") == "3"
    assert scramble_text("9") == "2"  # по кругу
    assert scramble_text(" .,!?-—\n\t") == " .,!?-—\n\t"  # прочее как есть
    text = "Привет, мир 2024! Hello, world."
    out = scramble_text(text)
    assert len(out) == len(text) and out.split() == [w for w in out.split()]
    assert out == scramble_text(text)  # детерминирован


def test_scramble_html_keeps_markup_entities_and_text_nodes_only():
    src = (
        '<p class="a">Привет &amp; <b>мир</b></p>\n<ul><li>item 1</li></ul>'
        '<img src="uploads/x.png" alt="А">'
    )
    out = scramble_html(src)
    assert len(out) == len(src)
    assert out.count("<p") == 1 and 'class="a"' in out and "&amp;" in out
    assert "<b>упч</b>" in out  # «мир» → «упч» (внутри тега меняется только текст)
    assert 'src="uploads/x.png"' in out  # атрибуты не тронуты
    assert "Привет" not in out and "item" not in out and "2024" not in out
    assert out.startswith("<p") and out.endswith(">") and out.count("<li>") == 1


def test_placeholder_svg_and_uri():
    svg = placeholder_svg(4000, 3000)
    assert svg.startswith("<svg") and 'width="4000"' in svg and "картинка 4000×3000" in svg
    assert 'width="1"' in placeholder_svg(0, 99999)  # нулевая ширина → 1px
    assert placeholder_svg(0, 0).count('width="1"') == 2  # svg и rect
