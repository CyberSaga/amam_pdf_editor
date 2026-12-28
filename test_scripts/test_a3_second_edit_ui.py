"""The owner's case through the real window: edit one line, then edit it again.

Owner (TODOS 2026-11-04): asking the user to undo the first edit before making
a second one is not acceptable.  Every step here is a real click, real keys and
the Apply button on ``artofwar.pdf`` page 5.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import fitz
import pytest

pytest.importorskip("PySide6")

import test_text_commit_ui_real_corpus as ui  # noqa: E402

from model.text_commit.engine import CommitStatus  # noqa: E402

ARTOFWAR = Path(__file__).resolve().parents[1] / "test_files" / "mozilla-pdf" / "artofwar.pdf"
PAGE = 4
GAP_LINE = ARTOFWAR.with_name("issue7544.pdf")  # every word space is a kern gap
TEXTS = (
    "The Puppet Press  www.puppetpress.com",
    "The Puppet www.puppetpress.com",
    "The Puppet www.puppetpress.com123",
    "The Puppet www.puppetpress.co",
)


def _line(doc: fitz.Document, text: str) -> tuple[fitz.Rect, str, float, tuple[float, float]]:
    """(rect of one middle glyph, face, size, origin) of the show reading ``text``."""
    for block in doc[PAGE].get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                read = "".join(char["c"] for char in span["chars"])
                if read.strip() == text:
                    return (
                        fitz.Rect(span["chars"][5]["bbox"]),
                        span["font"],
                        span["size"],
                        tuple(span["chars"][0]["origin"]),
                    )
    raise AssertionError(f"{text!r} is not one span on the page")


@pytest.mark.skipif(not ARTOFWAR.exists(), reason="local corpus file absent")
def test_ui_the_same_line_is_edited_three_times_without_undo(tmp_path: Path, monkeypatch) -> None:
    work = tmp_path / "work.pdf"
    shutil.copyfile(ARTOFWAR, work)
    app = ui._App(monkeypatch, work)
    try:
        app.goto_page(PAGE)
        with app.snapshot() as snap:
            _, face, size, origin = _line(snap, TEXTS[0])
        streams = []
        for old, new in zip(TEXTS, TEXTS[1:], strict=False):
            with app.snapshot() as snap:
                streams.append(ui._page_streams(snap, PAGE))
                click = _line(snap, old)[0]
            app.ensure_edit_text_run_mode()
            editor = app.click_glyph(PAGE, click)
            assert editor is not None and editor.toPlainText() == old
            done = len(app.live_commits())
            app.type_replacing_all(editor, new)
            token, reason = app.wait_preview(editor)
            assert token is not None, f"{old!r} -> {new!r}: {reason}"
            app.click_apply()
            commits = app.live_commits()[done:]
            assert len(commits) == 1
            _, prepared, outcome, _ = commits[0]
            assert prepared.token == token
            assert outcome.status is CommitStatus.COMMITTED, outcome
            assert outcome.fallback_chain == (), outcome
            with app.snapshot() as snap:
                assert _line(snap, new)[1:] == (face, size, origin)
        assert app.rec.modals == []
        for expected in reversed(streams):
            app.trigger("_action_undo")
            with app.snapshot() as snap:
                assert ui._page_streams(snap, PAGE) == expected
    finally:
        app.close()


def _words(doc: fitz.Document) -> list[tuple]:
    return [(w[4], round(w[0], 2), round(w[3], 2)) for w in doc[0].get_text("words")]


@pytest.mark.skipif(not GAP_LINE.exists(), reason="local corpus file absent")
@pytest.mark.parametrize("clicked", [0, 2])
def test_ui_a_line_whose_spaces_are_kern_gaps_is_edited_as_one_line(
    tmp_path: Path, monkeypatch, clicked: int
) -> None:
    """A click on any word opens the line as the page shows it, spaces included."""
    work = tmp_path / "work.pdf"
    shutil.copyfile(GAP_LINE, work)
    app = ui._App(monkeypatch, work)
    try:
        app.goto_page(0)
        with app.snapshot() as snap:
            before, stream = _words(snap), ui._page_streams(snap, 0)
            word = fitz.Rect(snap[0].get_text("words")[clicked][:4])
        assert [w[0] for w in before] == ["Testing", "PDF", "Conversion"]
        app.ensure_edit_text_run_mode()
        middle = fitz.Rect(word.x0 + word.width * 0.4, word.y0, word.x0 + word.width * 0.6, word.y1)
        editor = app.click_glyph(0, middle)
        assert editor is not None and editor.toPlainText() == "Testing PDF Conversion"
        app.type_replacing_all(editor, "Testing PDFs Conversion")
        token, reason = app.wait_preview(editor)
        assert token is not None, reason
        app.click_apply()
        commits = app.live_commits()
        assert len(commits) == 1
        _, prepared, outcome, _ = commits[0]
        assert prepared.token == token and prepared.binding.gaps
        assert outcome.status is CommitStatus.COMMITTED and outcome.fallback_chain == (), outcome
        assert app.rec.modals == []
        with app.snapshot() as snap:
            after = _words(snap)
        assert [w[0] for w in after] == ["Testing", "PDFs", "Conversion"]
        assert after[0] == before[0] and after[1][1:] == before[1][1:]
        assert after[2][1] > before[2][1], "the next word makes room"
        app.trigger("_action_undo")
        with app.snapshot() as snap:
            assert ui._page_streams(snap, 0) == stream and _words(snap) == before
    finally:
        app.close()
