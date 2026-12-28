"""An empty PDF name keeps its meaning through every whole-document write (U1 F-C).

``/`` alone is a legal name.  MuPDF's tight writer puts no space after it, so ``/XObject << / 7 0 R >>`` was written as
``/XObject<</7 0 R>>``: the next reader sees a name ``7`` and the image is gone, on a Save As without a single edit
(corpus: 3 of 4,419 files).  Its pretty writer keeps the space; object streams are always written tight, and MuPDF's
``clean`` pass drops the resource.  ``model.doc_bytes`` therefore picks the options where every write passes.
"""
from __future__ import annotations

import ast
import inspect
import subprocess
import sys
from pathlib import Path

import fitz
import pytest

from model import doc_bytes, ocr_layer, xref_compaction
from model.edit_commands import AddTextboxCommand
from model.form_proto import fork
from model.page_snapshot import _entry, _write_record, object_generation
from model.pdf_model import PDFModel
from model.text_commit import donor_fonts
from utils.pdf_object_source import printed_objects, xref_object_exact, xref_set_key_exact


def _pdf(name: bytes = b"/", *, free_slot: bool = False) -> bytes:
    """One page that draws a 2x2 image under ``name``; ``/Differences`` holds an empty glyph name before a number."""
    content = b"q 200 0 0 200 50 50 cm %s Do Q" % name
    pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0])
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]/Contents 4 0 R/Resources<</XObject<<%s 5 0 R>>"
        b"/Font<</F1 6 0 R>>>>>>" % (name + b" "),
        b"<</Length %d>>\nstream\n%s\nendstream" % (len(content), content),
        b"<</Type/XObject/Subtype/Image/Width 2/Height 2/ColorSpace/DeviceRGB/BitsPerComponent 8/Length 12>>\nstream\n"
        + pixels + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding<</Type/Encoding/Differences[11 / 44 /comma]>>>>",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    size = len(objects) + 1
    first_free = size if free_slot else 0
    if free_slot:
        # Leave a linked free entry before a real object, even after reopening.
        last_offset = len(out)
        out += b"%d 0 obj\n<<>>\nendobj\n" % (size + 1)
        size += 2
    start = len(out)
    out += b"xref\n0 %d\n%010d 65535 f \n" % (size, first_free)
    out += b"".join(b"%010d 00000 n \n" % at for at in offsets)
    if free_slot:
        out += b"0000000000 00001 f \n%010d 00000 n \n" % last_offset
    out += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (size, start)
    return bytes(out)


def _check(data: bytes | Path) -> None:
    with (fitz.open("pdf", data) if isinstance(data, bytes) else fitz.open(data)) as doc:
        assert len(doc[0].get_image_info()) == 1, "the image under the empty name is gone"
        fonts = [doc.xref_object(x) for x in range(1, doc.xref_length()) if "/Differences" in doc.xref_object(x)]
        assert any("11 / 44 /comma" in " ".join(text.split()) for text in fonts), fonts


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "empty_name.pdf"
    path.write_bytes(_pdf())
    _check(path)
    return path


@pytest.mark.parametrize(
    "options",
    [{}, {"garbage": 1}, {"garbage": 3, "deflate": 1}, {"use_objstms": 1}, {"garbage": 4, "clean": 1}, {"garbage": True}],
    ids=str,
)
def test_every_full_write_keeps_the_empty_name(source: Path, tmp_path: Path, options: dict) -> None:
    with fitz.open(source) as doc:
        _check(doc.tobytes(**options))
        doc.save(str(tmp_path / "out.pdf"), **options)
    _check(tmp_path / "out.pdf")


def test_an_incremental_write_of_the_page_keeps_it(source: Path) -> None:
    with fitz.open(source) as doc:
        doc[0].set_rotation(90)
        doc.save(str(source), incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP)
    _check(source)


def test_the_snapshot_sinks_keep_it(source: Path, tmp_path: Path) -> None:
    with fitz.open(source) as doc:
        _check(doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP))
        _check(doc_bytes.serialize_via_file(doc, tmp_path, encryption=fitz.PDF_ENCRYPT_KEEP))
        doc_bytes.save_private(doc, tmp_path / "private.pdf")
    _check(tmp_path / "private.pdf")


