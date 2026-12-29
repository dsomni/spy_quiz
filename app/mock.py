"""Моковое мероприятие: 4 игрока (u1–u4), по 2 вопроса у каждого, 2 раунда по 4 вопроса."""

from typing import Any

from PIL import Image, ImageDraw

MOCK_SEED = 2027
MOCK_PLAYERS = 4
MOCK_AUTHORS = 4
MOCK_PER_AUTHOR = 2
MOCK_MIN_ROUND_SIZE = 4
MOCK_TEAM_NAMES = ("Команда 1", "Команда 2")  # = game.DEFAULT_TEAM_NAMES


def _clock() -> bytes:
    import io

    img = Image.new("RGB", (640, 360), (40, 60, 90))
    d = ImageDraw.Draw(img)
    d.ellipse((140, 30, 500, 350), fill=(240, 240, 230))
    d.line((320, 190, 320, 90), fill=(20, 20, 20), width=10)
    d.line((320, 190, 400, 220), fill=(20, 20, 20), width=6)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _leaf(color: tuple[int, int, int]) -> bytes:
    import io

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
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# (номер автора, индекс вопроса) -> содержимое; остальное генерируется формулой.
_MOCK: dict[tuple[int, int], dict[str, Any]] = {
    (1, 1): {
        "q": "**Сколько секунд в одном часе?**",
        "a": "**3600**",
        "acc": "- 3600 секунд",
        "c": "В минуте 60 секунд, в часе 60 минут: 60 × 60 = 3600.",
        "image": "clock",
    },
    (1, 2): {
        "q": "Какая планета Солнечной системы расположена ближе всех к Солнцу?",
        "a": "Меркурий",
        "c": "Среднее расстояние от Солнца — около 58 млн км.",
    },
    (2, 1): {
        "q": "Сколько сторон у правильного гексагона?",
        "a": "**6**",
        "c": "Гексагон — шестиугольник.",
        "time": 30,
    },
    (2, 2): {
        "q": "Какой газ преобладает в атмосфере Земли?",
        "a": "Азот",
        "acc": "- N₂\n- нитроген",
        "c": "Азот составляет около 78 % атмосферы.",
    },
    (3, 1): {
        "q": "Какой город является столицей Канады?",
        "a": "Оттава",
        "acc": "- Ottawa",
        "c": "Не Торонто и не Монреаль.",
    },
    (3, 2): {
        "q": "Что изображено на флаге Канады?",
        "a": "Кленовый лист",
        "c": "Лист сахарного клёна — символ Канады с 1965 года.",
        "image": "leaf-red",
        "aimage": "leaf-green",
    },
    (4, 1): {
        "q": (
            "Что из перечисленного является **государством**?\n\n- Евразия\n- Гренландия\n- Франция"
        ),
        "a": "**Франция**",
        "acc": "- Французская Республика",
        "c": "**Разбор:**\n- Евразия — континент\n- Гренландия — территория Дании",
    },
    (4, 2): {
        "q": "Сколько килограммов в одной тонне?",
        "a": "1000",
        "c": "Приставка «кило» означает тысячу.",
    },
}


def _image_bytes(kind: str) -> bytes:
    if kind == "clock":
        return _clock()
    return _leaf((200, 30, 30) if kind == "leaf-red" else (40, 140, 60))


def question_rows(
    settings,
    event_id: str,
    players: int = MOCK_PLAYERS,
    authors: int = MOCK_AUTHORS,
    per_author: int = MOCK_PER_AUTHOR,
) -> list[dict]:
    """Строки для таблицы questions (Markdown + картинки как загрузки)."""
    from . import intake

    logins = [f"u{i}" for i in range(1, players + 1)]
    rows = []
    for a in logins[:authors]:
        num = int(a[1:])
        for i in range(1, per_author + 1):
            spec = _MOCK.get((num, i)) or {
                "q": f"Вопрос {a}-{i}: сколько будет **{i}+{i}**?",
                "a": f"**{2 * i}**",
                "acc": "",
                "c": "Это моковый вопрос.",
            }
            row = {
                "author": a,
                "idx": i,
                "question_md": spec["q"],
                "answer_md": spec["a"],
                "accepted_md": spec.get("acc", ""),
                "comment_md": spec.get("c", ""),
                "time_sec": spec.get("time", 60),
            }
            if spec.get("image"):
                row["question_image"] = intake.save_upload(
                    settings, event_id, a, _image_bytes(spec["image"]), ".png"
                )
            if spec.get("aimage"):
                row["answer_image"] = intake.save_upload(
                    settings, event_id, a, _image_bytes(spec["aimage"]), ".png"
                )
            rows.append(row)
    return rows
