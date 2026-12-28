"""The managed OCR text layer of a page: one versioned ``/AMAMOCR`` Form XObject (A4).

Everything here works on a plain ``fitz.Document``: no session, no history, no Qt.  ``model.ocr_history`` decides WHEN a
layer is taken off a page and put back; this module only knows HOW.

The page with its layer attached::

    page  /Contents  [ CALL  <the base /Contents entries> ]
          /Resources PRIVATE            (copy of the effective base resources + /XObject /AMAMOCR FORM)
    CALL  "/AMAMOCR BMC q /AMAMOCR Do Q EMC", dictionary key /AMAMOCR << /V 1 /Name /AMAMOCR /Form FORM
          /Contents <the base value> /Resources <the base value> >>
    FORM  the invisible text (3 Tr) with its own fonts, dictionary key /AMAMOCR << /V 1 /Digest (..) /Meta STREAM >>

* The base values are stored in CALL as PDF objects (deep copies, never printed and parsed: that loses a reference's
  generation number and an empty name), so a save that renumbers the file renumbers them too, and
  :func:`detach` puts back exactly the object the page had: a page fingerprint, a Tier 0 / Tier 1 plan or a page-graph
  snapshot taken on the base page stays valid whatever happened to the OCR.
* CALL comes first: whatever graphics state the base content leaves behind (an unbalanced ``q``, a changed CTM) cannot
  move the OCR text, and the call restores the state it found.
* FORM, its fonts and CALL are never changed after they were written.  A new version, or a new base, gets new objects.
* CALL keeps the base objects reachable.  A writer that changes the page's ``/Contents`` with the layer on it (a vector
  delete does, on its private draft) calls :func:`settle` before the document is used, or what it removed stays in the
  file.
* The page's own two keys are written in place, last, so a loaded ``fitz.Page`` sees them and a failure before them
  leaves the page as it was.
* The base ``/Resources`` and ``/Contents`` objects are never written: another page may share them.
* Every position is in PDF user space, like the operators: a page another program crops keeps its layer, in its place on
  the paper, and a redaction still finds the text it covers.

A layer is managed only while everything :func:`detach` would drop is what we wrote (``_verified``): the text, the call,
the Form's own box, and nothing but ``q`` in front of it.  One another program changed is ordinary content: no reader
here reports it and nothing takes it off or replaces it.  The page may get a managed layer beside it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import fitz

from model.text_commit.transforms import UnsupportedPageGeometryError, page_visual_frame
from utils.pdf_object_source import xref_object_exact

logger = logging.getLogger(__name__)

MARK = "AMAMOCR"
VERSION = 1

# The last operator of every layer: one blank far outside the page.  MuPDF groups neighbouring glyphs into blocks, so
# without it the last OCR line and the first native line could become one block.  See ``text_block.extract_page_entry``.
SENTINEL_ORIGIN = (-30000.0, -30000.0)
_SENTINEL_FONT = "AMAMend"
_SENTINEL = f"BT 1 0 0 1 {SENTINEL_ORIGIN[0]:g} {SENTINEL_ORIGIN[1]:g} Tm /{_SENTINEL_FONT} 1 Tf 3 Tr ( ) Tj ET\n".encode()
_SENTINEL_FONT_OBJECT = "<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"

_REF = re.compile(r"(?<![\d.])(\d+)\s+\d+\s+R(?![A-Za-z0-9])")
_FONT_MAX_OBJECTS = 64
_INHERIT_MAX_DEPTH = 64

Rect4 = tuple[float, float, float, float]


class OcrLayerError(RuntimeError):
    """The layer cannot be attached to, or taken off, this page; the page was not changed."""


@dataclass(frozen=True)
class LayerSpan:
    """One recognised string: its operators and the area it covers (PDF user space)."""

    rect: Rect4
    text: str
    ops: bytes
    area: Rect4 | None = None  # of a rewritten line: the area it was recognised in; ``rect`` is that and the ink


@dataclass(frozen=True)
class LayerFont:
    """A font as plain text: ``objects[0]`` is the font, ``%k%`` stands for a reference to ``objects[k]``."""

    name: str
    objects: tuple[str, ...]


@dataclass(frozen=True)
class OcrLayer:
    """One accepted recognition of one page.  Holds no xref, so it can be written into any copy of the page."""

    spans: tuple[LayerSpan, ...]
    fonts: tuple[LayerFont, ...]
    bbox: Rect4
    digest: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not self.digest:
            object.__setattr__(self, "digest", _digest(self.meta(), self.stream()))

    def stream(self) -> bytes:
        return b"".join(span.ops for span in self.spans) + _SENTINEL

    def meta(self) -> bytes:
        return json.dumps(
            {
                "v": VERSION,
                "bbox": self.bbox,
                "spans": [[*s.rect, s.text, len(s.ops), *([s.area] if s.area else [])] for s in self.spans],
                "fonts": [[font.name, *font.objects] for font in self.fonts],
            },
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")

    def without(self, rects: Sequence[Rect4]) -> OcrLayer | None:
        """This layer minus every span one of ``rects`` (PDF user space) touches: itself when none is, ``None`` when
        nothing is left."""
        kept = tuple(span for span in self.spans if not any(_touch(span.rect, rect) for rect in rects))
        if len(kept) == len(self.spans):
            return self
        return replace(self, spans=kept, digest="") if kept else None

    def with_span(self, index: int, other: OcrLayer | None) -> OcrLayer | None:
        """This layer with span ``index`` replaced by the spans of ``other`` (``None``: dropped); ``None`` when nothing is
        left.  The recognised area stays covered, so a later redaction of it still finds the line."""
        area = self.spans[index].area or self.spans[index].rect
        new = () if other is None else tuple(replace(s, rect=_union(area, s.rect), area=area) for s in other.spans)
        spans = (*self.spans[:index], *new, *self.spans[index + 1:])
        if not spans:
            return None
        fonts = {font.name: font for font in self.fonts}
        for font in () if other is None else other.fonts:
            if fonts.setdefault(font.name, font) != font:
                raise OcrLayerError(f"two different fonts are named {font.name}")
        return OcrLayer(spans, tuple(fonts.values()), self.bbox if other is None else _union(self.bbox, other.bbox))

    def span_at(self, x: float, y: float) -> int | None:
        """The smallest span over a point of PDF user space; of equal ones the last."""
        over = [(_area(s.rect), -i) for i, s in enumerate(self.spans) if _holds(s.rect, x, y)]
        return -min(over)[1] if over else None


@dataclass(frozen=True)
class LayerRef:
    """Where a verified layer sits in one document."""

    call_xref: int
    form_xref: int
    name: str
    digest: str
    form_gen: int = 0  # not 0 only after another program wrote the Form over a freed number


def _digest(meta: bytes, stream: bytes) -> str:
    return hashlib.sha256(len(meta).to_bytes(8, "big") + meta + stream).hexdigest()


def _touch(a: Rect4, b: Rect4) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ------------------------------------------------------------------ MuPDF objects


def _pdf(doc: fitz.Document) -> Any:
    if doc.is_closed or not doc.is_pdf:
        raise OcrLayerError("not an open PDF")
    return fitz._as_pdf_document(doc)


def _load(pdf: Any, xref: int) -> Any:
    return fitz.mupdf.pdf_load_object(pdf, xref)


def _parse(pdf: Any, text: str) -> Any:
    mupdf = fitz.mupdf
    stream = mupdf.fz_open_buffer(mupdf.fz_new_buffer_from_copied_data(text.encode("ascii")))
    return mupdf.pdf_parse_stm_obj(pdf, stream, mupdf.PdfLexbuf(mupdf.PDF_LEXBUF_SMALL))


def _reference(pdf: Any, xref: int, generation: int = 0) -> Any:
    """A reference to an object WE made (generation 0) or whose generation is known.  MuPDF ignores a wrong one, other
    readers find nothing there."""
    return fitz.mupdf.pdf_new_indirect(pdf, xref, generation)


def _own(obj: Any) -> Any:
    """``obj`` for a second place in the file: a reference as it is, a direct value as a copy that shares nothing."""
    return fitz.mupdf.pdf_deep_copy_obj(obj) if obj.m_internal else obj


def _absent(obj: Any) -> bool:
    return not obj.m_internal or bool(fitz.mupdf.pdf_is_null(obj))


def _put(obj: Any, key: str, value: Any) -> None:
    """``value`` under ``key``, in place; an absent value removes the key instead of storing a null."""
    if _absent(value) and not fitz.mupdf.pdf_is_indirect(value):
        fitz.mupdf.pdf_dict_dels(obj, key)
    else:
        fitz.mupdf.pdf_dict_puts(obj, key, value)


def _get(obj: Any, key: str) -> Any:
    return fitz.mupdf.pdf_dict_gets(obj, key)


def _content_items(value: Any) -> list[Any]:
    """The entries of a ``/Contents`` value: a stream, an array, a reference to either, or nothing."""
    mupdf = fitz.mupdf
    if _absent(value):
        return []
    if mupdf.pdf_is_array(value):
        return [mupdf.pdf_array_get(value, i) for i in range(mupdf.pdf_array_len(value))]
    return [value]


def _array(pdf: Any, items: Sequence[Any]) -> Any:
    array = fitz.mupdf.pdf_new_array(pdf, max(1, len(items)))
    for item in items:
        fitz.mupdf.pdf_array_push(array, item)
    return array


def _inherited(page: Any, key: str) -> Any:
    """``key`` of the page, or of the nearest page-tree ancestor that has it."""
    node = page
    for _depth in range(_INHERIT_MAX_DEPTH):
        value = _get(node, key)
        if not _absent(value):
            return value
        node = _get(node, "Parent")
        if _absent(node):
            break
    return value


def _own_dict(pdf: Any, value: Any) -> Any:
    """A new direct dictionary with the entries of ``value`` (a dictionary, a reference to one, or nothing).  Direct
    values below it are copies too: MuPDF writes a direct table in place."""
    mupdf = fitz.mupdf
    if mupdf.pdf_is_dict(value):
        return _own(_resolved(value))
    return mupdf.pdf_new_dict(pdf, 4)


def _resources_with(pdf: Any, effective: Any, name: str, form: Any) -> Any:
    resources = _own_dict(pdf, effective)
    xobjects = _own_dict(pdf, _get(resources, "XObject"))
    fitz.mupdf.pdf_dict_puts(xobjects, name, form)
    fitz.mupdf.pdf_dict_puts(resources, "XObject", xobjects)
    return resources


def _resources_without(pdf: Any, resources: Any, name: str) -> Any:
    out = _own_dict(pdf, resources)
    xobjects = _own_dict(pdf, _get(out, "XObject"))
    fitz.mupdf.pdf_dict_dels(xobjects, name)
    if fitz.mupdf.pdf_dict_len(xobjects):
        fitz.mupdf.pdf_dict_puts(out, "XObject", xobjects)
    else:
        fitz.mupdf.pdf_dict_dels(out, "XObject")
    return out


def _new_object(doc: fitz.Document, text: str, stream: bytes | None = None) -> int:
    xref = doc.get_new_xref()
    doc.update_object(xref, text)
    if stream is not None:
        doc.update_stream(xref, stream)
    return int(xref)


# ------------------------------------------------------------------ a page of its own

# The tables of /Resources MuPDF adds a name to when it inserts text, an image or a Form.
_GROWING = ("Font", "XObject")


def _tables(pdf: Any, page_xref: int, base: Any = None) -> dict[str, int]:
    """The objects a content append on this page writes in place: its /Contents array, the object its /Resources sit in
    (the page itself, an object of their own or a page-tree node) and the font and XObject tables that have their own.
    ``base``: a layer's marker dictionary; then those of the page as it is without that layer."""
    mupdf = fitz.mupdf
    page = _load(pdf, page_xref)
    out: dict[str, int] = {}
    own = page if base is None else base
    contents = _get(own, "Contents")
    if mupdf.pdf_is_indirect(contents) and mupdf.pdf_is_array(contents):
        out["Contents"] = mupdf.pdf_to_num(contents)
    node, number = page, page_xref
    for _depth in range(_INHERIT_MAX_DEPTH):
        resources = _get(own if node is page else node, "Resources")
        if mupdf.pdf_is_dict(resources):
            out["Resources"] = mupdf.pdf_to_num(resources) if mupdf.pdf_is_indirect(resources) else number
            for key in _GROWING:
                table = _get(resources, key)
                if mupdf.pdf_is_indirect(table) and mupdf.pdf_is_dict(table):
                    out[key] = mupdf.pdf_to_num(table)
            break
        parent = _get(node, "Parent")
        if not mupdf.pdf_is_dict(parent):
            break
        node, number = parent, mupdf.pdf_to_num(parent)
    return out


