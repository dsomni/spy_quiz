"""Моковое мероприятие: 4 игрока (u1–u4), по 2 вопроса у каждого, 2 раунда по 4 вопроса."""

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

MOCK_SEED = 2027
MOCK_PLAYERS = 4
MOCK_AUTHORS = 4
MOCK_PER_AUTHOR = 2
MOCK_MIN_ROUND_SIZE = 4
MOCK_TEAM_NAMES = ("Команда 1", "Команда 2")


def _clock(path: Path) -> None:
    img = Image.new("RGB", (640, 360), (40, 60, 90))
    d = ImageDraw.Draw(img)
    d.ellipse((140, 30, 500, 350), fill=(240, 240, 230))
    d.line((320, 190, 320, 90), fill=(20, 20, 20), width=10)
    d.line((320, 190, 400, 220), fill=(20, 20, 20), width=6)
    img.save(path)


def _leaf(path: Path, color: tuple[int, int, int]) -> None:
    img = Image.new("RGB", (640, 360), (245, 245, 240))
    d = ImageDraw.Draw(img)
    d.polygon(
        [
            (320, 40),
            (360, 120),
            (430, 90),
            (410, 170),
            (500, 170),
            (440, 230),
            (470, 290),
            (380, 270),
            (330, 330),
            (310, 330),
            (260, 270),
            (170, 290),
            (200, 230),
            (140, 170),
            (230, 170),
            (210, 90),
            (280, 120),
        ],
        fill=color,
    )
    d.rectangle((316, 300, 324, 350), fill=(90, 60, 30))
    img.save(path)


# (номер автора, индекс вопроса) -> содержимое; остальное генерируется формулой.
_MOCK: dict[tuple[int, int], dict[str, Any]] = {  # значения: str | Callable[[Path], None]
    (1, 1): {
        "q": "<p>Сколько секунд в одном часе?</p>",
        "a": "<p><b>3600</b></p>",
        "acc": "<ul><li>3600 секунд</li></ul>",
        "c": "<p>В минуте 60 секунд, в часе 60 минут: 60 × 60 = 3600.</p>",
        "image": _clock,
    },
    (1, 2): {
        "q": "<p>Какая планета Солнечной системы расположена ближе всех к Солнцу?</p>",
        "a": "<p>Меркурий</p>",
        "c": "<p>Среднее расстояние от Солнца — около 58 млн км.</p>",
    },
    (2, 1): {
        "q": "<p>Сколько сторон у правильного гексагона?</p>",
        "a": "<p><b>6</b></p>",
        "c": "<p>Гексагон — шестиугольник.</p>",
        "time": 30,
    },
    (2, 2): {
        "q": "<p>Какой газ преобладает в атмосфере Земли?</p>",
        "a": "<p>Азот</p>",
        "acc": "<ul><li>N₂</li><li>нитроген</li></ul>",
        "c": "<p>Азот составляет около 78 % атмосферы.</p>",
    },
    (3, 1): {
        "q": "<p>Какой город является столицей Канады?</p>",
        "a": "<p>Оттава</p>",
        "acc": "<ul><li>Ottawa</li></ul>",
        "c": "<p>Не Торонто и не Монреаль.</p>",
    },
    (3, 2): {
        "q": "<p>Что изображено на флаге Канады?</p>",
        "a": "<p>Кленовый лист</p>",
        "c": "<p>Лист сахарного клёна — символ Канады с 1965 года.</p>",
        "image": lambda p: _leaf(p, (200, 30, 30)),
        "aimage": lambda p: _leaf(p, (40, 140, 60)),
    },
    (4, 1): {
        "q": "<p>Что из перечисленного является <b>государством</b>?</p>"
        "<ul><li>Евразия</li><li>Гренландия</li><li>Франция</li></ul>",
        "a": "<p><b>Франция</b></p>",
        "acc": "<ul><li>Французская Республика</li></ul>",
        "c": "<p><b>Разбор:</b></p><ul><li>Евразия — континент</li>"
        "<li>Гренландия — территория Дании</li></ul>",
    },
    (4, 2): {
        "q": "<p>Сколько килограммов в одной тонне?</p>",
        "a": "<p>1000</p>",
        "c": "<p>Приставка «кило» означает тысячу.</p>",
    },
}


def build(
    root: Path,
    players: int = MOCK_PLAYERS,
    authors: int = MOCK_AUTHORS,
    per_author: int = MOCK_PER_AUTHOR,
) -> dict:
    """Пишет events/<id>/questions.json и assets/, возвращает содержимое questions.json."""
    root = Path(root)
    (root / "assets").mkdir(parents=True, exist_ok=True)
    logins = [f"u{i}" for i in range(1, players + 1)]
    author_logins = logins[:authors]
    qs = []
    for a in author_logins:
        num = int(a[1:])
        for i in range(1, per_author + 1):
            qid = f"{a}-{i}"
            spec: dict[str, Any] | None = _MOCK.get((num, i))
            if spec is None:
                spec = {
                    "q": f"<p>Вопрос {qid}: сколько будет <b>{i}+{i}</b>?</p>",
                    "a": f"<p><b>{2 * i}</b></p>",
                    "acc": "",
                    "c": "<p>Это моковый вопрос.</p>",
                }
            q = {
                "id": qid,
                "author": a,
                "index": i,
                "question_html": spec["q"],
                "answer_html": spec["a"],
                "accepted_html": spec.get("acc", ""),
                "comment_html": spec.get("c", ""),
                "question_image": None,
                "answer_image": None,
            }
            if spec.get("image"):
                rel = f"assets/{qid}-q.png"
                spec["image"](root / rel)
                q["question_image"] = rel
            if spec.get("aimage"):
                rel = f"assets/{qid}-a.png"
                spec["aimage"](root / rel)
                q["answer_image"] = rel
            if spec.get("time"):
                q["time_sec"] = spec["time"]
            qs.append(q)
    data = {"event": root.name, "authors": author_logins, "questions": qs, "warnings": []}
    (root / "questions.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return data


def question_rows(
    players: int = MOCK_PLAYERS,
    authors: int = MOCK_AUTHORS,
    per_author: int = MOCK_PER_AUTHOR,
) -> list[dict]:
    """Строки для таблицы questions (текстовые вопросы, без картинок)."""
    from .sanitize import text_of

    logins = [f"u{i}" for i in range(1, players + 1)]
    rows = []
    for a in logins[:authors]:
        num = int(a[1:])
        for i in range(1, per_author + 1):
            spec = _MOCK.get((num, i)) or {
                "q": f"<p>Вопрос {a}-{i}: сколько будет <b>{i}+{i}</b>?</p>",
                "a": f"<p><b>{2 * i}</b></p>",
                "acc": "",
                "c": "<p>Это моковый вопрос.</p>",
            }
            rows.append(
                {
                    "author": a,
                    "idx": i,
                    "question_md": text_of(spec["q"]),
                    "answer_md": text_of(spec["a"]),
                    "accepted_md": text_of(spec.get("acc", "")),
                    "comment_md": text_of(spec.get("c", "")),
                    "time_sec": spec.get("time", 60),
                }
            )
    return rows
