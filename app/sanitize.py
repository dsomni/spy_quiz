import re
from html import escape
from html.parser import HTMLParser

ALLOWED = {"p", "br", "b", "i", "u", "sub", "sup", "ul", "ol", "li", "span", "img"}
VOID = {"br", "img"}
DROP_CONTENT = {"script", "style", "iframe", "object", "embed", "template"}
COLOR_RE = re.compile(
    r"^(#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}|[a-zA-Z]{3,20}|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))$"
)


def safe_asset_path(src: str) -> bool:
    if not src or ":" in src or src.startswith(("/", "\\")) or "\\" in src:
        return False
    parts = src.split("/")
    return parts[0] == "assets" and len(parts) >= 2 and all(p not in ("", ".", "..") for p in parts)


def _clean_style(style: str) -> str:
    out = []
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        k, v = (s.strip() for s in decl.split(":", 1))
        if k.lower() == "color" and COLOR_RE.match(v):
            out.append(f"color:{v}")
    return ";".join(out)


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED:
            return
        a = {k: (v or "") for k, v in attrs}
        if tag == "img":
            src = a.get("src", "")
            if not safe_asset_path(src):
                return
            s = f'<img src="{escape(src, True)}" alt="{escape(a.get("alt", ""), True)}'
            w = a.get("width", "")
            s += f'" width="{w}">' if w.isdigit() else '">'
            self.out.append(s)
            return
        if tag == "span":
            st = _clean_style(a.get("style", ""))
            self.out.append(f'<span style="{st}">' if st else "<span>")
            self.stack.append(tag)
            return
        self.out.append(f"<{tag}>")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in DROP_CONTENT:
            return
        self.handle_starttag(tag, attrs)
        if tag not in VOID and tag in ALLOWED and not self.skip:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in ALLOWED or tag in VOID or tag not in self.stack:
            return
        while self.stack:
            t = self.stack.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(escape(data, quote=False))

    def result(self) -> str:
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def sanitize_html(html: str) -> str:
    p = _Sanitizer()
    p.feed(html or "")
    p.close()
    return p.result()


def text_of(html: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html or "")
    return re.sub(r"\s+", " ", t).strip()