def isolate(doc: fitz.Document, page_index: int) -> bool:
    """Give the page its own /Contents array and resource tables where another page uses the same objects.

    MuPDF appends to them in place, so without this what is added to one page appears on the other.  The shared objects
    are not written, no content stream is copied, and a page that shares nothing is not touched.  A page with a layer
    counts with what the layer's call keeps too: that is what the page shows again when the layer comes off."""
    pdf = _pdf(doc)
    page_xref = int(doc.page_xref(page_index))
    mine = _tables(pdf, page_xref)
    used: set[int] = set()
    for index in range(len(doc)):
        other = int(doc.page_xref(index))
        if other != page_xref:
            used.update(_tables(pdf, other).values())
            for found in _marked(doc, other):
                used.update(_tables(pdf, other, found.link).values())
    shared = {key for key, number in mine.items() if number in used}
    if not shared:
        return False
    page = _load(pdf, page_xref)
    old_contents, old_resources = _get(page, "Contents"), _get(page, "Resources")
    contents, resources = old_contents, old_resources
    if "Contents" in shared:
        contents = _array(pdf, _content_items(old_contents))
    if shared - {"Contents"}:
        resources = _own_dict(pdf, _inherited(page, "Resources"))
        for key in _GROWING:
            table = _get(resources, key)
            if fitz.mupdf.pdf_is_dict(table):
                fitz.mupdf.pdf_dict_puts(resources, key, _own_dict(pdf, table))
    _write_page_keys(page, contents, resources, old_contents, old_resources)
    return True


