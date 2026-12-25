"""U4: synthetic PDFs whose forms are shared, nested and transformed, written byte by byte (no PyMuPDF, no product code).

A twin is a :class:`Spec`.  The EXPECTED document of an edit is built from the same spec with the edited occurrence given
its own hand-written form, so the oracle's reference never went through the code under test."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mul(first: Matrix, then: Matrix) -> Matrix:
    a, b, c, d, e, f = first
    p, q, r, s, t, u = then
    return (a * p + b * r, a * q + b * s, c * p + d * r, c * q + d * s, e * p + f * r + t, e * q + f * s + u)


def turn(degrees: float, scale: float = 1.0, tx: float = 0.0, ty: float = 0.0) -> Matrix:
    c, s = math.cos(math.radians(degrees)) * scale, math.sin(math.radians(degrees)) * scale
    return (c, s, -s, c, tx, ty)


def symbol(*, skip: tuple[int, ...] = (), shift: dict[int, tuple[float, float]] | None = None, text: str = "ABAB") -> bytes:
    """The leaf: three paths (rows 0, 1, 2) and one show.  ``shift`` moves a row in form space."""
    shift = shift or {}
    out = [b"0 0 0 RG 1 w"]
    for row, (state, shape) in enumerate((
        ("", lambda x, y: f"{x + 10:.9f} {y + 10:.9f} m {x + 50:.9f} {y + 10:.9f} l S"),
        ("0.6 0 0 RG 2 w", lambda x, y: f"{x + 10:.9f} {y + 20:.9f} 30 15 re S"),
        ("0 0.4 0.8 rg", lambda x, y: f"{x + 60:.9f} {y + 10:.9f} 20 20 re f"),
    )):
        out.append(state.encode())
        if row not in skip:
            out.append(shape(*shift.get(row, (0.0, 0.0))).encode())
    out.append(f"0 g BT /F1 12 Tf 10 60 Td ({text}) Tj ET".encode())
    return b"\n".join(out)


@dataclass(frozen=True)
class Form:
    content: bytes
    matrix: Matrix = IDENTITY
    bbox: tuple[float, float, float, float] = (0, 0, 120, 90)
    forms: tuple[str, ...] = ()  # names its /Resources /XObject holds
    extra: str = ""
    own_resources: bool = True


@dataclass(frozen=True)
class Page:
    content: bytes
    extra: str = ""  # /Rotate, /CropBox, /UserUnit ...
    inherit: bool = False  # /Resources come from the /Pages node
    shares_contents_with: int | None = None
    annot_form: str | None = None


@dataclass(frozen=True)
class Spec:
    pages: tuple[Page, ...]
    forms: dict[str, Form] = field(default_factory=dict)
    trailer: str = ""

    def with_form(self, name: str, form: Form, *, page: int | None = None, old: bytes = b"", new: bytes = b"") -> Spec:
        """A copy with one more form, and ``old`` -> ``new`` (once) in a page's content."""
        forms = {**self.forms, name: form}
        pages = list(self.pages)
        if page is not None:
            assert pages[page].content.count(old) >= 1
            pages = [  # a page that shared the edited page's stream keeps the old content
                replace(p, content=self.pages[page].content, shares_contents_with=None) if p.shares_contents_with == page else p
                for p in pages
            ]
            pages[page] = replace(pages[page], content=pages[page].content.replace(old, new, 1), shares_contents_with=None)
        return Spec(tuple(pages), forms, self.trailer)

    def build(self) -> bytes:
        """The file.  Every form of the spec is in every page's /XObject; forms list their own."""
        objects: list[bytes] = []

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        def stream(head: str, data: bytes) -> bytes:
            return f"<<{head} /Length {len(data)}>>\nstream\n".encode("latin-1") + data + b"\nendstream"

        catalog, tree = add(b""), add(b"")
        font = add(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>")
        numbers = {name: add(b"") for name in self.forms}

        def resources(names: tuple[str, ...]) -> str:
            entries = "".join(f"/{n} {numbers[n]} 0 R" for n in names)
            return f"<</Font<</F1 {font} 0 R>>/XObject<<{entries}>>>>"

        for name, form in self.forms.items():
            matrix = " ".join(f"{v:.9f}" for v in form.matrix)
            box = " ".join(f"{v:g}" for v in form.bbox)
            res = f"/Resources {resources(form.forms)}" if form.own_resources else ""
            objects[numbers[name] - 1] = stream(
                f"/Type/XObject/Subtype/Form/BBox[{box}]/Matrix[{matrix}]{res}{form.extra}", form.content
            )
        everything = add(resources(tuple(self.forms)).encode())
        kids: list[int] = []
        contents: list[int] = []
        for page in self.pages:
            shared = page.shares_contents_with
            contents.append(contents[shared] if shared is not None else add(stream("", page.content)))
            own = "" if page.inherit else f"/Resources {everything} 0 R"
            annots = ""
            if page.annot_form is not None:
                annot = add(
                    f"<</Type/Annot/Subtype/Stamp/F 4/Rect[300 40 420 130]/AP<</N {numbers[page.annot_form]} 0 R>>>>".encode()
                )
                annots = f"/Annots[{annot} 0 R]"
            kids.append(add(
                f"<</Type/Page/Parent {tree} 0 R/MediaBox[0 0 500 400]{own}/Contents {contents[-1]} 0 R{annots}{page.extra}>>".encode()
            ))
        objects[catalog - 1] = f"<</Type/Catalog/Pages {tree} 0 R>>".encode()
        inherited = f"/Resources {everything} 0 R" if any(page.inherit for page in self.pages) else ""
        objects[tree - 1] = (
            f"<</Type/Pages/Count {len(kids)}{inherited}/Kids[{' '.join(f'{k} 0 R' for k in kids)}]>>".encode()
        )
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for number, body in enumerate(objects, 1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
        start = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
        out += f"trailer\n<</Size {len(objects) + 1}/Root {catalog} 0 R{self.trailer}>>\nstartxref\n{start}\n%%EOF\n".encode()
        return bytes(out)


def cm(matrix: Matrix) -> bytes:
    return " ".join(f"{v:.9f}" for v in matrix).encode() + b" cm"


def do(matrix: Matrix, name: str = "Sym") -> bytes:
    return b"q " + cm(matrix) + b" /" + name.encode() + b" Do Q"


BACKGROUND = b"0.8 0.9 1 rg 5 5 60 30 re f\n0 0 0 RG 0.5 w 0 200 m 500 200 l S\n"


@dataclass(frozen=True)
class Case:
    """A twin, the occurrence to edit, and how to write the expected document of an edit of its leaf."""

    name: str
    spec: Spec
    occurrence: int  # index into walk_page(...).occurrences of page 0
    page_ctm: Matrix  # leaf form space -> page user space, by construction
    expected_calls: int  # occurrences page 0 paints

    def expected(self, leaf: bytes) -> bytes:
        return _EXPECT[self.name](self.spec, leaf).build()


SMALL = turn(0, 1.0, 40, 40)
PLACED: dict[str, tuple[Matrix, Matrix]] = {  # name -> (cm at the edited Do, form /Matrix)
    "twice_on_a_page": (SMALL, IDENTITY),
    "rotated_scaled": (turn(30, 1.4, 150, 60), (0.5, 0, 0, 2, 7, -3)),
    "sheared": ((1.1, 0.2, 0.5, 0.9, 60, 50), IDENTITY),
    "mirrored": ((-1.2, 0, 0, 1.2, 250, 50), IDENTITY),
    "quarter_turn": (turn(90, 1.3, 180, 50), IDENTITY),
    "scaled_matrix": (turn(0, 1.5, 40, 50), (0.8, 0, 0, 0.8, 5, 5)),
    "tiny_units": ((0.02, 0, 0, 0.02, 50, 50), (60, 0, 0, 60, 0, 0)),
}


def _simple(name: str) -> Case:
    at, matrix = PLACED[name]
    content = BACKGROUND + do(at) + b"\n" + do(turn(0, 1.0, 300, 230))
    spec = Spec((Page(content), Page(BACKGROUND + do(turn(0, 1.0, 100, 100)))), {"Sym": Form(symbol(), matrix)})
    return Case(name, spec, 0, mul(matrix, at), 2)


def _expect_simple(spec: Spec, leaf: bytes) -> Spec:
    return spec.with_form("New", replace(spec.forms["Sym"], content=leaf), page=0, old=b"/Sym Do", new=b"/New Do")


def _frame() -> Case:
    at = turn(0, 1.0, 120, 90)
    page = Page(BACKGROUND + do(at) + b"\n" + do(turn(0, 1, 260, 220)), extra="/Rotate 90/CropBox[30 20 470 380]/UserUnit 2")
    return Case("rotated_page", Spec((page, page), {"Sym": Form(symbol())}), 0, at, 2)


def _inherited() -> Case:
    at = turn(0, 1.0, 60, 50)
    spec = Spec(
        (Page(BACKGROUND + do(at), inherit=True), Page(b"", inherit=True, shares_contents_with=0), Page(do(at), annot_form="Sym")),
        {"Sym": Form(symbol())},
    )
    return Case("inherited_and_shared_contents", spec, 0, at, 1)


OUTER_AT, INNER_AT = turn(15, 1.1, 40, 40), turn(-15, 0.8, 130, 60)


def _nested() -> Case:
    """page -> Outer (twice) -> Sym (twice); the edit is the second Sym of the first Outer."""
    outer = Form(do(turn(0, 0.8, 5, 5)) + b"\n" + do(INNER_AT), bbox=(0, 0, 260, 180), forms=("Sym",))
    page = Page(BACKGROUND + do(OUTER_AT, "Outer") + b"\n" + do(turn(0, 0.7, 260, 215), "Outer"))
    spec = Spec((page, page), {"Sym": Form(symbol()), "Outer": outer})
    # paint order: Outer, Sym, Sym, Outer, Sym, Sym
    return Case("nested", spec, 2, mul(INNER_AT, OUTER_AT), 6)


def _expect_nested(spec: Spec, leaf: bytes) -> Spec:
    outer = spec.forms["Outer"]
    head, tail = outer.content.rsplit(b"/Sym Do", 1)
    new_outer = replace(outer, content=head + b"/New Do" + tail, forms=("Sym", "New"))
    return spec.with_form("New", replace(spec.forms["Sym"], content=leaf)).with_form(
        "NewOuter", new_outer, page=0, old=b"/Outer Do", new=b"/NewOuter Do"
    )


CASES: tuple[Case, ...] = (*(_simple(name) for name in PLACED), _frame(), _inherited(), _nested())
_EXPECT = {case.name: _expect_simple for case in CASES} | {"nested": _expect_nested}
