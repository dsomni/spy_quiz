"""Текстовые помощники: минимальный Markdown правил (заголовки, списки, абзацы, жирный)."""

import html
import re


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
            out.append(f"<h3>{html.escape(line[3:])}</h3>")
        elif line.startswith("# "):
            close_list()
            out.append(f"<h2>{html.escape(line[2:])}</h2>")
        elif line.startswith("- "):
            open_list("ul")
            out.append(f"<li>{html.escape(line[2:])}</li>")
        else:
            m = re.match(r"^\d+\.\s+(.*)$", line)
            if m:
                open_list("ol")
                out.append(f"<li>{html.escape(m.group(1))}</li>")
            else:
                close_list()
                out.append(f"<p>{html.escape(line)}</p>")
    close_list()
    text = "\n".join(out)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