# ------------------------------------------------------------------ finding a layer


@dataclass
class _Found:
    ref: LayerRef
    index: int  # position of CALL in the page's /Contents
    items: list[Any]
    link: Any  # CALL's marker dictionary
    base_contents: Any
    base_resources: Any


def _marked(doc: fitz.Document, page_xref: int) -> Iterator[_Found]:
    """Everything on the page that carries our markers, ours or not.  Never by a remembered number."""
    mupdf = fitz.mupdf
    page = _load(_pdf(doc), page_xref)
    if not mupdf.pdf_is_dict(page):
        return
    items = _content_items(_get(page, "Contents"))
    for index, item in enumerate(items):
        if not mupdf.pdf_is_indirect(item):
            continue
        link = _get(item, MARK)
        if not mupdf.pdf_is_dict(link) or mupdf.pdf_to_int(_get(link, "V")) != VERSION:
            continue
        form = _get(link, "Form")
        name = mupdf.pdf_to_name(_get(link, "Name"))
        mark = _get(form, MARK)
        if not name or not mupdf.pdf_is_indirect(form) or not mupdf.pdf_is_dict(mark):
            continue
        used = _get(_get(_inherited(page, "Resources"), "XObject"), name)
        if not mupdf.pdf_is_indirect(used) or mupdf.pdf_to_num(used) != mupdf.pdf_to_num(form):
            continue
        ref = LayerRef(
            mupdf.pdf_to_num(item),
            mupdf.pdf_to_num(form),
            name,
            mupdf.pdf_to_text_string(_get(mark, "Digest")),
            mupdf.pdf_to_gen(form),
        )
        yield _Found(ref, index, items, link, _get(link, "Contents"), _get(link, "Resources"))


