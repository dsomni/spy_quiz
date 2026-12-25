import json
from pathlib import Path

from app.loader import load_event
from app.sanitize import sanitize_html


def make(tmp: Path, questions, authors=("a",), warnings=()):
    (tmp / "assets").mkdir(exist_ok=True)
    (tmp / "questions.json").write_text(
        json.dumps(
            {
                "event": "t",
                "authors": list(authors),
                "questions": questions,
                "warnings": list(warnings),
            }
        ),
        encoding="utf-8",
    )


def q(i, **kw):
    d = {
        "id": f"a-{i}",
        "author": "a",
        "index": i,
        "question_html": "<p>Q</p>",
        "answer_html": "<p>A</p>",
    }
    d.update(kw)
    return d


def five(**kw):
    return [q(i, **kw) if i == 1 else q(i) for i in range(1, 6)]


def test_ok(tmp_path):
    make(tmp_path, five())
    r = load_event(tmp_path)
    assert r.ok and len(r.questions) == 5 and r.questions[0].time_sec == 60


def test_sanitize_strips_dangerous():
    h = sanitize_html(
        '<p onclick="x()">hi<script>alert(1)</script><b>b</b><a href="http://e">l</a></p>'
    )
    assert h == "<p>hi<b>b</b>l</p>"


def test_sanitize_img_and_span():
    assert "<img" not in sanitize_html('<img src="http://x/y.png">')
    assert "<img" not in sanitize_html('<img src="assets/../x.png">')
    assert 'src="assets/a.png"' in sanitize_html('<img src="assets/a.png" alt="z">')
    out = sanitize_html('<span style="color:#f00;font-size:99px;x:y">t</span>')
    assert out == '<span style="color:#f00">t</span>'


def test_sanitize_closes_tags():
    assert sanitize_html("<ul><li>x") == "<ul><li>x</li></ul>"


def test_missing_answer_and_time(tmp_path):
    qs = five()
    qs[0]["answer_html"] = "<p> </p>"
    qs[1]["time_sec"] = 5
    make(tmp_path, qs)
    r = load_event(tmp_path)
    probs = {e["problem"] for e in r.errors}
    assert "empty answer" in probs and any("time_sec" in p for p in probs)
    assert not r.ok


def test_author_min_count(tmp_path):
    make(tmp_path, five()[:3])
    assert any("need 5" in e["problem"] for e in load_event(tmp_path).errors)


def test_unknown_author_and_dup(tmp_path):
    qs = five()
    qs[0]["author"] = "zzz"
    qs[2]["id"] = qs[1]["id"]
    make(tmp_path, qs)
    probs = [e["problem"] for e in load_event(tmp_path).errors]
    assert "author not in authors list" in probs and "duplicate id" in probs


def test_image_checks(tmp_path):
    from PIL import Image

    make(tmp_path, five(question_image="assets/ok.png"))
    Image.new("RGB", (4, 4)).save(tmp_path / "assets" / "ok.png")
    assert load_event(tmp_path).ok
    make(tmp_path, five(question_image="assets/none.png"))
    assert any("not found" in e["problem"] for e in load_event(tmp_path).errors)
    (tmp_path / "assets" / "bad.png").write_bytes(b"nope")
    make(tmp_path, five(question_image="assets/bad.png"))
    assert any("cannot be opened" in e["problem"] for e in load_event(tmp_path).errors)
    make(tmp_path, five(question_image="../etc/passwd"))
    assert any("bad image path" in e["problem"] for e in load_event(tmp_path).errors)


def test_errors_do_not_leak_content(tmp_path):
    qs = five()
    qs[0]["answer_html"] = ""
    qs[0]["question_html"] = "<p>SECRET</p>"
    make(tmp_path, qs)
    assert "SECRET" not in json.dumps(load_event(tmp_path).errors)


def test_missing_and_broken_json(tmp_path):
    assert not load_event(tmp_path).ok
    (tmp_path / "questions.json").write_text("{bad")
    assert not load_event(tmp_path).ok
