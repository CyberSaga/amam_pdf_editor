"""Who owns the text of a tagged page, and pages Tier 2R does not touch."""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "test_scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import a2_paragraph_fixtures as fx  # noqa: E402
from a2_retypeset_harness import bind, targets  # noqa: E402

from model.text_commit import page_pass  # noqa: E402
from model.text_commit.fonts import DocumentFontRegistry  # noqa: E402
from model.text_commit.paragraph_source import BindRefusal, bind_paragraph  # noqa: E402
from model.text_commit.struct_owners import (  # noqa: E402
    closure_digest,
    owner_chains,
    paragraph_owner,
)


def _element(doc: fitz.Document, mcid: int) -> int:
    return next(
        x for x in range(1, doc.xref_length())
        if doc.xref_get_key(x, "S")[1] != "null" and doc.xref_get_key(x, "K")[1] == f"[{mcid}]"
    )


def _root(doc: fitz.Document) -> int:
    return int(doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[1].split()[0])


def _digest(doc: fitz.Document) -> str:
    return closure_digest(owner_chains(doc, doc[0]))


def test_every_sequence_leads_to_its_paragraph() -> None:
    with fx.build(fx.list_page()) as doc:
        chains = owner_chains(doc, doc[0])
        assert set(chains) == set(range(len(chains))) and len(chains) > 4
        for mcid, chain in chains.items():
            assert [node.kind for node in chain] == ["P", "Document"]
            assert paragraph_owner(chain) == _element(doc, mcid)


def test_a_private_name_means_what_the_role_map_says() -> None:
    with fx.build(fx.list_page()) as doc:
        element = _element(doc, 2)
        doc.xref_set_key(element, "S", "/Beschriftung")
        assert paragraph_owner(owner_chains(doc, doc[0])[2]) is None
        doc.xref_set_key(_root(doc), "RoleMap", "<</Beschriftung/Mine/Mine/LI/Loop/Loop>>")
        chain = owner_chains(doc, doc[0])[2]
        assert (chain[0].kind, paragraph_owner(chain)) == ("LI", element)


@pytest.mark.parametrize("damage", ["no_tree", "no_key", "no_parents", "cycle"])
def test_a_damaged_tree_ends_the_walk(damage: str) -> None:
    with fx.build(fx.list_page()) as doc:
        if damage == "no_tree":
            doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", "null")
        elif damage == "no_key":
            doc.xref_set_key(doc[0].xref, "StructParents", "77")
        elif damage == "no_parents":
            doc.xref_set_key(_root(doc), "ParentTree", "null")
        else:
            element = _element(doc, 2)
            doc.xref_set_key(element, "P", f"{element} 0 R")
            assert [n.xref for n in owner_chains(doc, doc[0])[2]] == [element]
            return
        assert owner_chains(doc, doc[0]) == {}


def test_the_digest_follows_meaning_not_object_numbers() -> None:
    with fx.build(fx.list_page()) as doc:
        before = _digest(doc)
        with fitz.open("pdf", doc.tobytes(garbage=3)) as saved:
            assert _digest(saved) == before
        top = int(doc.xref_get_key(_root(doc), "K")[1].split()[0])
        kids = doc.xref_get_key(top, "K")[1].strip("[]").replace(" 0 R", "").split()
        doc.xref_set_key(top, "K", "[" + " ".join(f"{k} 0 R" for k in reversed(kids)) + "]")
        assert _digest(doc) != before
        doc.xref_set_key(top, "K", "[" + " ".join(f"{k} 0 R" for k in kids) + "]")
        assert _digest(doc) == before
        doc.xref_set_key(_element(doc, 3), "Lang", "(en)")
        assert _digest(doc) != before


@pytest.mark.parametrize("kind", ["Link", "Note", "Reference"])
def test_text_tied_to_something_else_is_not_reset(kind: str) -> None:
    with fx.build(fx.list_page()) as doc:
        bind(doc, "1.")
        doc.xref_set_key(_element(doc, 3), "S", f"/{kind}")
        with pytest.raises(BindRefusal) as caught:
            bind(doc, "1.")
    assert caught.value.reason == "linked_owner"


@pytest.mark.parametrize("char", ["한", "\u1112"])
def test_korean_is_refused(char: str) -> None:
    with fx.build(fx.list_page()) as doc:
        analysis, source = bind(doc, "1.")
        target = replace(source.target, text=source.target.text + char)
        with pytest.raises(BindRefusal) as caught:
            bind_paragraph(doc, doc[0], analysis, target)
    assert caught.value.reason == "hangul"


def test_a_page_that_cannot_be_read_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("cannot find object")

    with fx.build(fx.list_page()) as doc:
        target = next(t for t in targets(doc) if t.text.startswith("1."))
        monkeypatch.setattr(page_pass, "read_page_streams", broken)
        analysis = page_pass.build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
        assert analysis.refusal == "page_unreadable" and not analysis.glyphs
        with pytest.raises(BindRefusal) as caught:
            bind_paragraph(doc, doc[0], analysis, target)
    assert caught.value.reason == "page_unreadable"