def _verified(doc: fitz.Document, found: _Found) -> OcrLayer | None:
    """The layer as data when it is still exactly what we wrote and stands where taking it off and putting it back
    changes nothing; else ``None``.  The one test every reader and writer uses."""
    mupdf = fitz.mupdf
    ref = found.ref
    try:
        if bytes(doc.xref_stream(ref.call_xref) or b"") != _call_stream(ref.name):
            raise ValueError("call")
        for item in found.items[: found.index]:  # a ``q`` is neutral; anything else may move the text or draw before it
            if set(bytes(doc.xref_stream(mupdf.pdf_to_num(item)) or b"").split()) - {b"q"}:
                raise ValueError("content before the layer")
        form = _load(_pdf(doc), ref.form_xref)
        meta = bytes(doc.xref_stream(mupdf.pdf_to_num(_get(_get(form, MARK), "Meta"))) or b"")
        stream = bytes(doc.xref_stream(ref.form_xref) or b"")
        if _digest(meta, stream) != ref.digest:
            raise ValueError("digest")
        layer = _from_meta(meta, stream)
        if layer.meta() != meta or layer.stream() != stream:
            raise ValueError("form")
        box = [mupdf.pdf_to_real(n) for n in _content_items(_get(form, "BBox"))]
        fonts = _get(_get(form, "Resources"), "Font")
        names = {mupdf.pdf_to_name(mupdf.pdf_dict_get_key(fonts, i)) for i in range(mupdf.pdf_dict_len(fonts))}
        if (
            not _absent(_get(form, "Matrix"))
            or not _absent(_get(form, "OC"))
            or len(box) != 4
            or any(abs(a - b) > max(0.01, 1e-6 * abs(b)) for a, b in zip(box, layer.bbox))
            or names != {font.name for font in layer.fonts} | {_SENTINEL_FONT}
        ):
            raise ValueError("form dictionary")
        return layer
    except Exception as exc:  # noqa: BLE001 - file content: anything malformed means "not managed"
        logger.info("the OCR layer at object %s does not verify (%s); left as ordinary content", ref.call_xref, exc)
        return None