@pytest.mark.parametrize("edit", [False, True], ids=["untouched", "edited"])
def test_the_app_saves_undoes_and_renders_it(source: Path, tmp_path: Path, edit: bool) -> None:
    model = PDFModel()
    try:
        model.open_pdf(str(source))
        if edit:
            model.rotate_pages([1], 90)
        _check(model.capture_worker_snapshot_bytes())
        _check(model.capture_print_snapshot_bytes())
        _check(model._capture_doc_snapshot())
        model.save_as(str(tmp_path / "as.pdf"))
        _check(tmp_path / "as.pdf")
        if edit:
            model.rotate_pages([1], 90)
            model.save_as(str(tmp_path / "as.pdf"))  # onto the open file: the append path
            _check(tmp_path / "as.pdf")
    finally:
        model.close()


def test_the_print_helper_keeps_it_under_a_watermark(source: Path) -> None:
    """The helper process does not import ``model.doc_bytes``: run it where the save is not wrapped."""
    script = (
        "import sys; from src.printing import helper_main as h; "
        "mark = {'text': 'DRAFT', 'pages': [1], 'font_size': 20, 'opacity': 0.5, 'angle': 0}; "
        "sys.stdout.buffer.write(h._build_snapshot_bytes(sys.stdin.buffer.read(), [mark]))"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], input=source.read_bytes(), capture_output=True, timeout=60,
        cwd=Path(__file__).resolve().parents[1], check=False,
    )
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-800:]
    _check(done.stdout)


def test_a_page_grafted_in_later_is_seen(source: Path) -> None:
    """The verdict is kept per handle; objects added after the first write are looked at on the next one."""
    with fitz.open() as doc, fitz.open(source) as other:
        doc.new_page()
        doc.tobytes()
        doc.insert_pdf(other, start_at=0)
        with fitz.open("pdf", doc.tobytes()) as written:
            assert len(written[0].get_image_info()) == 1


def test_an_ordinary_document_is_written_as_before(tmp_path: Path) -> None:
    """Same bytes as MuPDF's own writer with the caller's options: nothing changes for the other files."""
    with fitz.open("pdf", _pdf(b"/Im0").replace(b"11 / 44", b"11 /a44")) as doc:
        assert not doc_bytes.holds_empty_name(doc)
        plain = doc.tobytes(no_new_id=1)
        assert b"/XObject<</Im0 5 0 R>>" in plain
        assert doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP) == plain
        assert b"/ObjStm" in doc.tobytes(use_objstms=1)


def test_a_table_too_large_to_scan_is_written_spaced(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", 3)
    with fitz.open(source) as doc:
        assert doc_bytes.holds_empty_name(doc) is None
        _check(doc.tobytes())


def test_the_wrapped_save_is_still_pymupdfs_save() -> None:
    """The wrapper keeps the signature and the namespace other code reads the save prelude from."""
    assert "JM_embedded_clean(pdf)" in inspect.getsource(fitz.Document.save)
    assert fitz.Document.save.__globals__["JM_embedded_clean"] is doc_bytes.embedded_clean_keeping_page_mode
    before = fitz.Document.save
    assert doc_bytes.install_spaced_empty_names() is True
    assert fitz.Document.save is before, "installed twice"


# Functions that call ``update_object`` without ``note_written_text``, and why no empty name can come BACK through them.
# "A new object": its number comes from ``get_new_xref`` in the same function, which only ever adds a slot at the end of
# the table, and the next write searches every slot added since the last one (``test_a_name_in_a_new_object_is_seen``).
_NO_NOTE_NEEDED = {
    "model/form_proto/edits.py:projection": "a new object, an empty dictionary, in a scratch document",
    "model/form_proto/fork.py:_new_stream": "a new object",
    "model/navigation_graft.py:_write_names": "a new object",
    "model/navigation_graft.py:_write_links": "a new object",
    "model/navigation_graft.py:_append_annots": "the array the document holds now, plus references",
    "model/ocr_layer.py:_new_object": "a new object",
    "model/ocr_layer.py:_write_form": "new objects",
    "model/outline_ops.py:_outline_root": "a new object",
    "model/outline_ops.py:_new_item": "a new object",
    "model/outline_ops.py:append_items": "a new object",
    "model/page_refs.py:_store": "the value the document holds now, with page references changed",
    "model/page_refs.py:_apply_swap": "the value the document holds now, with page references changed",
    "model/text_commit/donor_fonts.py:embed": "new objects, written by its two inner functions",
    "model/text_commit/donor_fonts.py:plain": "a new object",
    "model/text_commit/donor_fonts.py:stream": "a new object",
    "model/tools/annotation_tool.py:_null_unsaved_note_objects": "an empty dictionary",
    "model/tools/annotation_tool.py:_reattach_annot": "the array the document holds now, plus a reference",
    "model/tools/manager.py:decoded": "a scratch document that is never written",
    "model/vector_paths/commit.py:_attempt": "a stream dictionary of the draft, from the values it holds now",
}


def test_every_function_that_writes_object_text_back_notes_it() -> None:
    root = Path(__file__).resolve().parents[1]
    silent = set()
    for path in [p for folder in ("model", "utils", "controller", "src") for p in (root / folder).rglob("*.py")]:
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            used = {n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "") for n in ast.walk(function)}
            if "update_object" in used and "note_written_text" not in used:
                silent.add(f"{path.relative_to(root).as_posix()}:{function.name}")
    assert sorted(silent - _NO_NOTE_NEEDED.keys()) == [], "call note_written_text(doc, text) before update_object"
    assert sorted(_NO_NOTE_NEEDED.keys() - silent) == []  # a stale entry


