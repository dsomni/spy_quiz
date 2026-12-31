"""Скремблирование текста для безопасного превью: сдвиг букв внутри алфавита, разметка не меняется.

Только текстовые узлы HTML (парсер как в sanitize.py): теги, атрибуты, сущности, пробелы,
переводы строк и знаки препинания остаются на месте. Кириллица (строчные/заглавные, с ё) и
латиница — сдвиг +7 по кругу, цифры — +3 по кругу. Длина строки и число слов не меняются.
"""

from html.parser import HTMLParser

SHIFT = 7
DIGIT_SHIFT = 3

_LOWER = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
_UPPER = _LOWER.upper()
_LOWER_LA = "abcdefghijklmnopqrstuvwxyz"
_UPPER_LA = _LOWER_LA.upper()


def shift_char(ch: str, alphabet: str, shift: int) -> str:
    i = alphabet.find(ch)
    return alphabet[(i + shift) % len(alphabet)] if i >= 0 else ch


def scramble_text(text: str) -> str:
    out = []
    for ch in text:
        if ch.isdigit() and ch.isascii():
            out.append(str((int(ch) + DIGIT_SHIFT) % 10))
        elif ch in _LOWER:
            out.append(shift_char(ch, _LOWER, SHIFT))
        elif ch in _UPPER:
            out.append(shift_char(ch, _UPPER, SHIFT))
        elif ch in _LOWER_LA:
            out.append(shift_char(ch, _LOWER_LA, SHIFT))
        elif ch in _UPPER_LA:
            out.append(shift_char(ch, _UPPER_LA, SHIFT))
        else:
            out.append(ch)
    return "".join(out)


class _Scrambler(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.out.append(self.get_starttag_text() or "")

    def handle_startendtag(self, tag, attrs):
        self.out.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        self.out.append(f"</{tag}>")

    def handle_entityref(self, name):
        self.out.append(f"&{name};")

    def handle_charref(self, name):
        self.out.append(f"&#{name};")

    def handle_data(self, data):
        self.out.append(scramble_text(data))


def scramble_html(html: str) -> str:
    """Скремблирует текстовые узлы HTML; теги/атрибуты/сущности не трогает."""
    p = _Scrambler()
    p.feed(html or "")
    p.close()
    return "".join(p.out)


def placeholder_svg(width: int, height: int) -> str:
    """SVG-плейсхолдер картинки тех же пропорций (без реальных пикселей)."""
    w = max(1, min(int(width), 10000))
    h = max(1, min(int(height), 10000))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="{w}" height="{h}" fill="#243049"/>'
        f'<path d="M0 0L{w} {h}M{w} 0L0 {h}" stroke="#2b3650" stroke-width="{max(2, w // 200)}"/>'
        f'<text x="50%" y="50%" fill="#9aa5b8" font-size="{max(14, min(w, h) // 12)}" '
        f'font-family="system-ui, sans-serif" text-anchor="middle" dominant-baseline="middle">'
        f"картинка {w}×{h}</text></svg>"
    )


def placeholder_data_uri(width: int, height: int) -> str:
    import base64

    return "data:image/svg+xml;base64," + base64.b64encode(
        placeholder_svg(width, height).encode("utf-8")
    ).decode("ascii")