def _locate(doc: fitz.Document, page_xref: int) -> tuple[_Found, OcrLayer] | None:
    """The page's managed layer."""
    for found in _marked(doc, page_xref):
        layer = _verified(doc, found)
        if layer is not None:
            return found, layer
    return None


def find(doc: fitz.Document, page_xref: int) -> LayerRef | None:
    """Where the page's managed layer is; ``None`` when it has none."""
    located = _locate(doc, page_xref)
    return None if located is None else located[0].ref


def read(doc: fitz.Document, page_xref: int) -> OcrLayer | None:
    """The page's managed layer as data; ``None`` when it has none."""
    located = _locate(doc, page_xref)
    return None if located is None else located[1]


def _rect4(x0: Any, y0: Any, x1: Any, y1: Any) -> Rect4:
    return (float(x0), float(y0), float(x1), float(y1))


def _from_meta(meta: bytes, stream: bytes) -> OcrLayer:
    data = json.loads(meta)
    if data["v"] != VERSION:
        raise ValueError("version")
    spans: list[LayerSpan] = []
    pos = 0
    for x0, y0, x1, y1, text, length, *area in data["spans"]:
        if type(length) is not int or length < 0 or pos + length > len(stream):
            raise ValueError("span length")
        rect = _rect4(x0, y0, x1, y1)
        spans.append(LayerSpan(rect, str(text), stream[pos : pos + length], _rect4(*area[0]) if area else None))
        pos += length
    if not spans:
        raise ValueError("empty")
    fonts = tuple(LayerFont(str(name), tuple(str(o) for o in objects)) for name, *objects in data["fonts"])
    x0, y0, x1, y1 = (float(v) for v in data["bbox"])
    return OcrLayer(tuple(spans), fonts, (x0, y0, x1, y1))


# ------------------------------------------------------------------ attach / detach


def user_space(page: fitz.Page) -> fitz.Matrix | None:
    """Unrotated page space (what ``get_text`` reports) -> PDF user space; ``None`` when it cannot be proven."""
    try:
        return ~page_visual_frame(page).base
    except UnsupportedPageGeometryError:
        return None


def to_user(rect: Any, matrix: fitz.Matrix) -> Rect4:
    return _rounded(tuple(fitz.Rect(rect) * matrix))


def _free_name(xobjects: Any) -> str:
    name, n = MARK, 0
    while not _absent(_get(xobjects, name)):
        n += 1
        name = f"{MARK}{n}"
    return name


def _write_form(doc: fitz.Document, layer: OcrLayer) -> int:
    fonts = []
    for font in (*layer.fonts, LayerFont(_SENTINEL_FONT, (_SENTINEL_FONT_OBJECT,))):
        numbers = [int(doc.get_new_xref()) for _ in font.objects]
        links = {f"%{i}%": f"{number} 0 R" for i, number in enumerate(numbers)}
        for number, text in zip(numbers, font.objects):
            for mark, link in links.items():
                text = text.replace(mark, link)
            doc.update_object(number, text)
        fonts.append(f"/{font.name} {numbers[0]} 0 R")
    meta = _new_object(doc, "<<>>", layer.meta())
    box = " ".join(f"{v:.3f}" for v in layer.bbox)
    return _new_object(
        doc,
        f"<</Type/XObject/Subtype/Form/BBox[{box}]/Resources<</Font<<{' '.join(fonts)}>>>>"
        f"/{MARK}<</V {VERSION}/Digest({layer.digest})/Meta {meta} 0 R>>>>",
        layer.stream(),
    )


def _call_stream(name: str) -> bytes:
    return f"/{MARK} BMC\nq\n/{name} Do\nQ\nEMC\n".encode("ascii")


def _write_call(doc: fitz.Document, name: str, form: Any, contents: Any, resources: Any) -> int:
    xref = _new_object(doc, f"<</{MARK}<</V {VERSION}/Name/{name}>>>>", _call_stream(name))
    link = _get(_load(_pdf(doc), xref), MARK)
    for key, value in (("Form", form), ("Contents", contents), ("Resources", resources)):
        if value.m_internal:
            fitz.mupdf.pdf_dict_puts(link, key, _own(value))
    return xref