def _images(data: bytes | Path) -> int:
    with (fitz.open("pdf", data) if isinstance(data, bytes) else fitz.open(data)) as doc:
        return len(doc[0].get_image_info())


def _ordinary() -> fitz.Document:
    return fitz.open("pdf", _pdf(b"/Im0").replace(b"11 / 44", b"11 /a44"))


@pytest.mark.parametrize("route", ["object", "key", "donor"])
def test_a_name_written_back_into_an_old_slot_is_seen(source: Path, route: str) -> None:
    """An undo puts the page object back at its own number: the table does not grow, and the last write found no name."""
    with fitz.open(source) as doc:
        page = doc.page_xref(0)
        with_name = xref_object_exact(doc, page)
        doc.update_object(page, "<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]/Contents 4 0 R>>")
        doc.update_object(6, "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
        doc.tobytes()
        if route == "object":
            _write_record(doc, page, with_name, None, object_generation(doc, page))
        elif route == "donor":
            donor_fonts.restore_page(doc, doc[0], with_name)
        else:
            xref_set_key_exact(doc, page, "Resources", "<</XObject<</ 5 0 R>>>>")
        assert _images(doc.tobytes()) == 1
        assert _images(doc_bytes.serialize_in_memory(doc, encryption=fitz.PDF_ENCRYPT_KEEP)) == 1


@pytest.mark.parametrize("route", ["fork", "ocr", "ocr font"])
def test_a_name_in_a_new_object_is_seen(route: str) -> None:
    """Why a function that only fills new objects need not note its text: a freed number is not used again, so the
    object stands behind everything the last write searched."""
    named = "<</Type/Encoding/Differences[11 / 44 /comma]>>"
    data = _pdf(b"/Im0", free_slot=True).replace(b"11 / 44", b"11 /a44")
    with fitz.open("pdf", data) as doc:
        assert not doc.is_repaired
        freed = doc.xref_length() - 2
        assert str(_entry(doc, freed).type) == "f"
        assert str(_entry(doc, freed + 1).type) == "n"
        assert doc_bytes.holds_empty_name(doc) is False
        searched = doc.xref_length()
        if route == "fork":
            new = fork._new_stream(doc, {"/Differences": "[11 / 44 /comma]"}, b"")
        elif route == "ocr":
            new = ocr_layer._new_object(doc, named)
        else:
            font = ocr_layer.LayerFont("F", ("<</Type/Font/Encoding %1% >>", named))
            new = ocr_layer._write_form(doc, ocr_layer.OcrLayer((), (font,), (0.0, 0.0, 1.0, 1.0)))
        assert new >= searched
        assert doc_bytes.holds_empty_name(doc) is True


def _add_text_box(model: PDFModel) -> None:
    """MuPDF's content cleaning drops the image of the empty name here (U1 F-H); the undo brings it back."""
    model.command_manager.execute(
        AddTextboxCommand(
            model=model, page_num=1, visual_rect=fitz.Rect(10, 10, 200, 40), text="NEW", font="helv", size=12.0,
            color=(0, 0, 0), before_page_snapshot_bytes=model._capture_page_snapshot(0),
        )
    )


def test_an_undo_after_a_save_and_a_snapshot_keeps_the_image(tmp_path: Path) -> None:
    path = tmp_path / "undo.pdf"
    path.write_bytes(_pdf().replace(b"[11 / 44 /comma]", b"[11 /a 44 /comma]"))
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        _add_text_box(model)
        model.save_as(str(tmp_path / "removed.pdf"))
        assert _images(model.capture_worker_snapshot_bytes()) == 0, "precondition: the name is gone"
        model.command_manager.undo()
        assert len(model.doc[0].get_image_info()) == 1, "precondition: the undo brought it back"
        assert _images(model.capture_worker_snapshot_bytes()) == 1
        model.save_as(str(tmp_path / "undone.pdf"))
    finally:
        model.close()
    assert _images(tmp_path / "undone.pdf") == 1


def test_a_renumbering_write_makes_the_next_one_look_again(source: Path) -> None:
    """``garbage>=2`` renumbers the handle it writes: a slot count from before it says nothing about the slots now."""
    with fitz.open() as doc, fitz.open(source) as other:
        doc.new_page()
        for _ in range(40):
            doc.update_object(doc.get_new_xref(), "<<>>")
        doc.tobytes(garbage=2)
        assert doc.xref_length() < 20, "precondition: renumbered in place"
        doc.insert_pdf(other, start_at=0)
        for _ in range(40):
            doc.update_object(doc.get_new_xref(), "<<>>")
        assert _images(doc.tobytes()) == 1


@pytest.mark.parametrize(
    "text", ["Income / Expenses", "a (b / 7) c", "tail \\", "/ 7 0 R", "(", ") / 7", "x\n/ 7"], ids=repr
)
def test_a_slash_inside_a_string_is_no_empty_name(text: str) -> None:
    """Text is not a name: such a file keeps its object streams (a bookmark title made one nine times larger)."""
    with _ordinary() as doc:
        doc.set_toc([[1, text, 1]])
        assert not doc_bytes.holds_empty_name(doc)
        assert b"/ObjStm" in doc.tobytes(use_objstms=1)
        doc.update_object(doc.get_new_xref(), "<</Note(x / 7)/Differences[11 / 44 /comma]>>")
        assert doc_bytes.holds_empty_name(doc), "a name next to a string is still seen"


def test_an_escape_inside_a_name_is_not_decoded() -> None:
    with fitz.open("pdf", _pdf(b"/Im0").replace(b"11 / 44", b"11/\\u0020 44")) as doc:
        assert not doc_bytes.holds_empty_name(doc)


@pytest.mark.parametrize("options", [{"use_objstms": 1}, {"garbage": 4, "clean": 1}], ids=str)
def test_a_large_table_is_looked_at_when_it_will_be_packed(
    source: Path, monkeypatch: pytest.MonkeyPatch, options: dict
) -> None:
    """Object streams and ``clean`` lose the name whatever the spacing, so there the size cap does not excuse a look."""
    monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", 3)
    with fitz.open(source) as doc:
        _check(doc.tobytes(**options))
    with _ordinary() as doc:
        assert b"/ObjStm" in doc.tobytes(use_objstms=1), "a file without the name is still packed"


def test_the_bulk_reader_returns_the_exact_text_of_every_object() -> None:
    """Same bytes as ``xref_object_exact``, in order: a string outside ASCII, a name with an escape, across a chunk."""
    with _ordinary() as doc:
        doc.set_toc([[1, "\xe9 / \u4e2d", 1]])
        doc.update_object(6, "<</F\\u0031 1/A(\\351\\000)/B<00ff>>>")
        for number in range(1100):
            doc.update_object(doc.get_new_xref(), f"[{number} / 7]")
        doc.get_new_xref()  # a free slot costs no load and prints nothing
        used = range(1, doc.xref_length() - 1)
        chunks = list(printed_objects(doc))
        assert len(chunks) > 1
        assert b"".join(chunks) == b"".join(xref_object_exact(doc, x).encode("ascii") for x in used)
        assert b"".join(printed_objects(doc, used[-1])) == xref_object_exact(doc, used[-1]).encode("ascii")


def test_a_table_repaired_during_the_search_is_searched_again() -> None:
    """The damaged table lists object 6 as free; MuPDF finds it when object 7 does not load, after slot 6 was passed."""
    data = _pdf(b"/Im0")
    body = data[: data.index(b"xref\n0 ")]
    lines = data[len(body):].split(b"\n")[2:9]
    lines[6] = b"0000000000 00001 f "
    start = len(body) + len(b"7 0 obj\n[1]\nendobj\n")
    broken = (
        body + b"7 0 obj\n[1]\nendobj\n" + b"xref\n0 8\n" + b"\n".join(lines) + b"\n%010d 00000 n \n" % (len(body) + 3)
        + b"trailer\n<</Size 8/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % start
    )
    with fitz.open("pdf", broken) as doc:
        assert not doc.is_repaired, "precondition: the damage is met lazily"
        assert doc_bytes.holds_empty_name(doc)
        assert doc.is_repaired, "precondition: met by the search itself"


def _count_loads(monkeypatch: pytest.MonkeyPatch, inside: list[bool]) -> list[int]:
    """Every object MuPDF is asked to load from Python while ``inside`` is set, whichever reader asks."""
    loads: list[int] = []

    def counting(real):
        def load(pdf, xref, *args):
            if inside:
                loads.append(int(xref))
            return real(pdf, xref, *args)

        return load

    for name in ("pdf_load_object", "ll_pdf_load_object"):
        monkeypatch.setattr(fitz.mupdf, name, counting(getattr(fitz.mupdf, name)))
    monkeypatch.setattr(fitz.Document, "xref_object", counting(fitz.Document.xref_object))
    return loads


@pytest.mark.parametrize("damaged", [False, True], ids=["compacted", "repaired"])
def test_the_open_time_rewrite_keeps_the_name_without_reading_the_table_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: bool
) -> None:
    """The open has just walked every object of a handle this rewrite closes: a look at each one again is thrown away."""
    path = tmp_path / "open.pdf"
    if damaged:
        path.write_bytes(_pdf().replace(b"startxref\n", b"startxref\n9"))
        owner, name = PDFModel, "_repair_doc_xref_in_memory"
    else:
        with fitz.open("pdf", _pdf()) as doc:
            for _ in range(2 * xref_compaction.MIN_FREE_SLOTS):
                doc.get_new_xref()
            doc.save(str(path), pretty=1)
        owner, name = xref_compaction, "compact_in_memory"
    inside: list[bool] = []
    ran: list[bool] = []
    real = getattr(owner, name)

    def watched(*args):
        inside.append(True)
        ran.append(True)
        try:
            return real(*args)
        finally:
            inside.clear()

    monkeypatch.setattr(owner, name, watched)
    loads = _count_loads(monkeypatch, inside)
    model = PDFModel()
    try:
        model.open_pdf(str(path))
        assert ran, "precondition: the open rewrote the document"
        assert loads == []
        assert len(model.doc[0].get_image_info()) == 1
        model.save_as(str(tmp_path / "out.pdf"))
    finally:
        model.close()
    _check(tmp_path / "out.pdf")


