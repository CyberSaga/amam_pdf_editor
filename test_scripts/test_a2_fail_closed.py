"""Tier 2R fails closed.

A fault after the stream was written leaves no patched stream behind, a
structure tree that cannot be read is not "nobody owns this text", and a
property list is read as the list it is, in the stream or under its name.
A refusal changes nothing in the document.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import fitz
import pytest

from model import paragraph_grouping as grouping
from model.edit_commands import EditTextResult
from model.page_content_text import content_text
from model.paragraph_evidence import page_evidence
from model.pdf_model import PDFModel
from model.text_block import extract_page_entry
from model.text_commit import donor_fonts, page_pass, system_faces, tier2r
from model.text_commit.cid_fonts import PdfRef
from model.text_commit.dto import CommitOutcome, StreamReplacement, TextCommitSettings
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.inspect import page_fingerprint
from model.text_commit.page_pass import MarkedContent, build_page_pass
from model.text_commit.paragraph_source import BindRefusal
from model.text_commit.patch import PatchSet, apply_patchset
from model.text_commit.struct_owners import StructureUnreadable, owner_chains
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.a2_paragraph_fixtures import struct_element
from test_scripts.a2_retypeset_harness import (
    _command,
    _hit,
    _objects,
    _open,
    _streams,
    bind,
    edit,
    targets,
)

ITEM = "1. " + "".join(fx.ITEM_1)
WANTED = ITEM.replace("設計送審", "設計檢查送審")
TYPED = "測"  # in the face, on no page of the fixture
PAGE_TEXTS = ["六、決議事項", ITEM, "2. " + "".join(fx.ITEM_2), "七、說明"]
#: More tokens than the bounded parser reads from one object.
BULK = "[" + "null " * 60000 + "]"


class _Abort(BaseException):
    """Anything at all that is no ``Exception``, without ending the test run."""


@pytest.fixture
def opened(tmp_path):
    models: list[PDFModel] = []

    def _make(**kwargs) -> PDFModel:
        models.append(_open(tmp_path, **kwargs))
        models[-1].set_text_target_mode("paragraph")
        return models[-1]

    yield _make
    for model in models:
        model.close()


@pytest.fixture
def fonts_dir(tmp_path, monkeypatch) -> Path:
    """The only place fonts are installed in; empty until a test fills it."""
    place = tmp_path / "fonts"
    place.mkdir()
    monkeypatch.setattr(system_faces, "font_directories", lambda: [place])
    monkeypatch.setattr(system_faces, "_index", None)
    monkeypatch.setattr(system_faces, "_proven", {})
    return place


def _everything(doc: fitz.Document) -> list[tuple[str, bytes | None]]:
    """Every object of the document as it is stored."""
    return [
        (doc.xref_object(x), doc.xref_stream_raw(x) if doc.xref_is_stream(x) else None)
        for x in range(1, doc.xref_length())
    ]


def _page_streams(doc: fitz.Document) -> list[bytes]:
    return [doc.xref_stream(x) for x in doc[0].get_contents()]


def _snapshot(doc: fitz.Document) -> Callable[[], fitz.Document]:
    return lambda: fitz.open("pdf", doc.tobytes())


def _reopened(doc: fitz.Document) -> fitz.Document:
    data = doc.tobytes()
    doc.close()
    return fitz.open("pdf", data)


def _item(doc: fitz.Document):
    return next(t for t in targets(doc) if t.text.startswith("1."))


def _reason(doc: fitz.Document) -> str:
    try:
        bind(doc, "1.")
    except BindRefusal as refusal:
        return refusal.reason
    return "bound"


def _root(doc: fitz.Document) -> int:
    return int(doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[1].split()[0])


# ==================================================== a fault after the write


def _fault_after_the_write(
    monkeypatch: pytest.MonkeyPatch, doc: fitz.Document, error: type[BaseException]
) -> list[list[str]]:
    """``settle`` raises ``error`` once: on ``doc``, as soon as its page stream
    is a patched one.  Gives the page's fonts at that moment."""
    before = _page_streams(doc)
    real = donor_fonts.settle
    seen: list[list[str]] = []

    def settle(page: fitz.Page) -> None:
        if page.parent is doc and not seen and _page_streams(doc) != before:
            seen.append(sorted(f[4] for f in doc.get_page_fonts(0)))
            raise error("probe")
        real(page)

    monkeypatch.setattr(donor_fonts, "settle", settle)
    return seen