def attach(doc: fitz.Document, page_xref: int, layer: OcrLayer, *, reuse: LayerRef | None = None) -> LayerRef:
    """Put ``layer`` on a page that has no managed one.  ``reuse``: the ref :func:`detach` returned in this same document, so an
    unchanged version keeps its Form.  A failure leaves the page's two keys as they were."""
    if find(doc, page_xref) is not None:
        raise OcrLayerError("the page already has an OCR layer")
    form_xref, form_gen = (
        (reuse.form_xref, reuse.form_gen)
        if reuse is not None and reuse.digest == layer.digest
        else (_write_form(doc, layer), 0)
    )
    pdf = _pdf(doc)
    page = _load(pdf, page_xref)
    effective = _inherited(page, "Resources")
    name = _free_name(_get(effective, "XObject"))
    form = _reference(pdf, form_xref, form_gen)
    old_contents, old_resources = _get(page, "Contents"), _get(page, "Resources")
    call_xref = _write_call(doc, name, form, old_contents, old_resources)
    private = int(doc.get_new_xref())
    fitz.mupdf.pdf_update_object(pdf, private, _resources_with(pdf, effective, name, form))
    resources = _reference(pdf, private)
    contents = _array(pdf, [_reference(pdf, call_xref), *_content_items(old_contents)])
    _write_page_keys(page, contents, resources, old_contents, old_resources)
    return LayerRef(call_xref, form_xref, name, layer.digest, form_gen)


def _write_page_keys(page: Any, contents: Any, resources: Any, old_contents: Any, old_resources: Any) -> None:
    try:
        _put(page, "Resources", resources)
        _put(page, "Contents", contents)
    except BaseException:
        _put(page, "Contents", old_contents)
        _put(page, "Resources", old_resources)
        raise


def _base_values(doc: fitz.Document, page: Any, found: _Found) -> tuple[Any, Any, bool]:
    """The page's ``/Contents`` and ``/Resources`` without the layer (copies), and whether those are the stored ones.

    The stored base values, verbatim, for every key nobody changed since the attach; otherwise what is there now minus
    the layer's own entry, so a write that came in while the layer was attached is kept."""
    pdf = _pdf(doc)
    rest = [item for i, item in enumerate(found.items) if i != found.index]
    stored = _content_items(found.base_contents)
    same = found.index == 0 and _same_items(rest, stored)
    contents = _own(found.base_contents) if same else _array(pdf, rest)
    now = _inherited(page, "Resources")
    parent_resources = found.base_resources
    if _absent(parent_resources):
        parent = _get(page, "Parent")
        parent_resources = parent if _absent(parent) else _inherited(parent, "Resources")
    form = _get(found.link, "Form")
    attached = _resources_with(pdf, parent_resources, found.ref.name, form)
    if fitz.mupdf.pdf_objcmp(_resolved(now), attached) == 0:
        return contents, _own(found.base_resources), same
    return contents, _resources_without(pdf, now, found.ref.name), False


def _same_items(a: Sequence[Any], b: Sequence[Any]) -> bool:
    return len(a) == len(b) and all(fitz.mupdf.pdf_objcmp(x, y) == 0 for x, y in zip(a, b))


def _resolved(obj: Any) -> Any:
    return fitz.mupdf.pdf_resolve_indirect_chain(obj)


def detach(doc: fitz.Document, page_xref: int) -> LayerRef | None:
    """Take the page's managed layer off; ``None`` when it has none.  The page is then the base page, byte for byte."""
    located = _locate(doc, page_xref)
    if located is None:
        return None
    found = located[0]
    page = _load(_pdf(doc), page_xref)
    contents, resources, _stored = _base_values(doc, page, found)
    _write_page_keys(page, contents, resources, _get(page, "Contents"), _get(page, "Resources"))
    return found.ref


def settle(doc: fitz.Document, page_xref: int, *, floor: int = 0) -> bool:
    """Make the layer on the page keep the base values the page has NOW; ``False`` when it already does (no write).

    CALL refers to the base ``/Contents`` and ``/Resources``.  After a write past the attached layer it would hold the
    replaced objects reachable, so no garbage collection at save could drop them.  The page gets a new CALL in the same
    place (the old one may be another page's too); Form, page resources and everything the page draws stay as they
    are.  ``floor``: new objects get numbers from there on.

    A marked call that is not ours any more keeps nothing alive either: it loses its two base values, which nobody reads,
    in place.  What it draws, its number and its place stay, so page snapshots and stream patches still fit."""
    released = False
    for foreign in _marked(doc, page_xref):
        if _verified(doc, foreign) is None:
            for key in ("Contents", "Resources"):
                if fitz.mupdf.pdf_dict_gets(foreign.link, key).m_internal:
                    fitz.mupdf.pdf_dict_dels(foreign.link, key)
                    released = True
    located = _locate(doc, page_xref)
    if located is None:
        return released
    found = located[0]
    pdf = _pdf(doc)
    page = _load(pdf, page_xref)
    contents, resources, stored = _base_values(doc, page, found)
    if stored:
        return released
    pad(doc, floor)
    call = _reference(pdf, _write_call(doc, found.ref.name, _get(found.link, "Form"), contents, resources))
    items = [call if index == found.index else item for index, item in enumerate(found.items)]
    old_contents, old_resources = _get(page, "Contents"), _get(page, "Resources")
    _write_page_keys(page, _array(pdf, items), old_resources, old_contents, old_resources)
    return True