# ---- what the search costs on a large table: once per content, not once per copy


@pytest.mark.parametrize("name", [b"/", b"/Im0"], ids=["empty-name", "ordinary"])
@pytest.mark.parametrize("cap", [3, None], ids=["large", "small"])
def test_a_packed_save_does_not_load_the_copy_to_search_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: bytes, cap: int | None
) -> None:
    """The copy ``_save_doc_packed`` reopens holds what was just written: its text, or the verdict, is at hand."""
    path = tmp_path / "in.pdf"
    data = _pdf(name)
    path.write_bytes(data if name == b"/" else data.replace(b"11 / 44", b"11 /a44"))
    if cap is not None:
        monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", cap)
    model = PDFModel()
    searched: list[int] = []
    real = doc_bytes.printed_objects

    def watched(doc, *args, **kwargs):
        if doc is not model.doc:
            searched.append(1)
        return real(doc, *args, **kwargs)

    monkeypatch.setattr(doc_bytes, "printed_objects", watched)
    try:
        model.open_pdf(str(path))
        model._save_doc_packed(model.doc, tmp_path / "out.pdf", garbage=1)
    finally:
        model.close()
    if name == b"/":
        _check(tmp_path / "out.pdf")
    else:
        assert searched == []
        assert b"/ObjStm" in (tmp_path / "out.pdf").read_bytes()


