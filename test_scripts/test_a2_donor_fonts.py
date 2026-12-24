"""Typed characters the document has no glyph for: taken from the installed
face the document was set in, or refused.  Never from another face."""
from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from model.pdf_model import PDFModel
from model.text_commit import donor_fonts, system_faces
from model.text_commit.dto import FontResourceAction, TextCommitSettings
from model.text_commit.fonts import DocumentFontRegistry
from model.text_commit.same_face import read_face
from test_scripts import a2_paragraph_fixtures as fx
from test_scripts.test_a2_wiring import _command, _hit, _preview, _streams
from utils.pdf_object_source import xref_object_exact, xref_set_key_exact

TYPED = "測"  # in the face, on no page of the fixture


@pytest.fixture
def fonts_dir(tmp_path, monkeypatch) -> Path:
    """The only place fonts are installed in; empty until a test fills it."""
    place = tmp_path / "fonts"
    place.mkdir()
    monkeypatch.setattr(system_faces, "font_directories", lambda: [place])
    monkeypatch.setattr(system_faces, "_index", None)
    monkeypatch.setattr(system_faces, "_proven", {})
    return place


@pytest.fixture
def opened(tmp_path):
    models: list[PDFModel] = []

    def _open(shape: str = "acrobat", change=None) -> PDFModel:
        path = tmp_path / f"{shape}{len(models)}.pdf"
        with fx.build(fx.list_page(), shape) as doc:
            if change is not None:
                change(doc)
            doc.save(str(path))
        model = PDFModel(text_commit_settings=TextCommitSettings(preview="plan", paragraph_grouping=True))
        model.open_pdf(str(path))
        model.ensure_page_index_built(1)
        models.append(model)
        return model

    yield _open
    for model in models:
        model.close()


def _wanted(model: PDFModel) -> str:
    assert TYPED not in "".join(p.text for p in model.block_manager.get_paragraphs(0))
    return _hit(model)[1].text.replace("設計送審", f"設計{TYPED}送審")


def _texts(model: PDFModel) -> list[str]:
    return [p.text for p in model.block_manager.get_paragraphs(0)]


def _page_dict(model: PDFModel) -> str:
    return donor_fonts.page_text(model.doc, model.doc[0])


def _fonts(model: PDFModel) -> dict[str, str]:
    return {f[4]: f[3] for f in model.doc.get_page_fonts(0)}


# ------------------------------------------------------------------- the face


def test_a_subset_finds_its_own_face(fonts_dir) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    with fx.build(fx.list_page()) as doc:
        subset = read_face(doc, DocumentFontRegistry(doc).page_capabilities(doc[0])["F2"])
    face = system_faces.installed_face(subset)
    assert face is not None and face.gid(TYPED) == fx.GID[TYPED]
    assert face.gid("\u0e01") is None  # not in the face: no glyph, not .notdef
    small = face.subset([fx.GID[TYPED]])
    assert small == face.subset([fx.GID[TYPED]])
    font = fitz.Font(fontbuffer=small)
    whole = fitz.Font(fontbuffer=fx.face(None))
    assert font.glyph_count == whole.glyph_count and len(small) < len(fx.face(None)) / 2


@pytest.mark.parametrize("case", ["none", "bent", "other_name", "not_embeddable", "no_subsetting", "garbage"])
def test_what_is_not_proven_is_not_used(fonts_dir, opened, case: str) -> None:
    data = {
        "none": None,
        "bent": fx.face(None, bend="設"),
        "other_name": fx.face(None, family="A2 Test Ming"),
        "not_embeddable": _with_fs_type(fx.face(None), 0x0002),
        "no_subsetting": _with_fs_type(fx.face(None), 0x0108),
        "garbage": b"\0\1\0\0" + b"\xff" * 400,
    }[case]
    if data is not None:
        (fonts_dir / "kai.ttf").write_bytes(data)
    model = opened()
    before, page = _streams(model), _page_dict(model)
    result = _preview(model, _wanted(model))
    assert result.plan_token is None or not result.plan_token.startswith("2r:")
    command = _command(model, _wanted(model))
    model.command_manager.execute(command)
    assert _streams(model) == before and _page_dict(model) == page