def forget_strings(doc: fitz.Document, page_index: int) -> None:
    """A redaction just rewrote what the page draws, a Form that is not managed included.  Such a Form still names the
    recognised strings as data (``/Meta``): its marker goes, so the removed text is not in the saved file."""
    ref = find(doc, doc.page_xref(page_index))
    for xref, *_rest in doc.get_page_xobjects(page_index):
        form = _load(_pdf(doc), int(xref))
        if (ref is None or ref.form_xref != int(xref)) and not _absent(_get(form, MARK)):
            fitz.mupdf.pdf_dict_dels(form, MARK)


def pad(doc: fitz.Document, floor: int) -> None:
    while int(doc.xref_length()) < floor:
        doc.get_new_xref()


def base_page_text(doc: fitz.Document, page_xref: int) -> str:
    """The page object's exact source as it reads without the managed layer.  Reads only."""
    located = _locate(doc, page_xref)
    if located is None:
        return xref_object_exact(doc, page_xref)
    found = located[0]
    page = _load(_pdf(doc), page_xref)
    contents, resources, _stored = _base_values(doc, page, found)
    copy = fitz.mupdf.pdf_copy_dict(page)
    _put(copy, "Contents", contents)
    _put(copy, "Resources", resources)
    return bytes(fitz.mupdf.fz_buffer_extract_copy(fitz.JM_object_to_buffer(copy, 0, 0))).decode("ascii")


@contextmanager
def without_layer(doc: fitz.Document, page_xref: int) -> Iterator[None]:
    """The base page inside the block, for a private document no session tracks (an optimizer copy)."""
    layer = read(doc, page_xref)
    if layer is None:
        yield
        return
    ref = detach(doc, page_xref)
    try:
        yield
    finally:
        attach(doc, page_xref, layer, reuse=ref)


class OcrTextNotWritable(OcrLayerError):
    """No built-in font has these characters (``args[0]``); nothing was changed."""


# ------------------------------------------------------------------ building a layer

# What ``Page.insert_text`` writes for one line: an optional turn, the origin, font and size.
_NUM = rb"(-?[\d.]+)"
_PLACED = re.compile(
    rb"\s*q\s+BT\s+(?:" + rb"\s+".join([_NUM] * 6) + rb"\s+cm\s+)?1 0 0 1 " + _NUM + rb" " + _NUM + rb" Tm\s+/\S+ " + _NUM + rb" Tf "
)


def placement(span: LayerSpan) -> tuple[fitz.Point, float, int]:
    """``(baseline origin in PDF user space, size, rotation)`` a span was written with."""
    found = _PLACED.match(span.ops)
    if found is None:
        raise OcrLayerError("the OCR line was not written by this program's text writer")
    turn = fitz.Matrix(*(float(v) for v in found.groups()[:6])) if found[1] is not None else fitz.Matrix(1, 1)
    angle = round(math.degrees(math.atan2(turn.b, turn.a))) % 360
    return fitz.Point(float(found[7]), float(found[8])) * turn, float(found[9]), angle


def _font_record(doc: fitz.Document, name: str, xref: int) -> LayerFont:
    order, texts = [xref], []
    for number in order:  # grows while it is walked
        text = xref_object_exact(doc, number, compressed=True)
        if doc.xref_is_stream(number) or "%" in text:
            raise OcrLayerError(f"font {name} is not a plain built-in font")
        for match in _REF.finditer(text):
            if int(match[1]) not in order:
                order.append(int(match[1]))
        if len(order) > _FONT_MAX_OBJECTS:
            raise OcrLayerError(f"font {name} is too large")
        texts.append(_REF.sub(lambda m: f"%{order.index(int(m[1]))}%", text))
    return LayerFont(name, tuple(texts))


