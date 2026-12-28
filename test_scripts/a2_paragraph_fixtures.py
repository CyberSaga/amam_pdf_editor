"""Synthetic documents for the Tier 2R tests (plans/paragraph-grouping-reflow.md).

The faces are built here with fontTools, so no font file is committed: a full
face and a subset cut from it that keeps the glyph ids.  Every glyph is a
different set of bars, so a wrong glyph is visible in a raster and in the glyph
program alike.  The same paragraph can be written in the stream shapes of five
producers; the geometry of :func:`list_page` is the measured geometry of the
plan's reference file (section 2).
"""
from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache

import fitz
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

UPM = 1000
ASCENT, DESCENT = 820, -204

CJK = (
    "請標廠商依照文件範本點表設計送審資料核對現場設備位置並於會議後七日內提交修正版本給業主確認"
    "包含測試樣第一二三四五六項決議事進度落後說明圖面檢查合格施工單元完成"
)
CJK_MARKS = "，。、；：（）「」"
LATIN = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
LATIN_MARKS = " .,;:()-/%"


def _unique(chars: str) -> str:
    return "".join(dict.fromkeys(chars))


FULL_CHARS = _unique(LATIN_MARKS + LATIN + CJK_MARKS + CJK)
GID = {char: at + 1 for at, char in enumerate(FULL_CHARS)}


def advance(char: str) -> int:
    """Advance in 1/1000 em: full width for CJK, a few classes for Latin."""
    if ord(char) > 0x2000:
        return 1000
    if char in " .,;:()-/ijl":
        return 278
    if char in "mwMW":
        return 833
    return 500


