"""Текстовые помощники: минимальный Markdown правил (заголовки, списки, абзацы, жирный)."""

import html
import re


def md_to_html(md: str) -> str:
    out, in_list = [], False
    for line in md.splitlines():
        line = line.rstrip()
        if not line:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if line.startswith("# "):
            out.append(f"<h2>{html.escape(line[2:])}</h2>")
        elif line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{html.escape(line[2:])}</li>")
        else:
            out.append(f"<p>{html.escape(line)}</p>")
    if in_list:
        out.append("</ul>")
    return re.sub(r"(\*\*[^*]+\*\*)", r"<b>\1</b>", "\n".join(out)).replace("**", "")
