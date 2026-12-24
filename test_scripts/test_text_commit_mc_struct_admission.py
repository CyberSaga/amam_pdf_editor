"""T16-4X S2: tagged (Office) text is editable in place; anything that replaces its text is not.

Synthetic Identity-H pages for each gate, plus the real Office fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from test_scripts.test_text_commit_mc_admission import (  # noqa: E402
    REPLACEMENT_EQUAL_ADVANCE,
    CJK_TEXT,
    _assert_prepared,
    _assert_rejected,
    _prepare,
    _prepare_with_engine,
    build_identity_h_fixture,
    install_oc_layer,
    wrap_content_in_marked_content,
)

from model.text_commit.engine import CommitStatus  # noqa: E402

NOT_PURE = "mc_wrapper_not_pure_layer"
UNRESOLVED = "mc_properties_unresolved"

INERT = [
    "/P <</MCID 0>> BDC",
    "/Span <</MCID 0/Lang (en-US)>> BDC",
    "/Artifact BMC",
    "/Artifact <</Type/Pagination>> BDC",
    "/Artifact <</Attached[/Bottom]/BBox[0 0 9 9]/Subtype/Footer/Type/Pagination>> BDC",
    "/P BMC",
]
NOT_INERT = [
    ("/P <</MCID 0/Zz7Q 1>> BDC", "struct_content"),
    ("/P <</MCID 0/E (SECRET7Q)>> BDC", "struct_content"),
    ("/P <</MCID 0/ActualText (SECRET7Q)>> BDC", "actual_text"),
    ("/P <</MCID 0/Alt (SECRET7Q)>> BDC", "alt_text"),
    ("/Artifact <</Type/Pagination/ActualText (SECRET7Q)>> BDC", "artifact"),
    ("/Artifact <</Zz7Q 1>> BDC", "artifact"),
    ("/Span <</Lang (en-US)>> BDC", "bdc_other"),
    ("/OC BMC", "bmc_bare"),
    ("/OC <</MCID 0>> BDC", "struct_content"),
]


def _properties(fixture, name: str, target: str) -> int:
    """File ``target`` (an object body) under ``/Resources /Properties /name``."""
    doc, page = fixture.doc, fixture.page
    xref = doc.get_new_xref()
    doc.update_object(xref, target)
    kind, value = doc.xref_get_key(page.xref, "Resources")
    owner = int(value.split()[0]) if kind == "xref" else page.xref
    prefix = "" if kind == "xref" else "Resources/"
    doc.xref_set_key(owner, f"{prefix}Properties", f"<</{name} {xref} 0 R>>")
    return xref


def _structure(fixture, *, element: str = "", parent: str = "", mcid: int = 0) -> tuple[int, int]:
    """Tie the page to a two-level structure tree; returns (element, parent) xrefs."""
    doc, page = fixture.doc, fixture.page
    root, upper, lower, tree = (doc.get_new_xref() for _ in range(4))
    doc.update_object(root, f"<</Type/StructTreeRoot/K {upper} 0 R/ParentTree {tree} 0 R>>")
    doc.update_object(upper, f"<</Type/StructElem/S/Sect/P {root} 0 R/K {lower} 0 R{parent}>>")
    doc.update_object(lower, f"<</Type/StructElem/S/P/P {upper} 0 R/Pg {page.xref} 0 R/K {mcid}{element}>>")
    entries = " ".join(["null"] * mcid + [f"{lower} 0 R"])
    doc.update_object(tree, f"<</Kids[<</Limits[0 9]/Nums[3 [{entries}]]>>]>>")
    doc.xref_set_key(page.xref, "StructParents", "3")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")
    return lower, upper


@pytest.mark.parametrize("wrapper", INERT)
def test_an_inert_wrapper_commits_in_place_and_survives_reopen(wrapper: str) -> None:
    fixture = build_identity_h_fixture()
    before = fixture.page.get_pixmap(dpi=96).samples
    wrap_content_in_marked_content(fixture, wrapper)
    assert fixture.page.get_pixmap(dpi=96).samples == before, "the wrapper paints nothing"
    content = fixture.content_bytes()
    engine, prepared = _prepare_with_engine(fixture)
    plan = _assert_prepared(prepared)
    assert engine.commit(plan).status is CommitStatus.COMMITTED
    splice = plan.replacement
    assert fixture.content_bytes() == content[: splice.start] + splice.replacement_bytes + content[splice.end :]
    data = fixture.doc.tobytes()
    fixture.doc.close()
    with fitz.open("pdf", data) as reopened:
        text = "".join(reopened[0].get_text().split())
        assert REPLACEMENT_EQUAL_ADVANCE in text and CJK_TEXT not in text


@pytest.mark.parametrize(("wrapper", "slug"), NOT_INERT)
def test_a_wrapper_with_any_other_key_refuses_without_naming_it(wrapper: str, slug: str) -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, wrapper)
    rejection = _assert_rejected(_prepare(fixture), NOT_PURE, slug)
    assert "7Q" not in rejection.detail
    fixture.doc.close()


def test_struct_content_inside_layer_and_artifact_wrappers_is_admitted_and_one_bad_wrapper_refuses() -> None:
    fixture = build_identity_h_fixture()
    install_oc_layer(fixture, name="Lyr7Q", label="A7Q", on=True)
    wrap_content_in_marked_content(fixture, "/P <</MCID 0>> BDC")
    wrap_content_in_marked_content(fixture, "/Artifact <</Type/Layout>> BDC")
    wrap_content_in_marked_content(fixture, "/OC /Lyr7Q BDC")
    _assert_prepared(_prepare(fixture))
    wrap_content_in_marked_content(fixture, "/Span <</ActualText (x)>> BDC")
    _assert_rejected(_prepare(fixture), NOT_PURE, "actual_text")
    fixture.doc.close()


def test_a_named_property_list_is_judged_by_its_target() -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, "/P /Pr7Q BDC")
    _assert_rejected(_prepare(fixture), UNRESOLVED, "")
    xref = _properties(fixture, "Pr7Q", "<</MCID 0/Lang (en)>>")
    engine, prepared = _prepare_with_engine(fixture)
    plan = _assert_prepared(prepared)
    fixture.doc.xref_set_key(xref, "ActualText", "(SECRET7Q)")
    outcome = engine.commit(plan)
    assert outcome.status is CommitStatus.STALE_PLAN, outcome
    _assert_rejected(_prepare(fixture), NOT_PURE, "actual_text")
    fixture.doc.update_object(xref, "[1 2]")
    _assert_rejected(_prepare(fixture), UNRESOLVED, "")
    fixture.doc.close()


@pytest.mark.parametrize("key", ["ActualText", "Alt", "E"])
@pytest.mark.parametrize("where", ["element", "parent"])
def test_replacement_text_on_the_structure_element_refuses(key: str, where: str) -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, "/P <</MCID 2>> BDC")
    _structure(fixture, mcid=2, **{where: f"/{key} (SECRET7Q)"})
    rejection = _assert_rejected(_prepare(fixture), NOT_PURE, "structure_text_override")
    assert "7Q" not in rejection.detail
    fixture.doc.close()


def test_the_structure_override_is_read_for_the_target_id_and_goes_stale() -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, "/P <</MCID 2>> BDC")
    lower, _upper = _structure(fixture, mcid=2)
    engine, prepared = _prepare_with_engine(fixture)
    plan = _assert_prepared(prepared)
    before = fixture.content_bytes()
    fixture.doc.xref_set_key(lower, "ActualText", "(late)")
    outcome = engine.commit(plan)
    assert outcome.status is CommitStatus.STALE_PLAN, outcome
    assert fixture.content_bytes() == before
    fixture.doc.close()


def test_an_override_on_another_id_does_not_refuse() -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, "/P <</MCID 0>> BDC")
    _structure(fixture, mcid=2, element="/ActualText (elsewhere)")
    _assert_prepared(_prepare(fixture))
    fixture.doc.close()


@pytest.mark.parametrize("tree", ["[1 2]", "<</Nums[3]>>", "<</Kids[<<>>]>>", "<</Nums[3 [<</S/P>>]]>>"])
def test_a_structure_tree_that_cannot_be_read_refuses(tree: str) -> None:
    fixture = build_identity_h_fixture()
    wrap_content_in_marked_content(fixture, "/P <</MCID 0>> BDC")
    _structure(fixture)
    doc = fixture.doc
    root = int(doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[1].split()[0])
    doc.update_object(int(doc.xref_get_key(root, "ParentTree")[1].split()[0]), tree)
    _assert_rejected(_prepare(fixture), NOT_PURE, "structure_text_override")
    doc.close()
