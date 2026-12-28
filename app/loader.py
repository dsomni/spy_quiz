import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .sanitize import safe_asset_path, sanitize_html, text_of

LOGIN_RE = re.compile(r"^[a-z0-9_.\-]+$")
DEFAULT_TIME, MIN_TIME, MAX_TIME = 60, 15, 300
MAX_IMAGE_BYTES = 5 * 1024 * 1024
HTML_FIELDS = ("question_html", "answer_html", "accepted_html", "comment_html")
IMAGE_FIELDS = ("question_image", "answer_image")


@dataclass
class Question:
    id: str
    author: str
    index: int
    question_html: str
    answer_html: str
    accepted_html: str = ""
    comment_html: str = ""
    question_image: str | None = None
    answer_image: str | None = None
    time_sec: int = DEFAULT_TIME
    round: int = 0  # заполняется в service.build_rounds (сквозная нумерация и позиция в раунде)
    pos: int = 0
    num: int = 0


@dataclass
class LoadResult:
    event: str = ""
    authors: list[str] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _err(res, qid, problem):
    res.errors.append({"id": qid, "problem": problem})


def _check_image(root: Path, rel: str):
    if not safe_asset_path(rel):
        return "недопустимый путь к картинке"
    p = root / rel
    if not p.is_file():
        return "картинка не найдена"
    if p.stat().st_size > MAX_IMAGE_BYTES:
        return "картинка слишком большая"
    try:
        from PIL import Image

        with Image.open(p) as im:
            im.verify()
    except Exception:
        return "картинка не открывается"
    return None


def load_event(root: str | Path) -> LoadResult:
    root = Path(root)
    res = LoadResult()
    path = root / "questions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _err(res, None, "файл questions.json не найден")
        return res
    except json.JSONDecodeError as e:
        _err(res, None, f"неверный JSON: строка {e.lineno}")
        return res
    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        _err(res, None, "нет списка questions")
        return res

    res.event = str(data.get("event", ""))
    authors = data.get("authors", [])
    for a in authors:
        if not isinstance(a, str) or not LOGIN_RE.match(a):
            _err(res, None, f"недопустимый логин автора: {a!r}")
    res.authors = [a for a in authors if isinstance(a, str)]
    for w in data.get("warnings", []):
        res.warnings.append(
            {"source": "file", **(w if isinstance(w, dict) else {"problem": str(w)})}
        )

    seen_ids, per_author, indices = set(), {}, {}
    for raw in data["questions"]:
        qid = raw.get("id") if isinstance(raw, dict) else None
        if not isinstance(raw, dict) or not isinstance(qid, str) or not qid:
            _err(res, qid, "вопрос без id")
            continue
        if qid in seen_ids:
            _err(res, qid, "повторяющийся id")
            continue
        seen_ids.add(qid)
        bad = False
        author = raw.get("author")
        if author not in res.authors:
            _err(res, qid, "автора нет в списке authors")
            bad = True
        idx = raw.get("index")
        if not isinstance(idx, int) or idx < 1:
            _err(res, qid, "неверный index")
            bad = True
        elif (author, idx) in indices:
            _err(res, qid, "повторяющийся index у автора")
            bad = True
        else:
            indices[(author, idx)] = qid

        clean = {f: sanitize_html(raw.get(f) or "") for f in HTML_FIELDS}
        if (
            not text_of(clean["question_html"])
            and "<img" not in clean["question_html"]
            and not raw.get("question_image")
        ):
            _err(res, qid, "пустой вопрос")
            bad = True
        if not text_of(clean["answer_html"]):
            _err(res, qid, "пустой ответ")
            bad = True
        for f in IMAGE_FIELDS:
            rel = raw.get(f)
            if rel:
                p = _check_image(root, rel)
                if p:
                    _err(res, qid, f"{f}: {p}")
                    bad = True
        t = raw.get("time_sec")
        if t is None:
            t = DEFAULT_TIME
        elif not isinstance(t, int) or isinstance(t, bool) or not MIN_TIME <= t <= MAX_TIME:
            _err(res, qid, f"time_sec должен быть целым числом {MIN_TIME}–{MAX_TIME}")
            bad = True
        if bad:
            continue
        per_author[author] = per_author.get(author, 0) + 1
        res.questions.append(
            Question(
                id=qid,
                author=author,
                index=idx,
                question_html=clean["question_html"],
                answer_html=clean["answer_html"],
                accepted_html=clean["accepted_html"],
                comment_html=clean["comment_html"],
                question_image=raw.get("question_image") or None,
                answer_image=raw.get("answer_image") or None,
                time_sec=t,
            )
        )

    if not res.questions:
        _err(res, None, "нет ни одного валидного вопроса")
    for a in res.authors:
        if per_author.get(a, 0) < 1:
            _err(res, None, f"author {a}: нет ни одного валидного вопроса")
    return res