def test_without_a_fault_the_edit_commits() -> None:
    """The control: the faults below land on a commit that would have been made."""
    with fx.build(fx.list_page()) as doc:
        before = _page_streams(doc)
        answer = tier2r.commit(doc, doc[0], _item(doc), WANTED, snapshot=_snapshot(doc))
        assert isinstance(answer, CommitOutcome)
        assert _page_streams(doc) != before


@pytest.mark.parametrize("error", [RuntimeError, MemoryError, _Abort])
def test_a_fault_after_the_write_leaves_no_patched_stream(
    monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    with fx.build(fx.list_page()) as doc:
        target = _item(doc)
        doc.tobytes()
        before = _everything(doc)
        seen = _fault_after_the_write(monkeypatch, doc, error)
        with pytest.raises(error):
            tier2r.commit(doc, doc[0], target, WANTED, snapshot=_snapshot(doc))
        assert len(seen) == 1  # the fault came after the stream was written
        assert _everything(doc) == before


def test_the_model_does_not_roll_this_fault_back_and_need_not(
    opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``edit_text`` takes no snapshot back for a ``RuntimeError`` raised
    before its own rewrite began: what Tier 2R wrote, Tier 2R takes back."""
    model = opened()
    before = _objects(model)
    command = _command(model, WANTED)
    seen = _fault_after_the_write(monkeypatch, model.doc, RuntimeError)
    with pytest.raises(RuntimeError):
        command.execute()
    assert len(seen) == 1
    assert _objects(model) == before


def test_a_fault_after_the_write_also_takes_the_font_out_again(
    fonts_dir: Path, opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened(settings=TextCommitSettings(preview="plan", paragraph_grouping=True))
    doc = model.doc
    wanted = _hit(model)[1].text.replace("設計送審", f"設計{TYPED}送審")

    def state() -> tuple[list[bytes], str, list[str]]:
        return (
            _streams(model),
            donor_fonts.page_text(doc, doc[0]),
            sorted(f[4] for f in doc.get_page_fonts(0)),
        )

    before = state()
    command = _command(model, wanted)
    seen = _fault_after_the_write(monkeypatch, doc, RuntimeError)
    with pytest.raises(RuntimeError):
        command.execute()
    assert len(seen) == 1 and "FD0" in seen[0]  # the page held the added font
    assert state() == before and "FD0" not in before[2]


def _failing_write(
    monkeypatch: pytest.MonkeyPatch,
    doc: fitz.Document,
    error: type[BaseException],
    *,
    at: int,
    lands: bool,
) -> list[int]:
    """The ``at``-th stream write on ``doc`` raises ``error``, with the bytes
    written (``lands``) or not."""
    real = fitz.Document.update_stream
    calls: list[int] = []

    def update_stream(self, xref, *args, **kwargs):
        if self is not doc:
            return real(self, xref, *args, **kwargs)
        calls.append(xref)
        if len(calls) != at:
            return real(self, xref, *args, **kwargs)
        if lands:
            real(self, xref, *args, **kwargs)
        raise error("probe")

    monkeypatch.setattr(fitz.Document, "update_stream", update_stream)
    return calls


def _two_streams() -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page()
    refs = []
    for body in (b"q 1 0 0 1 0 0 cm Q\n", b"q 0 g 10 10 20 20 re f Q\n"):
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, body, compress=False)
        refs.append(f"{xref} 0 R")
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(refs) + "]")
    return _reopened(doc)


def _append_to_every_stream(doc: fitz.Document, page: fitz.Page) -> PatchSet:
    replacements = []
    for xref in page.get_contents():
        current = doc.xref_stream(xref)
        replacements.append(
            StreamReplacement(
                stream_xref=xref,
                start=0,
                end=len(current),
                expected_bytes=current,
                replacement_bytes=current + b" ",
                expected_stream_digest=hashlib.sha256(current).hexdigest(),
            )
        )
    return PatchSet(page.xref, tuple(replacements), page_fingerprint(doc, page))


@pytest.mark.parametrize("error", [RuntimeError, _Abort])
@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.parametrize("lands", [True, False])
def test_a_patch_whose_write_fails_is_not_half_applied(
    monkeypatch: pytest.MonkeyPatch, error: type[BaseException], at: int, lands: bool
) -> None:
    with _two_streams() as doc:
        page = doc[0]
        assert len(page.get_contents()) == 2
        patch = _append_to_every_stream(doc, page)
        before = _everything(doc)
        calls = _failing_write(monkeypatch, doc, error, at=at, lands=lands)
        with pytest.raises(error):
            apply_patchset(doc, page, patch)
        assert len(calls) >= at
        assert _everything(doc) == before
        # The page is the one the patch was planned on: it still applies.
        applied = apply_patchset(doc, page, patch)
        assert _everything(doc) != before
        assert applied.revert(doc) is True
        assert _everything(doc) == before


@pytest.mark.parametrize("lands", [True, False])
def test_a_live_write_that_fails_leaves_the_document_as_it_was(
    monkeypatch: pytest.MonkeyPatch, lands: bool
) -> None:
    with fx.build(fx.list_page()) as doc:
        target = _item(doc)
        doc.tobytes()
        before = _everything(doc)
        calls = _failing_write(monkeypatch, doc, RuntimeError, at=1, lands=lands)
        with pytest.raises(RuntimeError):
            tier2r.commit(doc, doc[0], target, WANTED, snapshot=_snapshot(doc))
        assert calls
        assert _everything(doc) == before


# =========================================== a tree that cannot be read


def _oversize_parent_tree(doc: fitz.Document) -> None:
    """The same parent tree, in an object the bounded parser gives up on."""
    root = _root(doc)
    nums = doc.xref_get_key(root, "ParentTree/Nums")[1]
    tree = doc.get_new_xref()
    doc.update_object(tree, "<</Nums " + nums[:-1] + " 1" + BULK + "]>>")
    doc.xref_set_key(root, "ParentTree", f"{tree} 0 R")


def _parent_tree(text: str) -> Callable[[fitz.Document], None]:
    return lambda doc: doc.xref_set_key(_root(doc), "ParentTree", text)


def _held(doc: fitz.Document, text: str) -> str:
    """A reference to a new object that holds ``text``."""
    xref = doc.get_new_xref()
    doc.update_object(xref, text)
    return f"{xref} 0 R"


def _above(doc: fitz.Document) -> int:
    return int(doc.xref_get_key(struct_element(doc, 3), "P")[1].split()[0])


def _too_deep(doc: fitz.Document) -> None:
    element = struct_element(doc, 3)
    top = doc.xref_get_key(element, "P")[1]
    chain = [doc.get_new_xref() for _ in range(70)]
    for at, xref in enumerate(chain):
        above = f"{chain[at + 1]} 0 R" if at + 1 < len(chain) else top
        doc.update_object(xref, f"<</Type/StructElem/S/Sect/P {above}>>")
    doc.xref_set_key(element, "P", f"{chain[0]} 0 R")


def _inline_root(doc: fitz.Document) -> None:
    text = doc.xref_object(_root(doc), compressed=True)
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", text)


UNREADABLE: dict[str, Callable[[fitz.Document], None]] = {
    "parent_tree_too_large": _oversize_parent_tree,
    "owner_too_large": lambda doc: doc.xref_set_key(struct_element(doc, 3), "Junk", BULK),
    "ancestor_too_large": lambda doc: doc.xref_set_key(_above(doc), "Junk", BULK),
    "too_deep": _too_deep,
    "parent_is_no_reference": lambda doc: doc.xref_set_key(struct_element(doc, 3), "P", "(x)"),
    "owner_is_no_reference": _parent_tree("<</Nums[0[7 7 7 7 7 7 7 7]]>>"),
    "owner_is_no_dictionary": lambda doc: _parent_tree(
        f"<</Nums[0[{_held(doc, '[1 2]')}]]>>"
    )(doc),
    "entry_is_no_array": _parent_tree("<</Nums[0(x)]>>"),
    "nums_is_odd": _parent_tree("<</Nums[0]>>"),
    "nums_is_no_array": _parent_tree("<</Nums 7>>"),
    "kids_is_no_array": _parent_tree("<</Kids 7>>"),
    "kid_is_no_dictionary": _parent_tree("<</Kids[7]>>"),
    "kid_too_large": lambda doc: _parent_tree(
        f"<</Kids[{_held(doc, '<</Nums' + BULK + '>>')}]>>"
    )(doc),
    "tree_is_no_dictionary": _parent_tree("7"),
    "role_map_is_no_dictionary": lambda doc: doc.xref_set_key(_root(doc), "RoleMap", "[1 2]"),
    "key_is_a_string": lambda doc: doc.xref_set_key(doc[0].xref, "StructParents", "(0)"),
    "key_is_a_real": lambda doc: doc.xref_set_key(doc[0].xref, "StructParents", "0.5"),
    "key_points_at_no_number": lambda doc: doc.xref_set_key(
        doc[0].xref, "StructParents", _held(doc, "(0)")
    ),
    "root_is_no_reference": _inline_root,
    "root_is_no_dictionary": lambda doc: doc.xref_set_key(
        doc.pdf_catalog(), "StructTreeRoot", _held(doc, "[1 2]")
    ),
}


@pytest.mark.parametrize("damage", sorted(UNREADABLE))
def test_a_tree_that_cannot_be_read_is_not_an_empty_one(damage: str) -> None:
    with fx.build(fx.list_page()) as doc:
        assert _reason(doc) == "bound"
        UNREADABLE[damage](doc)
        with pytest.raises(StructureUnreadable):
            owner_chains(doc, doc[0])
        assert _reason(doc) == "structure_unreadable"


def test_a_catalog_that_does_not_read_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("cannot find object")

    with fx.build(fx.list_page()) as doc:
        page = doc[0]
        monkeypatch.setattr(fitz.Document, "xref_get_key", broken)
        with pytest.raises(StructureUnreadable):
            owner_chains(doc, page)


@pytest.mark.parametrize("shape", ["null_entry", "orphan", "indirect_key", "kids"])
def test_what_is_not_there_is_still_an_answer(shape: str) -> None:
    """Real files hold all four; none of them is a read failure."""
    with fx.build(fx.list_page()) as doc:
        whole = owner_chains(doc, doc[0])
        element = struct_element(doc, 3)
        owners = [f"{whole[mcid][0].xref} 0 R" for mcid in sorted(whole)]
        if shape == "null_entry":
            _parent_tree("<</Nums[0[null " + " ".join(owners[1:]) + "]]>>")(doc)
            expected = {mcid: chain for mcid, chain in whole.items() if mcid != 0}
        elif shape == "orphan":
            doc.xref_set_key(element, "P", "null")
            expected = None
        elif shape == "indirect_key":
            doc.xref_set_key(doc[0].xref, "StructParents", _held(doc, "0"))
            expected = whole
        else:
            other = _held(doc, "<</Limits[5 9]/Nums[5[7 7]]>>")
            mine = _held(doc, "<</Limits[0 0]/Nums[0[" + " ".join(owners) + "]]>>")
            _parent_tree(f"<</Kids[{other} {mine}]>>")(doc)
            expected = whole
        found = owner_chains(doc, doc[0])
        if expected is None:
            assert [node.xref for node in found[3]] == [element]
            assert {m: c for m, c in found.items() if m != 3} == {
                m: c for m, c in whole.items() if m != 3
            }
        else:
            assert found == expected
        assert _reason(doc) == "bound"


@pytest.mark.parametrize("mark", ["link", "actual_text", "actual_text_above"])
def test_what_the_tree_would_have_said_is_never_guessed(mark: str) -> None:
    with fx.build(fx.list_page()) as doc:
        element = struct_element(doc, 3)
        if mark == "link":
            doc.xref_set_key(element, "S", "/Link")
        elif mark == "actual_text":
            doc.xref_set_key(element, "ActualText", "(other words)")
        else:
            doc.xref_set_key(_above(doc), "ActualText", "(other words)")
        assert _reason(doc) == ("linked_owner" if mark == "link" else "replacement_text")
        _oversize_parent_tree(doc)
        assert _reason(doc) == "structure_unreadable"


def test_grouping_goes_by_geometry_when_the_tree_does_not_read() -> None:
    with fx.build(fx.list_page()) as doc:
        _oversize_parent_tree(doc)
        assert [t.text for t in targets(doc)] == PAGE_TEXTS


def test_text_without_an_id_asks_the_tree_nothing() -> None:
    """Only a show with an ``/MCID`` has an owner to look up."""
    doc = fx.build(fx.list_page())
    (xref,) = doc[0].get_contents()
    doc.update_stream(xref, _INLINE.sub(rb"/Span BMC", doc.xref_stream(xref)))
    _oversize_parent_tree(doc)
    with _reopened(doc) as again:
        with pytest.raises(StructureUnreadable):
            owner_chains(again, again[0])
        assert _reason(again) == "bound"


# ================================================= a property list, as it is

_INLINE = re.compile(rb"/Span<</MCID (\d+)/Lang\(zh-TW\)>>BDC")
_BODY = b"/Span<</MCID 3/Lang(zh-TW)>>BDC"


def _all_marks(doc: fitz.Document) -> tuple[MarkedContent, ...]:
    analysis = build_page_pass(doc, doc[0], DocumentFontRegistry(doc))
    assert analysis.refusal is None
    return analysis.marked


def _body(
    operator: bytes,
    properties: str | None = None,
    change: Callable[[fitz.Document], None] | None = None,
) -> fitz.Document:
    """The list page with ``operator`` opening the marked content of item 1's
    text, and ``properties`` as the page's ``/Properties``."""
    doc = fx.build(fx.list_page())
    (xref,) = doc[0].get_contents()
    data = doc.xref_stream(xref)
    assert _BODY in data
    doc.update_stream(xref, data.replace(_BODY, operator))
    if properties is not None:
        doc.xref_set_key(doc[0].xref, "Resources/Properties", properties)
    if change is not None:
        change(doc)
    return _reopened(doc)


def _read(doc: fitz.Document) -> set[tuple[frozenset[str] | None, int | None, str | None]]:
    """What the page pass reads from the marks of item 1's text."""
    with fx.build(fx.list_page()) as plain:
        at = [mark.index for mark in _all_marks(plain) if mark.mcid == 3]
    assert at
    marked = _all_marks(doc)
    return {(marked[i].keys, marked[i].mcid, marked[i].resource) for i in at}


def test_every_mark_of_the_fixture_reads() -> None:
    with fx.build(fx.list_page()) as doc:
        marked = _all_marks(doc)
        assert {mark.keys for mark in marked} == {frozenset({"MCID", "Lang"})}
        assert {mark.mcid for mark in marked} == set(range(1, 7))
        assert {mark.mcid for mark in marked} <= set(owner_chains(doc, doc[0]))


@pytest.mark.parametrize(
    ("operand", "keys", "mcid"),
    [
        (b"<</Lang(/MCID 9)/MCID 3>>", {"Lang", "MCID"}, 3),
        (b"<</X<</MCID 9>>/MCID 3>>", {"X", "MCID"}, 3),
        (b"<</A[/MCID 9]/MCID 3>>", {"A", "MCID"}, 3),
        (b"<</M#43ID 3/Lang(zh-TW)>>", {"MCID", "Lang"}, 3),
        (b"<</MCID 3/#41ctualText(x)>>", {"MCID", "ActualText"}, 3),
        (b"<</MCID 3/Open true>>", {"MCID", "Open"}, 3),
        (b"<</Lang(zh-TW)>>", {"Lang"}, None),
        (b"<<>>", set(), None),
    ],
)
def test_a_list_in_the_stream_is_read_key_by_key(
    operand: bytes, keys: set[str], mcid: int | None
) -> None:
    with _body(b"/Span" + operand + b"BDC") as doc:
        assert _read(doc) == {(frozenset(keys), mcid, None)}


@pytest.mark.parametrize(
    "operator",
    [
        b"/Span<</MCID 3.0>>BDC",
        b"/Span<</MCID -3>>BDC",
        b"/Span<</MCID +3>>BDC",
        b"/Span<</MCID(3)>>BDC",
        b"/Span<</MCID[3]>>BDC",
        b"/Span<</MCID 3/MCID 4>>BDC",
        b"/Span<</MCID 3/M#43ID 4>>BDC",
        b"/Span<</MCID>>BDC",
        b"/Span<</MCID 3 4>>BDC",
        b"/Span<</MCID 3/Lang>>BDC",
        b"/Span BDC",
        b"/Span /MC3 BMC",
        b"/Span /MC3 /MC4 BDC",
    ],
)
def test_a_list_that_is_not_one_is_unread_and_refused(operator: bytes) -> None:
    with _body(operator) as doc:
        assert {keys for keys, _mcid, _name in _read(doc)} == {None}
        assert _reason(doc) == "marked_content_unreadable"


def test_a_mark_without_a_list_has_no_keys() -> None:
    with _body(b"/Span BMC") as doc:
        assert _read(doc) == {(frozenset(), None, None)}


def _indirect_list(doc: fitz.Document) -> None:
    held = _held(doc, "<</MCID 3/Lang(zh-TW)>>")
    doc.xref_set_key(doc[0].xref, "Resources/Properties", f"<</MC3 {held}>>")


def _indirect_table(doc: fitz.Document) -> None:
    held = _held(doc, "<</MC3<</MCID 3/Lang(zh-TW)>>>>")
    doc.xref_set_key(doc[0].xref, "Resources/Properties", held)


def _indirect_id(doc: fitz.Document) -> None:
    held = _held(doc, "3")
    doc.xref_set_key(doc[0].xref, "Resources/Properties", f"<</MC3<</MCID {held}>>>>")


def _inherited_table(doc: fitz.Document) -> None:
    page = doc[0].xref
    doc.xref_set_key(page, "Resources/Properties", "<</MC3<</MCID 3/Lang(zh-TW)>>>>")
    parent = int(doc.xref_get_key(page, "Parent")[1].split()[0])
    doc.xref_set_key(parent, "Resources", doc.xref_get_key(page, "Resources")[1])
    doc.xref_set_key(page, "Resources", "null")


@pytest.mark.parametrize(
    ("operator", "properties", "change"),
    [
        (b"/Span /MC3 BDC", "<</MC3<</MCID 3/Lang(zh-TW)>>>>", None),
        (b"/Span /MC#33 BDC", "<</MC3<</MCID 3/Lang(zh-TW)>>>>", None),
        (b"/Span /MC3 BDC", None, _indirect_list),
        (b"/Span /MC3 BDC", None, _indirect_table),
    ],
    ids=["direct", "escaped_operand", "indirect_list", "indirect_table"],
)
def test_a_named_list_is_the_one_the_page_files_under_the_name(
    operator: bytes, properties: str | None, change: Callable[[fitz.Document], None] | None
) -> None:
    with _body(operator, properties, change) as doc:
        assert _read(doc) == {(frozenset({"MCID", "Lang"}), 3, "MC3")}
        assert _reason(doc) == "bound"


@pytest.mark.parametrize(
    ("properties", "change"),
    [
        (None, None),
        ("<</Other<</MCID 3>>>>", None),
        ("<</MC3 7>>", None),
        ("<</MC3<</MCID 3.5>>>>", None),
        ("<</MC3<</MCID -1>>>>", None),
        ("<</MC3<</MCID(3)>>>>", None),
        (None, _indirect_id),
        (None, _inherited_table),
    ],
    ids=[
        "no_table", "no_such_name", "no_dictionary", "real_id", "negative_id", "string_id",
        "indirect_id", "inherited_table",
    ],
)
def test_a_name_the_page_does_not_answer_is_unread_and_refused(
    properties: str | None, change: Callable[[fitz.Document], None] | None
) -> None:
    with _body(b"/Span /MC3 BDC", properties, change) as doc:
        assert _read(doc) == {(None, None, "MC3")}
        assert _reason(doc) == "marked_content_unreadable"


def test_two_spellings_of_one_name_answer_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """MuPDF never writes this table; a file may hold it all the same."""
    table: dict[str, object] = {"MC3": {"MCID": 3}, "MC#33": {"MCID": 4}}
    with _body(b"/Span /MC3 BDC", "<</MC3<</MCID 3>>>>") as doc:
        assert _read(doc) == {(frozenset({"MCID"}), 3, "MC3")}
        monkeypatch.setattr(page_pass, "resolve_properties_mapping", lambda _doc, _page: table)
        assert _read(doc) == {(None, None, "MC3")}
        table.pop("MC#33")
        table["MC3"] = {"MCID": PdfRef(7)}
        assert _read(doc) == {(None, None, "MC3")}
        table["MC3"] = {"MCID": 3, "M#43ID": 3}
        assert _read(doc) == {(None, None, "MC3")}


def _named(doc: fitz.Document, extra: str = "") -> fitz.Document:
    """``doc`` with every property list moved to the page's ``/Properties``;
    ``extra`` is added to the list of item 1's text."""
    (xref,) = doc[0].get_contents()
    data = doc.xref_stream(xref)
    ids = sorted({int(found) for found in _INLINE.findall(data)})
    assert ids
    doc.update_stream(xref, _INLINE.sub(rb"/Span /MC\1 BDC", data))
    lists = "".join(
        f"/MC{n}<</MCID {n}/Lang(zh-TW){extra if n == 3 else ''}>>" for n in ids
    )
    doc.xref_set_key(doc[0].xref, "Resources/Properties", f"<<{lists}>>")
    return _reopened(doc)


@pytest.mark.parametrize(
    ("operand", "reason"),
    [
        (b"<</Lang(/MCID 9)/MCID 3>>", "linked_owner"),
        (b"<</X<</MCID 9>>/MCID 3>>", "linked_owner"),
        (b"<</M#43ID 3/Lang(zh-TW)>>", "linked_owner"),
        (b"<</MCID 3/#41ctualText(x)>>", "replacement_text"),
        (b"<</MCID 3/#45(x)>>", "replacement_text"),
    ],
)
def test_the_owner_of_a_list_in_the_stream_is_the_one_its_own_id_names(
    operand: bytes, reason: str
) -> None:
    def link(doc: fitz.Document) -> None:
        if reason == "linked_owner":
            doc.xref_set_key(struct_element(doc, 3), "S", "/Link")

    with _body(b"/Span" + operand + b"BDC", change=link) as doc:
        assert _reason(doc) == reason


@pytest.mark.parametrize(
    ("mark", "reason"),
    [
        ("link", "linked_owner"),
        ("actual_text_on_the_element", "replacement_text"),
        ("actual_text_in_the_list", "replacement_text"),
        ("expansion_in_the_list", "replacement_text"),
    ],
)
def test_a_named_list_has_the_owner_and_the_words_of_its_list(mark: str, reason: str) -> None:
    doc = fx.build(fx.list_page())
    element = struct_element(doc, 3)
    if mark == "link":
        doc.xref_set_key(element, "S", "/Link")
    elif mark == "actual_text_on_the_element":
        doc.xref_set_key(element, "ActualText", "(other words)")
    extra = {"actual_text_in_the_list": "/ActualText(other words)", "expansion_in_the_list": "/E(x)"}
    with _named(doc, extra.get(mark, "")) as named:
        assert _reason(named) == reason


def test_a_paragraph_with_named_lists_is_still_edited() -> None:
    with _named(fx.build(fx.list_page())) as doc:
        assert {mark.resource for mark in _all_marks(doc)} >= {"MC3"}
        assert [t.text for t in targets(doc)] == PAGE_TEXTS
        done = edit(doc, "1.", "設計送審", "設計檢查送審")
        assert "".join(glyph.text for glyph in done.plan.glyphs).count("檢查") == 2


def _paragraph_count(doc: fitz.Document) -> int:
    page = doc[0]
    entry = extract_page_entry(0, page)
    raw = content_text(page, "rawdict", flags=0)["blocks"]
    found = grouping.regroup(list(entry.paragraphs), entry.spans, page_evidence(page, raw))
    return len(found)


def test_grouping_reads_a_named_list_like_one_in_the_stream() -> None:
    """One element joins two blocks, two never join: either way the id has to
    be read, and geometry alone gives one of the two answers for both."""
    full = "請標廠商依照文件範本點表設計送審資料核對"
    runs = [
        replace(run, mcid=at)
        for at in range(2)
        for run in fx.line_runs(full, 100.0, fx.HEIGHT - (200.0 + 22.0 * at))
    ]
    counts = {}
    for owner_of_second in (0, 1):
        with fx.build(fx.PageSpec(runs), owners={1: owner_of_second}) as inline:
            in_the_stream = _paragraph_count(inline)
        with _named(fx.build(fx.PageSpec(runs), owners={1: owner_of_second})) as named:
            counts[owner_of_second] = (in_the_stream, _paragraph_count(named))
    assert counts == {0: (1, 1), 1: (2, 2)}


# ============================================== a refusal changes nothing

REFUSED: dict[str, tuple[str, Callable[[], fitz.Document]]] = {
    "tree": ("structure_unreadable", lambda: _damaged(_oversize_parent_tree)),
    "ancestor": (
        "structure_unreadable",
        lambda: _damaged(lambda doc: doc.xref_set_key(_above(doc), "Junk", BULK)),
    ),
    "list_unread": ("marked_content_unreadable", lambda: _body(b"/Span<</MCID 3.0>>BDC")),
    "name_unanswered": ("marked_content_unreadable", lambda: _body(b"/Span /MC3 BDC")),
    "named_link": (
        "linked_owner",
        lambda: _named(
            _damaged(lambda doc: doc.xref_set_key(struct_element(doc, 3), "S", "/Link"))
        ),
    ),
    "named_words": (
        "replacement_text",
        lambda: _named(fx.build(fx.list_page()), "/ActualText(other words)"),
    ),
}


def _damaged(change: Callable[[fitz.Document], None]) -> fitz.Document:
    doc = fx.build(fx.list_page())
    change(doc)
    return doc


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_a_refusal_changes_nothing(case: str) -> None:
    reason, build = REFUSED[case]
    with build() as doc:
        target = _item(doc)
        doc.tobytes()
        before = _everything(doc)
        answer = tier2r.commit(
            doc, doc[0], target, target.text + "圖", snapshot=_snapshot(doc)
        )
        assert isinstance(answer, tier2r.Refusal)
        assert (answer.reason, answer.terminal) == (reason, False)
        assert _everything(doc) == before


def test_through_the_model_an_unreadable_tree_is_refused_and_nothing_is_written(
    opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = opened(change=_oversize_parent_tree)
    assert [p.text for p in model.block_manager.get_paragraphs(0)] == PAGE_TEXTS
    answers: list[object] = []
    real = tier2r.commit

    def asked(*args, **kwargs):
        answers.append(real(*args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(tier2r, "commit", asked)
    before = _objects(model)
    command = _command(model, WANTED)
    assert command.execute() is False
    assert command.result is EditTextResult.REJECTED
    assert [getattr(answer, "reason", answer) for answer in answers] == ["structure_unreadable"]
    assert _objects(model) == before
