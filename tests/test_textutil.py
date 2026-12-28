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
