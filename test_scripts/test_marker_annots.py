"""Lane A5: a click on a page with many annotations finds this app's markers without loading the others."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.pdf_object_ops import _TEXTBOX_OBJECT_SUBJECT, _marker_annots  # noqa: E402


def _page(subjects: list[str | None]) -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page()
    for k, subject in enumerate(subjects):
        annot = page.add_rect_annot(fitz.Rect(10 + k, 10, 30 + k, 30))
        annot.set_info(content=str(k), subject=subject)
        annot.update()
    return fitz.open("pdf", doc.tobytes())


def _all_of_ours(page: fitz.Page, prefix: str) -> list[int]:
    return [a.xref for a in page.annots() if (a.info.get("subject") or "").startswith(prefix)]


SUBJECTS = [None, "pdf_editor_rect_object", "Rectangle", _TEXTBOX_OBJECT_SUBJECT, "", "x pdf_editor_", "\u7dda\u6bb5"]


@pytest.mark.parametrize("prefix", ["pdf_editor_", _TEXTBOX_OBJECT_SUBJECT])
def test_the_same_markers_as_a_full_listing_in_the_same_order(prefix: str) -> None:
    with _page(SUBJECTS) as doc:
        page = doc[0]
        assert [a.xref for a in _marker_annots(page, prefix)] == _all_of_ours(page, prefix) != []


@pytest.mark.parametrize("raw", ["<FEFF007000640066005F0065006400690074006F0072005F0078>", "(pdf\\137editor_x)"])
def test_another_spelling_of_the_same_subject_is_found(raw: str) -> None:
    with _page(["other"]) as doc:
        page = doc[0]
        doc.xref_set_key(page.annot_xrefs()[0][0], "Subj", raw)
        assert len(_marker_annots(page)) == 1 == len(_all_of_ours(page, "pdf_editor_"))


def test_a_subject_behind_a_reference_stays_a_candidate() -> None:
    with _page(["other"]) as doc:
        page = doc[0]
        xref = doc.get_new_xref()
        doc.update_object(xref, "(pdf_editor_x)")
        doc.xref_set_key(page.annot_xrefs()[0][0], "Subj", f"{xref} 0 R")
        assert len(_marker_annots(page)) == 1


def test_foreign_annotations_are_never_loaded(monkeypatch) -> None:
    with _page(["note"] * 50 + ["pdf_editor_rect_object"]) as doc:
        page, loaded = doc[0], []
        real = fitz.Page.load_annot
        monkeypatch.setattr(fitz.Page, "load_annot", lambda self, ident: loaded.append(ident) or real(self, ident))
        assert len(_marker_annots(page)) == 1
        assert len(loaded) == 1
