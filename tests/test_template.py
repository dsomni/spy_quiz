"""template.pptx должен содержать фигуры с именами полей (docs/TEMPLATE.md)."""

from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")

ROOT = Path(__file__).resolve().parent.parent
FIELDS = {"question", "question_image", "answer", "accepted", "comment", "answer_image", "time"}


def test_template_has_named_fields():
    prs = pptx.Presentation(str(ROOT / "template.pptx"))
    assert len(prs.slides) == 2
    names = {s.name for s in prs.slides[1].shapes}
    assert names >= FIELDS
    assert all(f"label_{f}" in names for f in FIELDS)
    assert not any(n.startswith("question_") and n not in FIELDS for n in names)
    texts = {s.name: s.text_frame.text for s in prs.slides[1].shapes if s.has_text_frame}
    assert texts["answer"].strip() and texts["time"].strip().isdigit()
    title_text = "\n".join(s.text_frame.text for s in prs.slides[0].shapes if s.has_text_frame)
    assert "<login>.pptx" in title_text and "15" in title_text and "300" in title_text