def _bars(char: str, pen: TTGlyphPen) -> None:
    """A glyph made of a baseline bar and up to 8 bars that spell its id."""
    if char == " ":
        return
    width = advance(char)
    left, right = 40, width - 40
    if char in "，。、；：.,;:":
        # Marks: small ink at the lower left, as in Chinese typography.
        boxes = [(left, -80, left + 90 + 10 * (GID[char] % 9), 90)]
    else:
        gid = GID[char]
        boxes = [(left, 0, right, 60)]
        step = (right - left) // 8
        for bit in range(8):
            if gid >> bit & 1:
                x = left + bit * step
                boxes.append((x, 100, x + max(20, step - 12), 700))
        boxes.append((left, 740, left + (right - left) * (gid % 7 + 2) // 9, 790))
    for x0, y0, x1, y1 in boxes:
        pen.moveTo((x0, y0))
        pen.lineTo((x0, y1))
        pen.lineTo((x1, y1))
        pen.lineTo((x1, y0))
        pen.closePath()


@lru_cache(maxsize=None)
def face(chars: str | None = None, family: str = "A2 Test Kai", bend: str = "") -> bytes:
    """A TrueType face with every glyph id of :data:`GID`.

    ``chars``: only these keep their outline (a subset with the ids retained).
    ``bend``: characters whose outline is drawn differently (a forged face).
    """
    keep = set(FULL_CHARS if chars is None else chars)
    order = [".notdef"] + [f"g{at:04d}" for at in range(1, len(FULL_CHARS) + 1)]
    glyphs = {}
    metrics = {".notdef": (500, 0)}
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((450, 700))
    pen.lineTo((450, 0))
    pen.closePath()
    glyphs[".notdef"] = pen.glyph()
    for char in FULL_CHARS:
        name = f"g{GID[char]:04d}"
        pen = TTGlyphPen(None)
        if char in keep:
            _bars(char, pen)
            if char in bend:
                pen.moveTo((60, 300))
                pen.lineTo((60, 340))
                pen.lineTo((200, 340))
                pen.lineTo((200, 300))
                pen.closePath()
        glyphs[name] = pen.glyph()
        metrics[name] = (advance(char), 40 if char != " " else 0)
    builder = FontBuilder(UPM, isTTF=True)
    builder.setupGlyphOrder(order)
    builder.setupCharacterMap({ord(c): f"g{GID[c]:04d}" for c in FULL_CHARS if c in keep})
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(metrics)
    builder.setupHorizontalHeader(ascent=ASCENT, descent=DESCENT, lineGap=204)
    builder.setupNameTable({"familyName": family, "styleName": "Regular"})
    builder.setupOS2(
        sTypoAscender=ASCENT, sTypoDescender=DESCENT, usWinAscent=ASCENT,
        usWinDescent=-DESCENT, fsType=8,
    )
    builder.setupPost()
    builder.font["head"].created = builder.font["head"].modified = 3600000000
    builder.font.recalcTimestamp = False
    out = io.BytesIO()
    builder.save(out)
    return out.getvalue()


# ================================================================== document


@dataclass(frozen=True)
class Run:
    """Text of one font at one place of a line; the fixture's unit of paint."""

    text: str
    x: float
    y: float  # PDF user space
    size: float = 14.04
    font: str = "auto"  # "auto": F1 for Latin, F2 for CJK
    tc: float = 0.0
    #: Kerns (1/1000 em) after each character, by position.
    kerns: tuple[tuple[int, float], ...] = ()
    mcid: int | None = None
    color: str = "0 g"

    @property
    def resource(self) -> str:
        if self.font != "auto":
            return self.font
        return "F2" if any(ord(c) > 0x2000 for c in self.text) else "F1"

    @property
    def width(self) -> float:
        natural = sum(advance(c) for c in self.text) / 1000.0 * self.size
        spacing = self.tc * len(self.text)
        kerned = sum(value for at, value in self.kerns if at < len(self.text) - 1)
        return natural + spacing - kerned / 1000.0 * self.size


def split_scripts(text: str) -> list[str]:
    """Cut a line where the script changes: producers switch fonts there."""
    parts: list[str] = []
    for char in text:
        wide = ord(char) > 0x2000
        if parts and (ord(parts[-1][-1]) > 0x2000) == wide:
            parts[-1] += char
        else:
            parts.append(char)
    return parts


def line_runs(
    text: str, x: float, y: float, *, size: float = 14.04, right: float | None = None,
    mcid: int | None = None, color: str = "0 g",
) -> list[Run]:
    """One line of mixed text.  ``right``: justify to that edge.

    Justification widens CJK/CJK pairs only, through kerns, as the reference
    file does.
    """
    parts = split_scripts(text)
    natural = sum(advance(c) for c in text) / 1000.0 * size
    pairs = sum(
        max(0, sum(1 for a, b in zip(p, p[1:]) if ord(a) > 0x2000 and ord(b) > 0x2000))
        for p in parts
    )
    extra = 0.0
    if right is not None and pairs:
        extra = (right - x - natural) / pairs
    out: list[Run] = []
    for part in parts:
        kerns = ()
        if extra and ord(part[0]) > 0x2000:
            kerns = tuple((at, -extra / size * 1000.0) for at in range(len(part) - 1))
        run = Run(part, x, y, size, kerns=kerns, mcid=mcid, color=color)
        out.append(run)
        x += run.width
    return out


def _codes(run: Run, start: int, end: int) -> str:
    if run.resource.startswith("F2") or run.resource.startswith("FD"):
        return "<" + "".join(f"{GID[c]:04X}" for c in run.text[start:end]) + ">"
    escaped = "".join("\\" + c if c in "()\\" else c for c in run.text[start:end])
    return f"({escaped})"


def _array(run: Run) -> str:
    out = "["
    start = 0
    for at, kern in run.kerns:
        if at >= len(run.text) - 1:
            continue
        out += _codes(run, start, at + 1) + _num(kern)
        start = at + 1
    return out + _codes(run, start, len(run.text)) + "]"


def _num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


@dataclass
class PageSpec:
    """What a fixture page holds, before a producer writes it."""

    runs: list[Run] = field(default_factory=list)
    #: Raw operators painted before the text.
    under: str = ""
    clip: tuple[float, float, float, float] = (0, 0, 595.56, 842.04)
    width: float = 595.56
    height: float = 842.04


def acrobat_stream(spec: PageSpec) -> str:
    """One ``q … re W* n … BT … ET Q`` per show, each with an absolute ``Tm``."""
    out = [spec.under]
    for run in spec.runs:
        if run.mcid is not None:
            out.append(f"/Span<</MCID {run.mcid}/Lang(zh-TW)>>BDC ")
        x0, y0, x1, y1 = spec.clip
        out.append(f"q {_num(x0)} {_num(y0)} {_num(x1 - x0)} {_num(y1 - y0)} re W* n ")
        tc = f" {_num(run.tc)} Tc" if run.tc else ""
        out.append(
            f"{run.color} 0 G BT{tc}/{run.resource} {_num(run.size)} Tf "
            f"1 0 0 1 {_num(run.x)} {_num(run.y)} Tm {_array(run)}TJ ET Q "
        )
        if run.mcid is not None:
            out.append("EMC ")
    return "".join(out)


def word_stream(spec: PageSpec) -> str:
    """Word's own export: colours inside ``BT``, fake bold by ``2 Tr``."""
    out = [spec.under]
    for run in spec.runs:
        mcid = f"/P <</MCID {run.mcid}>> BDC " if run.mcid is not None else ""
        end = " EMC " if run.mcid is not None else ""
        x0, y0, x1, y1 = spec.clip
        clip = f"{_num(x0)} {_num(y0)} {_num(x1 - x0)} {_num(y1 - y0)} re\nW* n\n"
        bold = "2 Tr 0.40114 w\n" if run.font.endswith("b") else ""
        tc = f"{_num(run.tc)} Tc" if run.tc else ""
        out.append(
            f"{mcid}q\n{clip}BT\n/{run.resource.rstrip('b')} {_num(run.size)} Tf\n"
            f"1 0 0 1 {_num(run.x)} {_num(run.y)} Tm\n{bold}{run.color}\n0 G\n{tc}"
            f"{_array(run)} TJ\nET\nQ\n{end}"
        )
    return "".join(out)


def libreoffice_stream(spec: PageSpec) -> str:
    """One text object per portion, placed by ``Td``."""
    out = [spec.under, "q 0 0 595.56 842.04 re W* n "]
    for run in spec.runs:
        out.append(
            f"q {run.color.replace('0 g', '0 0 0 rg')} BT {_num(run.x)} {_num(run.y)} Td "
            f"/{run.resource} {_num(run.size)} Tf{_array(run)}TJ ET Q "
        )
    out.append("Q ")
    return "".join(out)


def latex_stream(spec: PageSpec) -> str:
    """The whole page in one text object; every step is a relative ``Td``."""
    out = [spec.under, "BT "]
    x = y = 0.0
    font: tuple[str, float] | None = None
    for run in spec.runs:
        if font != (run.resource, run.size):
            font = (run.resource, run.size)
            out.append(f"/{run.resource} {_num(run.size)} Tf ")
        out.append(f"{_num(run.x - x)} {_num(run.y - y)} Td {_array(run)}TJ ")
        x += float(_num(run.x - x))
        y += float(_num(run.y - y))
    out.append("ET ")
    return "".join(out)


def skia_stream(spec: PageSpec) -> str:
    """Flipped page, scaled scope, one ``Tj`` per glyph after a ``Td``."""
    out = [spec.under, f"1 0 0 -1 0 {_num(spec.height)} cm "]
    for run in spec.runs:
        left, top = run.x, spec.height - run.y
        out.append(
            f"q .75 0 0 .75 {_num(left)} {_num(top)} cm /G3 gs BT /{run.resource} "
            f"{_num(run.size / 0.75)} Tf 1 0 0 -1 0 0 Tm "
        )
        kerns = dict(run.kerns)
        step = 0.0
        for at, char in enumerate(run.text):
            out.append(f"{_num(step)} 0 Td {_codes(run, at, at + 1)} Tj ")
            step = (
                advance(char) / 1000.0 * run.size
                - kerns.get(at, 0.0) / 1000.0 * run.size
            ) / 0.75
        out.append("ET Q ")
    return "".join(out)


SHAPES = {
    "acrobat": acrobat_stream,
    "word": word_stream,
    "libreoffice": libreoffice_stream,
    "latex": latex_stream,
    "skia": skia_stream,
}


def _stream(doc: fitz.Document, body: str, data: bytes) -> int:
    xref = doc.get_new_xref()
    doc.update_object(xref, body)
    doc.update_stream(xref, data)
    return xref


def _tounicode(pairs: Sequence[tuple[int, str]], digits: int) -> bytes:
    lines = "\n".join(
        f"<{code:0{digits}X}> <{char.encode('utf-16-be').hex().upper()}>" for code, char in pairs
    )
    space = "<00> <FF>" if digits == 2 else "<0000> <FFFF>"
    return (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CMapName /A2 def /CMapType 2 def\n"
        f"1 begincodespacerange {space} endcodespacerange\n"
        f"{len(pairs)} beginbfchar\n{lines}\nendbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode("ascii")


def add_type0(
    doc: fitz.Document, chars: str, name: str = "ABCDEF+A2TestKai", program: bytes | None = None
) -> int:
    """A Type0 / Identity-H font whose CIDs are the glyph ids."""
    data = program if program is not None else face(_unique(chars))
    file = _stream(doc, f"<</Length1 {len(data)}>>", data)
    descriptor = doc.get_new_xref()
    doc.update_object(
        descriptor,
        f"<</Type/FontDescriptor/FontName/{name}/Flags 4/FontBBox[0 -204 1000 820]"
        f"/ItalicAngle 0/Ascent {ASCENT}/Descent {DESCENT}/CapHeight 700/StemV 80"
        f"/FontFile2 {file} 0 R>>",
    )
    listed = sorted(_unique(chars), key=lambda c: GID[c])
    widths = "".join(f"{GID[c]}[{advance(c)}]" for c in listed)
    descendant = doc.get_new_xref()
    doc.update_object(
        descendant,
        f"<</Type/Font/Subtype/CIDFontType2/BaseFont/{name}/CIDSystemInfo"
        f"<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>/FontDescriptor {descriptor} 0 R"
        f"/DW 1000/W[{widths}]/CIDToGIDMap/Identity>>",
    )
    unicode_map = _stream(doc, "<<>>", _tounicode([(GID[c], c) for c in listed], 4))
    font = doc.get_new_xref()
    doc.update_object(
        font,
        f"<</Type/Font/Subtype/Type0/BaseFont/{name}/Encoding/Identity-H"
        f"/DescendantFonts[{descendant} 0 R]/ToUnicode {unicode_map} 0 R>>",
    )
    return font


def add_simple(doc: fitz.Document, chars: str) -> int:
    """A WinAnsi TrueType font for the Latin glyphs of the same face."""
    name = "ABCDEG+A2TestRoman"
    data = face(_unique(chars))
    file = _stream(doc, f"<</Length1 {len(data)}>>", data)
    descriptor = doc.get_new_xref()
    doc.update_object(
        descriptor,
        f"<</Type/FontDescriptor/FontName/{name}/Flags 32/FontBBox[0 -204 1000 820]"
        f"/ItalicAngle 0/Ascent {ASCENT}/Descent {DESCENT}/CapHeight 700/StemV 80"
        f"/FontFile2 {file} 0 R>>",
    )
    widths = " ".join(
        str(advance(chr(code)) if chr(code) in chars else 0) for code in range(32, 127)
    )
    font = doc.get_new_xref()
    doc.update_object(
        font,
        f"<</Type/Font/Subtype/TrueType/BaseFont/{name}/Encoding/WinAnsiEncoding"
        f"/FirstChar 32/LastChar 126/Widths[{widths}]/FontDescriptor {descriptor} 0 R>>",
    )
    return font


def _add_structure(
    doc: fitz.Document, page: fitz.Page, count: int, owners: dict[int, int] | None
) -> None:
    """A structure tree with one ``/P`` per paragraph of the page."""
    owners = owners or {}
    root, top = doc.get_new_xref(), doc.get_new_xref()
    doc.update_object(root, "<<>>")
    doc.update_object(top, "<<>>")
    element: dict[int, int] = {}
    for mcid in range(count):
        if owners.get(mcid, mcid) == mcid:
            element[mcid] = doc.get_new_xref()
            doc.update_object(element[mcid], "<<>>")
    for head, xref in element.items():
        kids = " ".join(str(m) for m in range(count) if owners.get(m, m) == head)
        doc.update_object(
            xref, f"<</Type/StructElem/S/P/P {top} 0 R/Pg {page.xref} 0 R/K[{kids}]>>"
        )
    parents = " ".join(f"{element[owners.get(m, m)]} 0 R" for m in range(count))
    doc.update_object(
        top,
        f"<</Type/StructElem/S/Document/P {root} 0 R"
        f"/K[{' '.join(f'{x} 0 R' for x in element.values())}]>>",
    )
    doc.update_object(
        root,
        f"<</Type/StructTreeRoot/K {top} 0 R"
        f"/ParentTree<</Nums[0[{parents}]]>>>>",
    )
    doc.xref_set_key(page.xref, "StructParents", "0")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")


def build(
    spec: PageSpec,
    shape: str = "acrobat",
    *,
    cjk_chars: str | None = None,
    latin_chars: str = LATIN + LATIN_MARKS,
    owners: dict[int, int] | None = None,
) -> fitz.Document:
    """Write ``spec`` as a one-page document in the stream shape of a producer.

    ``cjk_chars`` and ``latin_chars`` limit the glyphs of the two subsets
    (default: what the page shows, and all of Latin).  ``owners`` maps an MCID
    to the MCID whose paragraph element it shares (default: one element per
    MCID).
    """
    used = "".join(run.text for run in spec.runs)
    doc = fitz.open()
    page = doc.new_page(width=spec.width, height=spec.height)
    wide = cjk_chars if cjk_chars is not None else "".join(c for c in used if ord(c) > 0x2000)
    fonts = f"/F1 {add_simple(doc, latin_chars)} 0 R/F2 {add_type0(doc, wide or '一')} 0 R"
    doc.xref_set_key(
        page.xref, "Resources",
        f"<</Font<<{fonts}>>/ExtGState<</G3<</ca 1/BM/Normal>>>>>>",
    )
    if any(run.mcid is not None for run in spec.runs):
        _add_structure(doc, page, 1 + max(r.mcid for r in spec.runs if r.mcid is not None), owners)
    contents = _stream(doc, "<<>>", SHAPES[shape](spec).encode("latin-1"))
    doc.xref_set_key(page.xref, "Contents", f"{contents} 0 R")
    saved = doc.tobytes(garbage=0, no_new_id=True)
    doc.close()
    return fitz.open("pdf", saved)


# ================================================================== the page

HEIGHT = 842.04
LEFT, BODY, RIGHT, PITCH = 80.66, 104.66, 539.16, 21.0

ITEM_1 = (
    "請A標廠商依照C標文件範本設計送審資料，核對現場設備位置並於會",
    "議後七日內提交修正版本給業主確認，說明進度落後事項完成後送審",
    "資料核對合格。施工圖面檢查單。",
)
ITEM_2 = ("施工圖面檢查單元完成第三項決議事項。",)
#: Typed for 設計送審 in item 1, it makes the paragraph a line longer.
GROW = "設計" + "檢查" * 20 + "送審"


def list_page(*, justify: bool = True, tagged: bool = True) -> PageSpec:
    """The reference shape: heading, item 1 on three lines, item 2, heading.

    Page-space baselines of item 1 are 463.15 / 484.27 / 505.27.
    """
    runs: list[Run] = []
    base = 463.15
    mcid = 0

    def mark() -> int | None:
        nonlocal mcid
        mcid += 1
        return mcid if tagged else None

    runs += line_runs("六、決議事項", LEFT - 12, HEIGHT - (base - 30), mcid=mark())
    label = mark()
    runs.append(Run("1.", LEFT, HEIGHT - base, mcid=label))
    body = mark()
    for at, text in enumerate(ITEM_1):
        last = at == len(ITEM_1) - 1
        runs += line_runs(
            text, BODY, HEIGHT - (base + at * PITCH),
            right=RIGHT if justify and not last else None, mcid=body,
        )
        if at == 0:
            # MuPDF opens a block when a step passes 1.5 times the type size;
            # 21.12 does, 21.0 does not.  The label's line then stands alone
            # and lines 2 and 3 fuse with item 2, as in the reference file.
            base += 0.12
    label = mark()
    runs.append(Run("2.", LEFT, HEIGHT - (base + 3 * PITCH), mcid=label))
    runs += line_runs(ITEM_2[0], BODY, HEIGHT - (base + 3 * PITCH), mcid=mark())
    runs += line_runs("七、說明", LEFT - 12, HEIGHT - (base + 4 * PITCH + 12), mcid=mark())
    return PageSpec(runs)


def with_ops(doc: fitz.Document, before: bytes = b"", after: bytes = b"") -> fitz.Document:
    """The page with drawing operators around its text."""
    (xref,) = doc[0].get_contents()
    body = b"q " + before + b" Q\n" + doc.xref_stream(xref) + b"\nq " + after + b" Q"
    doc.update_stream(xref, body)
    return fitz.open("pdf", doc.tobytes(garbage=0, no_new_id=True))


def add_bare_note(doc: fitz.Document) -> None:
    """A sticky note on the page that nobody has drawn an appearance for."""
    note = doc[0].add_text_annot((60, 60), "hi")
    doc.xref_set_key(note.xref, "AP", "null")
    doc.xref_set_key(note.xref, "Rect", "[60 600 340 780]")


def struct_element(doc: fitz.Document, mcid: int) -> int:
    """The one paragraph (``/P``) structure element that owns marked content ``mcid`` alone."""
    (found,) = (
        x for x in range(1, doc.xref_length())
        if doc.xref_get_key(x, "S")[1] == "/P" and doc.xref_get_key(x, "K")[1] == f"[{mcid}]"
    )
    return found


def plain_page(paragraphs: Sequence[tuple[Sequence[str], float]], pitch: float = PITCH) -> PageSpec:
    """Ragged untagged paragraphs: ``(lines, page y of the first baseline)``."""
    runs: list[Run] = []
    for lines, base in paragraphs:
        for at, text in enumerate(lines):
            runs += line_runs(text, BODY, HEIGHT - (base + at * pitch))
    return PageSpec(runs)


def index_of(model):
    """The page 1 text index as a gesture sees it: a commit leaves the paragraph grouping to the next use."""
    model.ensure_page_index_built(1)
    return model.block_manager