def scratch_page(doc: fitz.Document, page_xref: int) -> fitz.Document:
    """A blank one-page document with the page's boxes, rotation and user unit."""
    source = _load(_pdf(doc), page_xref)
    seed = fitz.open()
    try:
        seed.new_page()
        target = seed.page_xref(0)
        for key in ("MediaBox", "CropBox", "Rotate", "UserUnit"):
            value = _get(source, key) if key == "UserUnit" else _inherited(source, key)
            if _absent(value):
                continue
            items = _content_items(value)
            numbers = " ".join(f"{fitz.mupdf.pdf_to_real(n):.6f}".rstrip("0").rstrip(".") for n in items)
            _put(_load(_pdf(seed), target), key, _parse(_pdf(seed), f"[{numbers}]" if key.endswith("Box") else numbers))
        return fitz.open("pdf", seed.tobytes())
    finally:
        seed.close()


def build(
    doc: fitz.Document, page_xref: int, spans: Sequence[Any], insert: Callable[[fitz.Page, Any], tuple[str, Rect4] | None]
) -> OcrLayer | None:
    """The layer for ``spans``, or ``None`` when none of them can be written.  Reads ``doc``, writes only a scratch page.

    ``insert(page, span)`` writes one span on the scratch page with the application's own text writer and returns its
    text and area (unrotated page space), or ``None`` when it skipped the span."""
    scratch = scratch_page(doc, page_xref)
    try:
        page = scratch[0]
        matrix = user_space(page) or ~page.transformation_matrix
        written: list[tuple[str, Rect4, bytes]] = []
        for span in spans:
            before = set(page.get_contents())
            done = insert(page, span)
            if done is None:
                continue
            ops = b"".join((scratch.xref_stream(x) or b"") + b"\n" for x in page.get_contents() if x not in before)
            written.append((*done, ops))
        if not written:
            return None
        ink = _ink_rects(page, [ops.count(b"TJ") for _text, _rect, ops in written])
        fonts = tuple(_font_record(scratch, str(f[4]), int(f[0])) for f in page.get_fonts(full=True))
        layer_spans = tuple(
            LayerSpan(to_user(rect if drawn is None else _union(rect, drawn), matrix), text, ops)
            for (text, rect, ops), drawn in zip(written, ink)
        )
        return OcrLayer(layer_spans, fonts, _form_box(page, layer_spans))
    finally:
        scratch.close()


def _ink_rects(page: fitz.Page, shows: list[int]) -> list[Rect4 | None]:
    """Where each written span's glyphs really are: ``get_texttrace`` counts one ``seqno`` per show operator."""
    by_show: dict[int, Rect4] = {}
    for trace in page.get_texttrace():
        box = fitz.Rect(trace["bbox"])
        seqno = int(trace["seqno"])
        by_show[seqno] = tuple(box) if seqno not in by_show else _union(by_show[seqno], tuple(box))
    out: list[Rect4 | None] = []
    first = 0
    for count in shows:
        total: Rect4 | None = None
        for seqno in range(first, first + count):
            box4 = by_show.get(seqno)
            if box4 is not None:
                total = box4 if total is None else _union(total, box4)
        out.append(total)
        first += count
    return out


def _area(r: Rect4) -> float:
    return (r[2] - r[0]) * (r[3] - r[1])


def _holds(r: Rect4, x: float, y: float) -> bool:
    return r[0] <= x <= r[2] and r[1] <= y <= r[3]


def _union(a: Rect4, b: Rect4) -> Rect4:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _rounded(r: Rect4) -> Rect4:
    return (round(r[0], 3), round(r[1], 3), round(r[2], 3), round(r[3], 3))


def _form_box(page: fitz.Page, spans: Sequence[LayerSpan]) -> Rect4:
    """The Form's ``/BBox`` in PDF user space: the media box, wide enough for a string that runs over its edge."""
    media = page.mediabox
    reach = max(max(abs(v) for v in span.rect) for span in spans) + max(abs(v) for v in tuple(media))
    return _rounded((media.x0 - reach, media.y0 - reach, media.x1 + reach, media.y1 + reach))


__all__ = [
    "MARK",
    "SENTINEL_ORIGIN",
    "LayerRef",
    "LayerSpan",
    "OcrTextNotWritable",
    "OcrLayer",
    "OcrLayerError",
    "attach",
    "base_page_text",
    "build",
    "placement",
    "detach",
    "find",
    "forget_strings",
    "isolate",
    "pad",
    "read",
    "settle",
    "to_user",
    "user_space",
    "without_layer",
]
