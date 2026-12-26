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

from .sanitize import sanitize_html
from .service import EventData, clean_image_bytes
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

    @staticmethod
    def _is_active(p: dict) -> bool:
        return p.get("status", "active") == "active"

    def names(self) -> list[str]:
        return [self.teams.get(1) or "Команда 1", self.teams.get(2) or "Команда 2"]

    def rows(self) -> list[dict]:
        """Активные игроки (pending не попадают: их ещё не подтвердил ведущий)."""
        players = [p for p in self.players if self._is_active(p)]
        if not players:
            return [{"login": a, "team": None, "captain": False} for a in self.authors]
        rows = []
        for p in players:
            team = p.get("team")
            captain = p.get("is_captain", p.get("captain"))
            rows.append(
                {
                    "login": p["login"],
                    "team": int(team) if team in (1, 2, "1", "2") else None,
                    "captain": bool(captain),
                }
            )
        return rows


_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}


def _data_uri(path: Path) -> str:
    """Картинка как data: URI — с той же очисткой метаданных, что у публичных копий (без EXIF)."""
    data, ext = clean_image_bytes(path)
    return f"data:{_MIME.get(ext, 'application/octet-stream')};base64," + base64.b64encode(
        data
    ).decode("ascii")


def _html_with_images(html: str, image_dir: Path, urls: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        url = urls.get(m.group(1))
        return f'src="{url}"' if url else ""

    return _IMG_SRC.sub(repl, sanitize_html(html))


def _question(q, image_dir: Path, urls: dict[str, str]) -> dict:
    return {
        "key": f"q{q.num}",
        "num": q.num,
        "round": q.round,
        "time_sec": q.time_sec,
        "question_html": _html_with_images(q.question_html, image_dir, urls),
        "question_image": urls.get(q.question_image or "", ""),
        "answer_html": _html_with_images(q.answer_html, image_dir, urls),
        "accepted_html": _html_with_images(q.accepted_html, image_dir, urls),
        "comment_html": _html_with_images(q.comment_html, image_dir, urls),
        "answer_image": urls.get(q.answer_image or "", ""),
    }


def public_data(event: dict, data: EventData, rules: str, events_dir: Path, roster: Roster) -> dict:
    image_dir = Path(events_dir) / event["id"]
    urls: dict[str, str] = {}
    for q in data.questions:
        for rel in (q.question_image, q.answer_image):
            if rel and (image_dir / rel).is_file():
                urls[rel] = _data_uri(image_dir / rel)
    rounds = []
    for rnd in data.rounds:
        rounds.append([_question(q, image_dir, urls) for q in rnd])
    return {
        "event": {"id": event["id"], "name": event["name"]},
        "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),  # когда собран комплект
        "rules_html": md_to_html(rules),
        "team_names": roster.names(),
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
) -> Path:
    tpl = (TPL_DIR / "fallback.html").read_text(encoding="utf-8")
    css = (TPL_DIR / "fallback.css").read_text(encoding="utf-8")
    scripts = "\n".join(
        f"<script>\n{(TPL_DIR / name).read_text(encoding='utf-8')}\n</script>"
        for name in ("scoring.js", "engine.js", "views_tv.js", "views_host.js")
    )
    pub = public_data(event, data, rules, events_dir, roster)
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


def public_view_of(path: Path) -> tuple[dict, dict]:
    """(#pub, #sec) из собранного файла — для тестов."""
    text = Path(path).read_text(encoding="utf-8")
    pub_m = re.search(r'<script id="pub" type="application/json">(.*?)</script>', text, re.S)
    sec_m = re.search(r'<script id="sec" type="application/json">(.*?)</script>', text, re.S)
    assert pub_m is not None and sec_m is not None, "в файле нет блоков #pub/#sec"
    pub = json.loads(pub_m.group(1))
    sec = json.loads(base64.b64decode(sec_m.group(1).strip()).decode("utf-8"))
    return pub, sec
