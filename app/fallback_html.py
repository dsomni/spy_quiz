"""Резервный комплект — один самодостаточный HTML-файл events/<id>/fallback/<id>_game.html.

Экран ТВ, пульт ведущего и подсчёт очков без сети и сервера (дополнение к ТЗ v3).
Всё внутри файла: CSS, JS (scoring/engine/views), данные. Картинки — data: URI.

Данные: публичный блок #pub (вопросы с непрозрачными ключами q1, q2…) и секретный #sec (base64 JSON
«ключ → логин автора»). Логины авторов есть только там (и в ростере, где это игроки), поэтому
файл нельзя раздавать игрокам.
"""

import base64
import html
import json
import re
from datetime import datetime
from pathlib import Path

from .service import EventData, html_with_images, image_data_uri
from .textutil import md_to_html

TPL_DIR = Path(__file__).with_name("fallback_tpl")
SIZE_WARN = 25 * 1024 * 1024  # предупреждаем, если файл больше 25 МБ
_IMG_SRC = re.compile(r'src="(assets/[^"]+)"')


class Roster:
    """Игроки и команды на момент генерации.

    players — строки БД (login, team, is_captain) или уже нормализованные (login, team, captain);
    если игроков нет — в ростер попадают авторы (без команд), состав дополняют на пульте.
    """

    def __init__(self, players: list[dict], teams: dict, authors: list[str]):
        self.players = players
        self.teams = teams or {}
        self.authors = authors

    @classmethod
    def from_db(cls, db, event_id: str, data: EventData) -> "Roster":
        players = db.list_players(event_id) if db is not None else []
        teams = db.list_teams(event_id) if db is not None else {}
        return cls(players, teams, list(data.authors))

    def names(self) -> list[str]:
        return [self.teams.get(1) or "Команда 1", self.teams.get(2) or "Команда 2"]

    def rows(self) -> list[dict]:
        """Все игроки."""
        players = list(self.players)
        if not players:
            return [{"login": a, "team": None, "captain": False} for a in self.authors]
        return [
            {
                "login": p["login"],
                "team": int(p["team"]) if p.get("team") is not None else None,
                "captain": bool(p.get("is_captain")),
            }
            for p in players
        ]


def _image_url(rel: str | None, urls: dict[str, str]) -> str:
    """Картинка вопроса: готовый адрес (data:/http) — как есть, иначе публичный адрес из map."""
    if not rel:
        return ""
    if rel.startswith(("data:", "http://", "https://", "/")):
        return rel
    return urls.get(rel, "")


def _question(q, urls: dict[str, str]) -> dict:
    return {
        "key": f"q{q.num}",
        "num": q.num,
        "round": q.round,
        "time_sec": q.time_sec,
        "question_html": html_with_images(q.question_html, urls),
        "question_image": _image_url(q.question_image, urls),
        "answer_html": html_with_images(q.answer_html, urls),
        "accepted_html": html_with_images(q.accepted_html, urls),
        "comment_html": html_with_images(q.comment_html, urls),
        "answer_image": _image_url(q.answer_image, urls),
    }


def public_data(
    event: dict,
    data: EventData,
    rules: str,
    events_dir: Path,
    roster: Roster,
    draft: dict | None = None,
    preview: bool = False,
) -> dict:
    image_dir = Path(events_dir) / event["id"]
    urls: dict[str, str] = {}
    for q in data.questions:
        for rel in (q.question_image, q.answer_image):
            if rel and (image_dir / rel).is_file():
                urls[rel] = image_data_uri(image_dir / rel)
    rounds = []
    for rnd in data.rounds:
        rounds.append([_question(q, urls) for q in rnd])
    return {
        "event": {"id": event["id"], "name": event["name"]},
        "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),  # когда собран комплект
        "rules_html": md_to_html(rules),
        "team_names": roster.names(),
        "draft": draft,  # None — чистовой комплект; иначе метаданные черновика для плашки
        "preview": preview,  # тестовый комплект: скремблированные тексты, отдельный ключ хранилища
        "roster": roster.rows(),
        "rounds": rounds,
    }


def secret_data(data: EventData) -> dict:
    return {"authors": {f"q{q.num}": q.author for q in data.questions}}


def _json_for_script(obj) -> str:
    """JSON внутри <script type=application/json>: без «</script>» и без «<!--»."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def build(
    path: Path,
    event: dict,
    data: EventData,
    rules: str,
    events_dir: Path,
    roster: Roster,
    draft: dict | None = None,
    preview: bool = False,
) -> Path:
    tpl = (TPL_DIR / "fallback.html").read_text(encoding="utf-8")
    css = (TPL_DIR / "fallback.css").read_text(encoding="utf-8")
    script_paths = [
        TPL_DIR / "scoring.js",
        Path(__file__).with_name("static") / "common.js",
        TPL_DIR / "engine.js",
        TPL_DIR / "views_tv.js",
        TPL_DIR / "views_host.js",
    ]
    scripts = "\n".join(
        f"<script>\n{path.read_text(encoding='utf-8')}\n</script>" for path in script_paths
    )
    pub = public_data(event, data, rules, events_dir, roster, draft, preview)
    sec = base64.b64encode(
        json.dumps(secret_data(data), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    for token, value in (
        ("__EVENT_NAME__", html.escape(event["name"])),
        ("/*__CSS__*/", css),
        ("/*__SCRIPTS__*/", scripts),
        ("/*__PUB__*/", _json_for_script(pub)),
        ("/*__SEC__*/", sec),
    ):
        tpl = tpl.replace(token, value)
    assert "/*__" not in tpl and "__EVENT_NAME__" not in tpl, "незаполненный плейсхолдер"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tpl, encoding="utf-8")
    size = path.stat().st_size
    if size > SIZE_WARN:
        print(f"Предупреждение: резервный HTML {path.name} занимает {size / 1e6:.1f} МБ (> 25 МБ)")
    return path