def test_a_copy_of_a_searched_document_is_not_searched_again(monkeypatch: pytest.MonkeyPatch) -> None:
    with _ordinary() as doc:
        assert doc_bytes.holds_empty_name(doc) is False
        monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", 3)
        copy, data = doc_bytes.open_isolated_copy_with_bytes(doc, None)
        with copy:
            assert b"/XObject<</Im0 5 0 R>>" in data, "a large table known to hold no empty name is written tight"
            assert doc_bytes.holds_empty_name(copy) is False
            copy.update_object(copy.get_new_xref(), "[11 / 44]")
            assert doc_bytes.holds_empty_name(copy) is True, "a slot added since is still looked at"


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (b"1 0 obj\n<<\n  / 7 0 R\n>>\nendobj\n", True),
        (b"1 0 obj\n[ 11 /\n 44 ]\nendobj\n", True),
        (b"1 0 obj\n<<\n  /T (a / 7)\n>>\nendobj\n", False),
        (b"1 0 obj\n<<\n  /Length 9\n>>\nstream\n/ 7 0 R /\n\nendstream\nendobj\n", False),
        (b"1 0 obj\n<<\n  /Length 9\n>>\nstream\n/ 7 / 8 / 9\nendstream\nendobj\n2 0 obj\n<<\n  / 7 0 R\n>>\nendobj\n", True),
        (b"1 0 obj\n<<\n  /T (a / 7)\n  / 7 0 R\n>>\nendobj\n", True),
        (b"1 0 obj\n<<\n  / /Name\n>>\nendobj\n", False),
    ],
)
def test_the_search_of_written_bytes(text: bytes, found: bool) -> None:
    from utils.pdf_object_source import written_bytes_hold_empty_name

    assert written_bytes_hold_empty_name(text) is found


