"""Текстовые помощники: минимальный Markdown правил (заголовки, списки, абзацы, жирный)."""

import html
import re

BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*••]|\d+[.)])\s+")


def inline(text: str) -> str:
    """Строка без разметки: экранирование HTML, затем **жирный** в пределах одной строки.

    Жирный не может пересечь абзац или пункт списка: «**a\\nb**» остаётся текстом со звёздочками.
    """
    return BOLD_RE.sub(r"<b>\1</b>", html.escape(text))


def md_to_html(md: str) -> str:
    out: list[str] = []
    list_tag: str | None = None

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    def open_list(tag: str) -> None:
        nonlocal list_tag
        if list_tag != tag:
            close_list()
            out.append(f"<{tag}>")
            list_tag = tag

    for raw in md.splitlines():
        line = raw.rstrip()
        if not line:
            if list_tag:
                continue  # пустая строка внутри списка не разрывает список
            continue
        if line.startswith("## "):
            close_list()
            out.append(f"<h3>{inline(line[3:])}</h3>")
        elif line.startswith("# "):
            close_list()
            out.append(f"<h2>{inline(line[2:])}</h2>")
        elif line.startswith("- "):
            open_list("ul")
            out.append(f"<li>{inline(line[2:])}</li>")
        else:
            m = re.match(r"^\d+\.\s+(.*)$", line)
            if m:
                open_list("ol")
                out.append(f"<li>{inline(m.group(1))}</li>")
            else:
                close_list()
                out.append(f"<p>{inline(line)}</p>")
    close_list()
    return "\n".join(out)


def lines_to_list_html(text: str) -> str:
    """Каждая непустая строка — пункт <ul><li> (зачётные ответы «по одному в строке»).

    Маркер списка в начале строки («- », «1. ») не дублируется.
    """
    items = [inline(_LIST_MARKER_RE.sub("", line.strip())) for line in (text or "").splitlines()]
    items = [item for item in items if item]
    if not items:
        return ""
    return "<ul>\n" + "\n".join(f"<li>{item}</li>" for item in items) + "\n</ul>"
