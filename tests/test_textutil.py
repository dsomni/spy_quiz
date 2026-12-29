"""Markdown правил: заголовки, списки, жирный и экранирование HTML."""

from app.textutil import md_to_html


def test_headings_lists_bold_and_blank_inside_list():
    text = "\n".join(
        [
            "# Правила",
            "",
            "## Раздел",
            "",
            "**жирный**",
            "",
            "- первый",
            "",
            "- второй",
            "",
            "1. один",
            "2. два",
            "",
            "Обычный абзац.",
        ]
    )
    out = md_to_html(text)
    assert "<h2>Правила</h2>" in out
    assert "<h3>Раздел</h3>" in out
    assert "<b>жирный</b>" in out
    assert "<ul>\n<li>первый</li>\n<li>второй</li>\n</ul>" in out
    assert "<ol>\n<li>один</li>\n<li>два</li>\n</ol>" in out
    assert "<p>Обычный абзац.</p>" in out


def test_markdown_escapes_html_and_keeps_unpaired_bold():
    out = md_to_html("<script>alert(1)</script> и & **ok**")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out and "&amp;" in out
    assert "<b>ok</b>" in out
    assert md_to_html("**x") == "<p>**x</p>"  # непарные ** остаются текстом


def test_fallback_rules_render_markdown():
    # тот же фильтр используется в app и в fallback; проверяем базовую разметку
    out = md_to_html("## Раздел\n- a\n- b\n\n1. один")
    assert "<h3>Раздел</h3>" in out and "<li>a</li>" in out and "<ol>" in out


def test_bold_is_applied_per_line_only():
    """Жирный в пределах строки: «**a**\\n**b**» — два <b>, «**a\\nb**» — текст со звёздочками."""
    two = md_to_html("**a**\n**b**")
    assert two.count("<b>") == 2 and "<b>a</b>" in two and "<b>b</b>" in two
    assert two == "<p><b>a</b></p>\n<p><b>b</b></p>"
    crossed = md_to_html("**a\nb**")
    assert "<b>" not in crossed and "**a" in crossed and "b**" in crossed
    inside_list = md_to_html("- **x** и **y**\n- обычный")
    assert "<li><b>x</b> и <b>y</b></li>" in inside_list
    assert "<script>" not in md_to_html("**a**<script>x</script>")


def test_lines_to_list_html_one_item_per_line():
    from app.textutil import lines_to_list_html

    out = lines_to_list_html("вариант А\n\n- вариант Б\n1. вариант В\n")
    assert out == "<ul>\n<li>вариант А</li>\n<li>вариант Б</li>\n<li>вариант В</li>\n</ul>"
    assert lines_to_list_html("") == "" and lines_to_list_html("\n  \n") == ""
    assert "<b>жирный</b>" in lines_to_list_html("**жирный**")
    assert lines_to_list_html("<b>x</b>") == "<ul>\n<li>&lt;b&gt;x&lt;/b&gt;</li>\n</ul>"