def test_the_search_of_written_bytes_agrees_with_the_search_of_the_objects() -> None:
    from utils.pdf_object_source import written_bytes_hold_empty_name

    for doc in (_ordinary(), fitz.open("pdf", _pdf())):
        with doc:
            assert written_bytes_hold_empty_name(doc.tobytes(pretty=1)) is doc_bytes.holds_empty_name(doc)


@pytest.mark.parametrize("rung", ["ram", "file"])
@pytest.mark.parametrize("empty_name", [False, True], ids=["ordinary", "empty-name"])
def test_a_vector_delete_on_a_large_table_stores_tight_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rung: str, empty_name: bool
) -> None:
    """The undo images of the 334k-slot sample grew from 48.3 to 55.3 MiB when nobody had searched the table."""
    from test_scripts.test_vector_owner_draft import _open, _plan

    monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", 3)
    model = _open(tmp_path)
    try:
        if empty_name:
            xref = model.doc.get_new_xref()
            xref_set_key_exact(model.doc, 1, "U1", "[ 11 / 44 ]")
            model.doc.update_object(xref, "<<>>")
        if rung == "file":
            model.set_file_rung_latch(model.get_active_session_id(), True)
        token, plan = _plan(model)
        written: list[bytes] = []
        real = fitz.mupdf.pdf_write_document
        spaced: list[int] = []

        def watched(pdf, out, opts):
            spaced.append(int(opts.do_pretty))
            return real(pdf, out, opts)

        monkeypatch.setattr(fitz.mupdf, "pdf_write_document", watched)
        real_save = doc_bytes._save_to_path

        def saved(doc, path, **options):
            real_save(doc, path, **options)
            written.append(Path(path).read_bytes())

        monkeypatch.setattr(doc_bytes, "_save_to_path", saved)
        assert model.record_vector_delete(plan, token) is not None, model.last_object_op_refusal
        if rung == "ram":
            assert spaced == ([1, 1] if empty_name else [0, 0])
        else:
            assert len(written) == 2
            assert all((b"/Type /Catalog" in data) is empty_name for data in written)
        if empty_name:
            assert "11 / 44" in xref_object_exact(model.doc, 1)
            model.command_manager.undo()
            assert "11 / 44" in xref_object_exact(model.doc, 1)
    finally:
        model.close()


def test_a_vector_delete_goes_on_when_the_search_runs_out_of_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The search only saves space: without its answer the images are written spaced, as for any unsearched table."""
    from test_scripts.test_vector_owner_draft import _open, _plan

    monkeypatch.setattr(doc_bytes, "MAX_NAME_SCAN_SLOTS", 3)
    model = _open(tmp_path)
    asked: list[int] = []

    def exhausted(_doc, *_args):
        asked.append(1)
        raise MemoryError
        yield b""

    monkeypatch.setattr(doc_bytes, "printed_objects", exhausted)
    try:
        token, plan = _plan(model)
        assert model.record_vector_delete(plan, token) is not None, model.last_object_op_refusal
        assert asked == [1]
    finally:
        model.close()