def _with_fs_type(data: bytes, value: int) -> bytes:
    from model.text_commit import sfnt

    slot = sfnt.read_directory(data).slot(b"OS/2")
    assert slot is not None
    return data[: slot.offset + 8] + value.to_bytes(2, "big") + data[slot.offset + 10 :]


# ------------------------------------------------------------ commit, undo, redo


@pytest.mark.parametrize("shape", ["acrobat", "word", "libreoffice", "skia", "latex"])
def test_commit_undo_redo(fonts_dir, opened, shape: str) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened(shape)
    wanted, before, page, fonts = _wanted(model), _streams(model), _page_dict(model), _fonts(model)
    shown = _preview(model, wanted)
    assert shown.plan_token is not None and shown.plan_token.startswith("2r:")
    command = _command(model, wanted, plan_token=shown.plan_token, requires_preview_token=True)
    model.command_manager.execute(command)
    assert wanted in _texts(model)
    added = set(_fonts(model)) - set(fonts)
    assert added == {"FD0"} and _fonts(model)["FD0"].endswith("+A2TestKai")
    actions = {o.resource_name: o.action for o in command.outcome.font_outcomes}
    assert actions["FD0"] == FontResourceAction.VALIDATED_FACE_EMBEDDED
    after, page_after = _streams(model), _page_dict(model)
    assert model.command_manager.undo() is True
    assert _streams(model) == before and _page_dict(model) == page and _fonts(model) == fonts
    assert model.command_manager.redo() is True
    assert _streams(model) == after and _page_dict(model) == page_after
    assert wanted in _texts(model)


def test_the_glyph_is_the_faces_own(fonts_dir, opened) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    model.command_manager.execute(_command(model, _wanted(model)))
    ((_x, _y, gid),) = [
        (c[2][0], c[2][1], c[1])
        for span in model.doc[0].get_texttrace() for c in span["chars"] if chr(c[0]) == TYPED
    ]
    assert gid == fx.GID[TYPED]


def test_a_further_edit_beside_it_adds_only_what_is_new(fonts_dir, opened) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    model.command_manager.execute(_command(model, _wanted(model)))
    first = _streams(model)
    text = _hit(model)[1].text
    command = _command(model, text.replace(TYPED, TYPED + "試" + TYPED))
    model.command_manager.execute(command)
    assert command.outcome is not None and TYPED + "試" + TYPED in _hit(model)[1].text
    assert set(_fonts(model)) == {"F1", "F2", "FD0", "FD1"}
    assert model.command_manager.undo() is True and _streams(model) == first
    assert model.command_manager.undo() is True and set(_fonts(model)) == {"F1", "F2"}


@pytest.mark.parametrize("where", ["shared", "inherited", "shared_font_table"])
def test_a_table_other_pages_use_is_left_alone(fonts_dir, opened, where: str) -> None:
    def share(doc: fitz.Document) -> None:
        text = doc.xref_get_key(doc[0].xref, "Resources")[1]
        table = doc.get_new_xref()
        if where == "shared_font_table":
            doc.update_object(table, doc.xref_get_key(doc[0].xref, "Resources/Font")[1])
            doc.xref_set_key(doc[0].xref, "Resources/Font", f"{table} 0 R")
            doc.new_page()
            doc.xref_set_key(doc[1].xref, "Resources", f"<</Font {table} 0 R>>")
            return
        doc.update_object(table, text)
        doc.new_page()
        if where == "shared":
            for page in doc:
                doc.xref_set_key(page.xref, "Resources", f"{table} 0 R")
            return
        parent = int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0])
        doc.xref_set_key(parent, "Resources", f"{table} 0 R")
        for page in doc:
            doc.xref_set_key(page.xref, "Resources", "null")

    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened(change=share)
    other = [f[4] for f in model.doc.get_page_fonts(1)]
    page = _page_dict(model)
    model.command_manager.execute(_command(model, _wanted(model)))
    assert "FD0" in _fonts(model) and [f[4] for f in model.doc.get_page_fonts(1)] == other
    assert model.command_manager.undo() is True
    assert _page_dict(model) == page and "FD0" not in _fonts(model)


@pytest.mark.parametrize("when", ["committed", "undone"])
def test_a_save_in_between_keeps_undo_and_redo(fonts_dir, opened, tmp_path, when: str) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    wanted, before = _wanted(model), _streams(model)
    model.command_manager.execute(_command(model, wanted))
    after = _streams(model)
    if when == "undone":
        assert model.command_manager.undo() is True
    model.save_as(str(tmp_path / "saved.pdf"))
    if when == "committed":
        assert model.command_manager.undo() is True
        assert _streams(model) == before and set(_fonts(model)) == {"F1", "F2"}
    # the face may be gone by now: redo has its own copy of the glyphs
    (fonts_dir / "kai.ttf").unlink()
    assert model.command_manager.redo() is True
    assert _streams(model) == after and "FD0" in _fonts(model) and wanted in _texts(model)
    assert model.command_manager.undo() is True
    assert _streams(model) == before and set(_fonts(model)) == {"F1", "F2"}


def _note(doc: fitz.Document) -> None:
    note = doc[0].add_text_annot((60, 60), "hi")
    doc.xref_set_key(note.xref, "AP", "null")
    doc.xref_set_key(note.xref, "Rect", "[60 600 340 780]")


def test_a_note_on_the_page_does_not_block_undo(fonts_dir, opened) -> None:
    """MuPDF reports another box for the note until the page is drawn again."""
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened(change=_note)
    history, states = model.command_manager, [(_streams(model), _page_dict(model))]
    for wanted in (lambda: _wanted(model), *[
        lambda: _hit(model)[1].text.replace(TYPED, TYPED * 2, 1)
    ] * 2):
        history.execute(_command(model, wanted()))
        states.append((_streams(model), _page_dict(model)))
        assert states[-1] != states[-2]
    for state in states[-2::-1]:
        assert history.undo() is True
        assert (_streams(model), _page_dict(model)) == state
    for state in states[1:]:
        assert history.redo() is True
        assert (_streams(model), _page_dict(model)) == state


def _odd_names(doc: fitz.Document) -> None:
    """A name PyMuPDF's own ``xref_set_key`` would turn into ``/OddA``."""
    xref_set_key_exact(doc, doc[0].xref, "PieceInfo", "<</Odd#5Cu0041<</Private/B#5Cu0042>>>>")


def test_no_other_name_of_the_page_is_rewritten(fonts_dir, opened) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened(change=_odd_names)
    odd, before = r"/Odd\u0041", _exact_page(model)
    assert odd in before
    model.command_manager.execute(_command(model, _wanted(model)))
    assert "FD0" in _fonts(model)
    after = _exact_page(model)
    assert odd in after and r"/B\u0042" in after
    assert model.command_manager.undo() is True
    assert _exact_page(model) == before
    assert model.command_manager.redo() is True
    assert _exact_page(model) == after


def _exact_page(model: PDFModel) -> str:
    return xref_object_exact(model.doc, model.doc[0].xref)


def test_undo_refuses_a_page_someone_else_changed(fonts_dir, opened) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    model.command_manager.execute(_command(model, _wanted(model)))
    doc = model.doc
    doc.xref_set_key(doc[0].xref, "Resources/ExtGState/G3/ca", "0.5")
    after, page = _streams(model), _page_dict(model)
    assert model.command_manager.undo() is False
    assert _streams(model) == after and _page_dict(model) == page


def test_a_failed_commit_takes_the_font_out_again(fonts_dir, opened, monkeypatch) -> None:
    from model.text_commit import tier2r

    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    before, page = _streams(model), _page_dict(model)
    monkeypatch.setattr(tier2r, "_verify_live", lambda *_a: "refuted")
    model.command_manager.execute(_command(model, _wanted(model)))
    assert _streams(model) == before and _page_dict(model) == page
    assert not model.command_manager.can_undo()


def test_the_saved_file_shows_it_elsewhere(fonts_dir, opened, tmp_path) -> None:
    (fonts_dir / "kai.ttf").write_bytes(fx.face(None))
    model = opened()
    wanted = _wanted(model)
    model.command_manager.execute(_command(model, wanted))
    target = tmp_path / "saved.pdf"
    model.save_as(str(target))
    (fonts_dir / "kai.ttf").unlink()
    with fitz.open(str(target)) as doc:
        assert TYPED in doc[0].get_text()
        name, _ext, kind, data = doc.extract_font(
            next(f[0] for f in doc.get_page_fonts(0) if f[4] == "FD0")
        )
        assert name.endswith("A2TestKai") and kind == "Type0" and data
