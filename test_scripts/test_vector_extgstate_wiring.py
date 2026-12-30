"""B7 drafts 6c commit 3 (plans/b7-drafts-6c-design.md 2.6, 9.1, 9.4, 9.6, C-4, C-6): the production wiring of the
ExtGState table.  One capture per page per published revision lives on the model; the scan request hands its table to
the in-process worker and to the child (job schema 2, rows + digest); click, plan, commit and the ink build run the
identity check instead of resolving again; every publish captures again on the new handle and keeps the derived
index only when the table digest is unchanged.

Expected picks come ONLY from the oracle (design section 4): the real page rendered as is and with the candidate row's
paint operator replaced by ``n``; the topmost row whose removal changes a pixel near the click (the probe's own
"near": the pixel square closer to the click than the tolerance) by at least ``probe.VISIBLE`` is the expected pick,
else nothing.  Pages are written byte by byte (``_raw_pdf``) so a repeated key such as ``/LW 4 /LW 16`` or a real
``/LC 1.0`` reaches the file as written.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import time
from pathlib import Path
from types import SimpleNamespace

import fitz
import numpy as np
import pytest
from fitz import mupdf
from PySide6.QtCore import QObject, Signal

from controller.vector_edit_coordinator import VectorEditCoordinator
from controller.worker_registry import get_registry
from model import doc_bytes
from model.object_op_refusal import ObjectOpRefusal
from model.object_requests import VectorSelectionQuery
from model.pdf_model import PDFModel
from model.vector_paths import index as vector_queries
from model.vector_paths import limits, probe, transport
from model.vector_paths.edit import plan_delete
from model.vector_paths.extgstate import (
    EMPTY_DIGEST,
    EMPTY_EXTGSTATE,
    ExtGStateAttestations,
    capture_extgstate,
    table_digest,
    table_rows,
)
from model.vector_paths.scan import scan_page
from src.object_probe import helper_main
from utils.pdf_object_source import xref_set_key_exact

pytestmark = pytest.mark.qt_serial  # the clock is only a wait-until deadline; serial keeps the guard honest

SIZE = 200.0
ZOOM = 4  # the probe's grid at a tolerance up to 6 pt
_KEEP: list = []

Row = tuple[str, str]  # (row text with "{P}" for its paint operator, the paint operator)


# ------------------------------------------------------------------------------------------------ fixtures


def _raw_pdf(pages: list[tuple[str, int]], streams: list[bytes], extra: tuple[str, ...] = ()) -> bytes:
    """Objects in order: 1 catalog, 2 page tree, ``extra`` (3, 4, ...), the content streams, the pages.  ``pages``:
    (inline resources text, ordinal of its content stream)."""
    first_stream = 3 + len(extra)
    first_page = first_stream + len(streams)
    kids = " ".join(f"{first_page + k} 0 R" for k in range(len(pages)))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()]
    objects += [text.encode("latin-1") for text in extra]
    objects += [b"<< /Length %d >>\nstream\n" % len(s) + s + b"\nendstream" for s in streams]
    objects += [
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {SIZE:g} {SIZE:g}] /Resources {resources} "
            f"/Contents {first_stream + ordinal} 0 R >>"
        ).encode("latin-1")
        for resources, ordinal in pages
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def _body(rows: tuple[Row, ...], off: int | None = None) -> bytes:
    return " ".join(text.replace("{P}", "n" if k == off else paint) for k, (text, paint) in enumerate(rows)).encode()


def _page_pdf(rows: tuple[Row, ...], resources: str, *, extra: tuple[str, ...] = (), off: int | None = None) -> bytes:
    return _raw_pdf([(resources, 0)], [_body(rows, off)], extra)


def _open(tmp_path: Path, data: bytes, name: str = "a.pdf") -> PDFModel:
    path = tmp_path / name
    path.write_bytes(data)
    model = PDFModel()
    model.open_pdf(str(path))
    _KEEP.append(model)
    return model


def _visual(user: tuple[float, float]) -> tuple[float, float]:
    return user[0], SIZE - user[1]


def _oracle(make, rows: tuple[Row, ...], user: tuple[float, float], tol: float, page: int = 0) -> int | None:
    """The topmost row whose paint replaced by ``n`` changes a pixel near the click by at least VISIBLE; else None.
    ``make(off)``: the PDF bytes with row ``off``'s paint replaced (``None``: as is)."""
    vx, vy = _visual(user)
    xs = np.arange(math.floor(ZOOM * (vx - tol)) - 2, math.floor(ZOOM * (vx + tol)) + 3, dtype=np.float64)
    ys = np.arange(math.floor(ZOOM * (vy - tol)) - 2, math.floor(ZOOM * (vy + tol)) + 3, dtype=np.float64)
    dx = np.maximum(np.maximum(xs / ZOOM - vx, vx - (xs + 1) / ZOOM), 0.0)
    dy = np.maximum(np.maximum(ys / ZOOM - vy, vy - (ys + 1) / ZOOM), 0.0)
    near = dx[None, :] ** 2 + dy[:, None] ** 2 < tol * tol

    def render(off: int | None) -> np.ndarray:
        with fitz.open(stream=make(off), filetype="pdf") as doc:
            pix = doc[page].get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM), colorspace=fitz.csRGB, alpha=False)
            rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : 3 * pix.width]
            rgb = rgb.reshape(pix.height, pix.width, 3).astype(np.int16)
        return rgb[int(ys[0]) : int(ys[-1]) + 1, int(xs[0]) : int(xs[-1]) + 1]

    here = render(None)
    for k in reversed(range(len(rows))):
        changed = (np.abs(here - render(k)) >= probe.VISIBLE).any(axis=2)
        if (changed & near).any():
            return k
    return None


def _click(model: PDFModel, user: tuple[float, float], tol: float, page: int = 1):
    vx, vy = _visual(user)
    return model.vector_select(VectorSelectionQuery(page, (vx, vy, vx, vy), tol, "click", "replace"))


def _picked(model: PDFModel) -> int | None:
    mask = model.vector_selection_mask()
    if mask is None:
        return None
    rows = np.flatnonzero(mask).tolist()
    assert len(rows) <= 1
    return rows[0] if rows else None


def _drain(qapp, coordinator: VectorEditCoordinator, until, timeout_s: float = 90.0) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        qapp.processEvents()
        if until() and not coordinator.busy:
            qapp.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("the coordinator did not answer")


def _scan(qapp, model: PDFModel, page: int = 1, *, in_process: bool = True, runner=None):
    """The production scan request: ``VectorEditCoordinator.ensure_index`` reads the page from the model on this
    thread, the worker or the child scans; the index is installed as the controller installs it."""
    coordinator = VectorEditCoordinator(SimpleNamespace(model=model), in_process=in_process, runner=runner)
    done: list = []
    refused: list = []
    coordinator.index_done.connect(lambda p, index: done.append((p, index)))
    coordinator.index_refused.connect(lambda p, code: refused.append((p, code)))
    revision = model.published_revision()
    assert coordinator.ensure_index(page) is True
    _drain(qapp, coordinator, lambda: bool(done or refused))
    assert refused == [] and len(done) == 1
    index = done[0][1]
    assert model.install_vector_index(page, index, expected_revision=revision)
    return index


@pytest.fixture(autouse=True)
def _admission_open():
    get_registry().open_admission()
    yield
    get_registry().open_admission()
    while _KEEP:
        try:
            _KEEP.pop().close()
        except Exception:  # noqa: BLE001 - teardown only
            pass


def _fresh_capture(doc: fitz.Document, page: int = 0, *, serialized: bool = False, attestations=None):
    return capture_extgstate(
        doc, doc[page].xref, attestations=attestations if attestations is not None else ExtGStateAttestations(),
        serialized=serialized,
    )


def _same_index(a, b) -> None:
    for name in ("paths", "cubics", "segments", "blocks", "streams", "dots", "pens", "pen_id", "paints", "paint_id", "clips"):
        assert getattr(a, name).tobytes() == getattr(b, name).tobytes(), name
    assert a.stream_digests == b.stream_digests
    assert dict(a.extgstate) == dict(b.extgstate)
    assert bytes(a.extgstate_digest) == bytes(b.extgstate_digest)


# ------------------------------------------------------------------------------------------------ R4


GS_LINE_ROWS: tuple[Row, ...] = (
    ("q /GS1 gs 0 0 0 RG 20 100 m 180 100 l {P} Q", "S"),
    ("1 0 0 rg 150 150 30 30 re {P}", "f"),
)
GS_LINE_RESOURCES = "<< /ExtGState << /GS1 << /LW 8 >> >> >>"
OFF_LINE = (100.0, 103.5)  # 3.5 pt from the 8 pt line's centreline (C-7: tol 1 pt)


def _gs_line_pdf(off: int | None = None) -> bytes:
    return _page_pdf(GS_LINE_ROWS, GS_LINE_RESOURCES, off=off)


@pytest.mark.parametrize("in_process", [True, False], ids=["in_process", "child"])
def test_r4_a_gs_line_width_stroke_is_picked_through_the_model_and_the_coordinator(qapp, tmp_path, in_process):
    runner = None
    if not in_process:
        from controller.object_probe_runner import ObjectProbeRunner
        from utils import object_probe_platform

        if not object_probe_platform.contained_probe_supported():
            pytest.skip("no contained child on this platform")
        runner = ObjectProbeRunner(qapp)
    try:
        model = _open(tmp_path, _gs_line_pdf())
        parent = _fresh_capture(model.doc)
        assert set(parent.table) == {b"/GS1"} and parent.table[b"/GS1"][0] == 8.0
        index = _scan(qapp, model, in_process=in_process, runner=runner)
        assert index.scanner == "G"
        assert bytes(index.extgstate_digest) == parent.digest  # the loaded index carries the parent's table
        assert dict(index.extgstate) == dict(parent.table)
        expected = _oracle(_gs_line_pdf, GS_LINE_ROWS, OFF_LINE, 1.0)
        assert expected == 0
        info = _click(model, OFF_LINE, 1.0)
        assert info is not None and info.no_pick_reason is None
        assert _picked(model) == expected
    finally:
        if runner is not None:
            runner.shutdown()


# ------------------------------------------------------------------------------------------------ R5


SHARED_STATE = "<< /Type /ExtGState /LW 8 >>"  # object 3: shared by both lines
R5_ROWS: tuple[Row, ...] = (
    ("q /GS1 gs 0 0 0 RG 20 100 m 180 100 l {P} Q", "S"),
    ("q /GS1 gs 0 0 1 RG 20 40 m 180 40 l {P} Q", "S"),
    ("1 0 0 rg 150 150 30 30 re {P}", "f"),
)
SQUARE = (165.0, 165.0)


def _r5_pdf(off: int | None = None) -> bytes:
    return _page_pdf(R5_ROWS, "<< /ExtGState << /GS1 3 0 R >> >>", extra=(SHARED_STATE,), off=off)


def _undo_depth(model: PDFModel) -> int:
    return len(model.command_manager._undo_stack)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda doc: doc.xref_set_key(3, "LW", "2"), id="set_key_LW"),
        pytest.param(lambda doc: doc.xref_set_key(3, "ca", "0.5"), id="set_key_ca"),
        pytest.param(lambda doc: xref_set_key_exact(doc, 3, "LW", "2"), id="exact_LW_keeps_its_proof"),
    ],
)
def test_r5_a_raw_write_with_the_revision_held_still_is_stale_at_plan_commit_and_click(
    qapp, tmp_path, monkeypatch, caplog, mutate
):
    model = _open(tmp_path, _r5_pdf())
    before = _fresh_capture(model.doc)
    assert set(before.table) == {b"/GS1"}
    _scan(qapp, model)
    info = _click(model, SQUARE, 1.0)
    assert info is not None and info.count == 1 and _picked(model) == 2
    token = info.token
    plan = plan_delete(*model.vector_plan_inputs(token))

    revision, edits, depth = model.published_revision(), model.edit_count, _undo_depth(model)
    doc = model.doc
    contents = [doc.xref_stream(x) for x in doc[0].get_contents()]
    xref_length = doc.xref_length()
    mutate(doc)
    assert model.published_revision() == revision  # the revision is held still: only the digest can refuse
    assert _fresh_capture(doc).digest != before.digest  # the write changes what a fresh resolve returns

    with caplog.at_level("INFO"):
        assert model.vector_plan_inputs(token) is None  # plan: STALE
    assert any("identity of page 1 no longer holds" in r.getMessage() for r in caplog.records)  # a refusal leaves a trace
    assert model.live_vector_selection_token() == token  # the selection is kept
    assert bytes(plan.extgstate_digest) == before.digest  # the plan was made under the table it now disagrees with

    copies: list = []
    original = doc_bytes.open_isolated_copy_with_bytes
    monkeypatch.setattr(doc_bytes, "open_isolated_copy_with_bytes", lambda *a, **k: copies.append(1) or original(*a, **k))
    caplog.clear()
    with caplog.at_level("INFO"):
        assert model.record_vector_delete(plan, token) is None  # commit: STALE before the draft opens
    assert any("vector commit refused" in r.getMessage() or "identity of page 1" in r.getMessage() for r in caplog.records)
    assert model.last_object_op_refusal.reason is ObjectOpRefusal.VECTOR_SELECTION_STALE
    assert copies == []
    assert model.doc is doc and doc.xref_length() == xref_length
    assert [doc.xref_stream(x) for x in doc[0].get_contents()] == contents
    assert (model.published_revision(), model.edit_count, _undo_depth(model)) == (revision, edits, depth)
    assert model.live_vector_selection_token() == token

    evictions = model.vector_index_evictions
    assert model.vector_index_current(1) is None  # click: the identity check misses and evicts
    assert model.vector_index_evictions == evictions + 1
    assert model.vector_index(1) is None and model.live_vector_selection_token() is None


# ------------------------------------------------------------------------------------------------ R6 (job and coordinator)


FRAME = (1.0, 0.0, 0.0, -1.0, 0.0, 100.0)
STREAM = b"q /GS1 gs 10 10 m 90 90 l S Q\n0 0 m 50 0 50 50 0 50 c f\n"
TABLE = {b"/GS1": (8.0, None, None, None, None, None)}


def _job(directory: Path, *, rows=None, digest=None, schema=2, pad_to: int | None = None, streams=(STREAM,)) -> list[bytes]:
    job = {
        "schema": schema,
        "frame": list(FRAME),
        "dir": str(directory),
        "lengths": [len(s) for s in streams],
        "extgstate": table_rows(TABLE) if rows is None else rows,
        "extgstate_digest": (table_digest(TABLE) if digest is None else digest).hex(),
    }
    head = json.dumps(job).encode("ascii")
    if pad_to is not None:
        assert len(head) <= pad_to
        head += b" " * (pad_to - len(head))  # JSON allows trailing whitespace
    return [head, b"".join(streams)]


def _request(payloads, mem=1 << 30) -> bytes:
    header = {"v": 2, "kind": "vector-scan", "sizes": [len(p) for p in payloads], "mem": mem}
    return json.dumps(header).encode("utf-8") + b"\n" + b"".join(payloads)


def _run_child(monkeypatch, data: bytes):
    import io
    import sys

    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=out))
    monkeypatch.setattr(helper_main, "apply_job_memory_limit", lambda mem: None)
    assert helper_main.main() == 0
    return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]


def test_r6_the_child_scans_with_the_job_table_and_writes_its_digest(monkeypatch, tmp_path):
    assert _run_child(monkeypatch, _request(_job(tmp_path))) == [{"v": 2, "status": "complete", "scan_file": "index.npy"}]
    loaded = transport.load_index(tmp_path / "index.npy")
    assert dict(loaded.extgstate) == TABLE and bytes(loaded.extgstate_digest) == table_digest(TABLE)
    assert int(loaded.pen_id[0]) >= 0 and float(loaded.pens[int(loaded.pen_id[0])]["width"]) == 8.0


def _row(name: bytes, *values) -> list:
    return [name.hex(), *values]


@pytest.mark.parametrize(
    ("rows", "digest"),
    [
        pytest.param(None, table_digest({b"/GS1": (4.0, None, None, None, None, None)}), id="wrong_digest"),
        pytest.param(None, EMPTY_DIGEST, id="empty_digest_for_a_table"),
        pytest.param([_row(b"/GS1", float("nan"), None, None, None, None, None)], None, id="nan_width"),
        pytest.param([_row(b"/GS1", 8.0, None, None, None, 2.0, None)], None, id="alpha_2"),
        pytest.param([_row(b"/GS2", 1.0, None, None, None, None, None), _row(b"/GS1", 8.0, None, None, None, None, None)],
                     None, id="unsorted_names"),
        pytest.param([_row(b"/GS1", 8.0, None, None, None, None, None)] * 2, None, id="duplicate_name"),
        pytest.param("rows", None, id="not_a_list"),
    ],
)
def test_r6_the_child_refuses_a_job_whose_rows_or_digest_do_not_hold(monkeypatch, tmp_path, rows, digest):
    answers = _run_child(monkeypatch, _request(_job(tmp_path, rows=rows, digest=digest)))
    assert answers == [{"v": 2, "status": "refused", "code": "SCAN_ERROR"}]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("schema", [None, 1, 3, "2"])
def test_r6_the_child_refuses_a_job_of_another_schema(monkeypatch, tmp_path, schema):
    answers = _run_child(monkeypatch, _request(_job(tmp_path, schema=schema)))
    assert answers[0]["status"] in {"refused", "analysis_failed"} and answers[0].get("code", "SCAN_ERROR") == "SCAN_ERROR"
    assert list(tmp_path.iterdir()) == []


def test_r6_the_child_takes_a_head_at_four_mib_minus_one_and_refuses_one_byte_over(monkeypatch, tmp_path):
    assert limits.MAX_JOB_HEAD_BYTES == 4 * 1024 * 1024
    under = tmp_path / "under"
    under.mkdir()
    answers = _run_child(monkeypatch, _request(_job(under, pad_to=limits.MAX_JOB_HEAD_BYTES - 1)))
    assert answers == [{"v": 2, "status": "complete", "scan_file": "index.npy"}]
    over = tmp_path / "over"
    over.mkdir()
    parsed: list = []
    real_loads = json.loads
    monkeypatch.setattr(helper_main.json, "loads", lambda text, *a, **k: parsed.append(len(text)) or real_loads(text, *a, **k))
    answers = _run_child(monkeypatch, _request(_job(over, pad_to=limits.MAX_JOB_HEAD_BYTES + 1)))
    assert answers == [{"v": 2, "status": "refused", "code": "TOO_LARGE"}]
    assert limits.MAX_JOB_HEAD_BYTES + 1 not in parsed  # refused before the head is parsed
    assert list(over.iterdir()) == []


class _FakeRunner(QObject):
    finished = Signal(int, object)
    failed = Signal(int)
    retired = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.jobs: dict[int, tuple] = {}
        self._next = 1

    def submit(self, owner, kind, payloads, *, front=False) -> int:
        job_id = self._next
        self._next += 1
        self.jobs[job_id] = (owner, kind, tuple(payloads))
        return job_id

    def cancel(self, job_id: int) -> None:
        self.retired.emit(job_id)

    def head(self, job_id: int) -> bytes:
        return self.jobs[job_id][2][0]

    def answer(self, job_id: int, index) -> None:
        directory = Path(json.loads(self.head(job_id))["dir"])
        transport.save_index(index, directory / "index.npy")
        self.finished.emit(job_id, {"v": 2, "status": "complete", "scan_file": "index.npy"})


class _StubModel:
    def __init__(self, table) -> None:
        self.capture = SimpleNamespace(table=table, digest=table_digest(table))
        self.calls = 0

    def vector_page_source(self, page_num: int):
        self.calls += 1
        return (STREAM,), FRAME, self.capture


@pytest.fixture
def temp_root(tmp_path, monkeypatch):
    import tempfile

    root = tmp_path / "apptemp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _coordinator(runner, model):
    coordinator = VectorEditCoordinator(SimpleNamespace(model=model), runner=runner)
    done: list = []
    refused: list = []
    coordinator.index_done.connect(lambda p, index: done.append((p, index)))
    coordinator.index_refused.connect(lambda p, code: refused.append((p, code)))
    return coordinator, done, refused


def test_r6_the_job_head_carries_schema_2_the_rows_and_the_digest(qapp, temp_root):
    runner = _FakeRunner()
    coordinator, done, refused = _coordinator(runner, _StubModel(TABLE))
    assert coordinator.ensure_index(1) is True
    head = json.loads(runner.head(1))
    assert head["schema"] == 2
    assert head["extgstate"] == json.loads(json.dumps(table_rows(TABLE)))
    assert head["extgstate_digest"] == table_digest(TABLE).hex()
    coordinator.cancel()


def test_r6_the_coordinator_refuses_a_loaded_index_whose_digest_is_not_the_one_it_sent(qapp, temp_root):
    runner = _FakeRunner()
    coordinator, done, refused = _coordinator(runner, _StubModel(TABLE))
    assert coordinator.ensure_index(1) is True
    runner.answer(1, scan_page((STREAM,), FRAME, extgstate=TABLE))  # control: the digest it sent
    _drain(qapp, coordinator, lambda: bool(done or refused))
    assert refused == [] and len(done) == 1 and bytes(done[0][1].extgstate_digest) == table_digest(TABLE)
    done.clear()
    assert coordinator.ensure_index(1) is True
    runner.answer(2, scan_page((STREAM,), FRAME))  # an index scanned with another (the EMPTY) table
    _drain(qapp, coordinator, lambda: bool(done or refused))
    assert done == [] and refused == [(1, "SCAN_ERROR")]
    assert list(temp_root.iterdir()) == []


def test_r6_the_parent_refuses_a_head_over_the_limit_before_submit(qapp, temp_root, monkeypatch):
    assert limits.MAX_JOB_HEAD_BYTES == 4 * 1024 * 1024
    runner = _FakeRunner()
    coordinator, done, refused = _coordinator(runner, _StubModel(TABLE))
    assert coordinator.ensure_index(1) is True
    size = len(runner.head(1))
    coordinator.cancel()
    monkeypatch.setattr(limits, "MAX_JOB_HEAD_BYTES", size - 1)  # the real head, one byte over the limit
    assert coordinator.ensure_index(1) is False
    assert refused == [(1, "TOO_LARGE")] and len(runner.jobs) == 1
    assert list(temp_root.iterdir()) == []
    monkeypatch.setattr(limits, "MAX_JOB_HEAD_BYTES", size)  # at the limit: submitted
    assert coordinator.ensure_index(1) is True and len(runner.jobs) == 2
    coordinator.cancel()


# ------------------------------------------------------------------------------------------------ R8, R8c, R8d


R8_ROWS: tuple[Row, ...] = (
    ("0 0 0 RG 6 w 20 100 m 180 100 l {P}", "S"),  # the visible line
    ("q /G0 gs 0 0 1 rg 50 80 100 40 re {P} Q", "f"),  # /ca 0: an invisible fill over the line
    ("1 0 0 rg 150 150 30 30 re {P}", "f"),  # the other row: deleted
)
R8_RESOURCES = "<< /ExtGState << /G0 << /ca 0 >> /G1 << /LW 8 >> >> >>"
ON_LINE = (100.0, 101.0)


def _r8_pdf(off: int | None = None) -> bytes:
    body = _body(R8_ROWS, off)
    return _raw_pdf([(R8_RESOURCES, 0), (R8_RESOURCES, 0)], [body])  # one stream shared by both pages: D16 copy path


def _entry(doc: fitz.Document, xref: int) -> tuple[str, int]:
    pdf = mupdf.pdf_document_from_fz_document(doc.this)
    entry = mupdf.ll_pdf_get_xref_entry_no_change(pdf.m_internal, xref)
    return str(entry.type), int(entry.ofs)


def _delete_row(qapp, model: PDFModel, user: tuple[float, float], row: int, *, record: bool = True):
    """Click (the controller's order: ``vector_index_current``, a scan when it is None), plan, delete."""
    if model.vector_index_current(1) is None:
        _scan(qapp, model)
    info = _click(model, user, 1.0)
    assert info is not None and _picked(model) == row
    plan = plan_delete(*model.vector_plan_inputs(info.token))
    if record:
        command = model.record_vector_delete(plan, info.token)
        assert command is not None, model.last_object_op_refusal
        return command
    result = model.commit_vector_plan(plan, info.token)
    assert result is not None, model.last_object_op_refusal
    return result


def _fresh_rescan(model: PDFModel, page: int = 1):
    streams, frame, capture = model.vector_page_source(page)
    return scan_page(tuple(streams), frame, extgstate=capture.table)


@pytest.mark.parametrize("record", [False, True], ids=["commit", "record"])
def test_r8_after_a_copy_path_delete_on_an_inline_resource_page_the_line_is_still_picked(
    qapp, tmp_path, monkeypatch, record,
):
    model = _open(tmp_path, _r8_pdf())
    assert set(_fresh_capture(model.doc).table) == {b"/G0", b"/G1"}
    shared = model.doc[0].get_contents()
    assert shared == model.doc[1].get_contents()  # shared: the delete writes a copy (D16)
    assert _oracle(_r8_pdf, R8_ROWS, ON_LINE, 1.0) == 0
    _scan(qapp, model)
    assert _click(model, ON_LINE, 1.0) is not None and _picked(model) == 0  # S5a before the delete
    drafts: list = []
    original = doc_bytes.open_isolated_copy_with_bytes
    monkeypatch.setattr(
        doc_bytes, "open_isolated_copy_with_bytes", lambda *a, **k: drafts.append(original(*a, **k)) or drafts[-1],
    )
    _delete_row(qapp, model, SQUARE, 2, record=record)
    assert model.doc[0].get_contents() != model.doc[1].get_contents()
    assert model._vector_handle_serialized()  # the published handle is the session's own serialization
    # The design's R8 premise (P-6c-1: the rewritten page entry has offset 0) does not hold for the commit's exact
    # write: ``xref_set_key_exact`` changes the page in place and its entry keeps the draft file's offset, whose bytes
    # are the page BEFORE the delete.  Either way the file cannot prove the holder: on this handle the map decides.
    (draft, base), = drafts
    assert draft is model.doc
    _kind, offset = _entry(model.doc, model.doc[0].xref)
    if offset:  # measured 12-17: the entry keeps its offset
        stale = base[offset : base.index(b"endobj", offset)]
        assert stale.startswith(b"%d 0 obj" % model.doc[0].xref)
        assert b"%d 0 R" % shared[0] in stale  # the file still holds the pre-delete /Contents
        assert b"%d 0 R" % model.doc[0].get_contents()[0] not in stale

    def after(off: int | None) -> bytes:
        rows = R8_ROWS[:2]
        return _raw_pdf([(R8_RESOURCES, 0)], [_body(rows, off)])

    assert _oracle(after, R8_ROWS[:2], ON_LINE, 1.0) == 0
    derived = model.vector_index(1)
    assert derived is not None and set(derived.extgstate) == {b"/G0", b"/G1"}
    assert _click(model, ON_LINE, 1.0) is not None and _picked(model) == 0
    _same_index(derived, _fresh_rescan(model))
    again = _fresh_capture(model.doc, serialized=True, attestations=model._vector_attestations())
    assert again.digest == bytes(derived.extgstate_digest)


R8C_ROWS: tuple[Row, ...] = (
    ("q /G1 gs 0 0 0 RG 20 100 m 180 100 l {P} Q", "S"),
    ("q /G0 gs 0 0 1 RG 20 40 m 180 40 l {P} Q", "S"),
    ("1 0 0 rg 150 150 30 30 re {P}", "f"),
)
R8C_RESOURCES = "<< /ExtGState << /G0 << /LW 8 >> /G1 << /LW 4 /LW 16 >> >> >>"


def _r8c_pdf(off: int | None = None) -> bytes:
    return _raw_pdf([(R8C_RESOURCES, 0), (R8C_RESOURCES, 0)], [_body(R8C_ROWS, off)])


def _tables(model: PDFModel) -> set:
    index = model.vector_index(1)
    assert index is not None
    return set(index.extgstate)


def test_r8c_a_repeated_key_state_stays_refused_after_delete_undo_and_redo(qapp, tmp_path, monkeypatch):
    from model.vector_paths import history

    monkeypatch.setattr(history, "HISTORY_YIELD_MS", 0)
    model = _open(tmp_path, _r8c_pdf())
    _scan(qapp, model)
    assert _tables(model) == {b"/G0"}  # /G1 repeats /LW: refused by the file proof; /G0 proved
    _delete_row(qapp, model, SQUARE, 2)
    assert _tables(model) == {b"/G0"}
    _same_index(model.vector_index(1), _fresh_rescan(model))
    for step in ("undo", "redo"):
        assert getattr(model.command_manager, step)()
        assert model.vector_index_current(1) is None  # Undo/Redo keep no index: the click rescans
        _scan(qapp, model)
        assert _tables(model) == {b"/G0"}, step


def _r8d_pdf(clean_first: bool, off: int | None = None) -> bytes:
    rows = (("q /G1 gs 0 0 0 RG 20 100 m 180 100 l {P} Q", "S"), ("1 0 0 rg 150 150 30 30 re {P}", "f"))
    clean = "<< /ExtGState << /G1 << /LW 16 >> >> >>"
    duplicate = "<< /ExtGState << /G1 << /LW 4 /LW 16 >> >> >>"
    first, second = (clean, duplicate) if clean_first else (duplicate, clean)
    return _raw_pdf([(first, 0), (second, 1)], [_body(rows, off), _body(rows, off)])


@pytest.mark.parametrize("clean_first", [True, False], ids=["clean_page_first", "duplicate_page_first"])
@pytest.mark.parametrize("order", [(1, 2), (2, 1)], ids=["scan_1_then_2", "scan_2_then_1"])
def test_r8d_two_pages_whose_g1_prints_the_same_keep_their_own_verdicts_then_both_refuse(
    qapp, tmp_path, clean_first, order,
):
    model = _open(tmp_path, _r8d_pdf(clean_first))
    clean_page = 1 if clean_first else 2
    for page in order:
        _scan(qapp, model, page)
    for page in (1, 2):
        expected = {b"/G1"} if page == clean_page else set()
        assert set(model.vector_index(page).extgstate) == expected, page  # each page keeps its own file verdict
    _delete_row(qapp, model, SQUARE, 1)
    for page in (1, 2):
        if model.vector_index_current(page) is None:
            _scan(qapp, model, page)
        assert set(model.vector_index(page).extgstate) == set(), page  # after the delete the map decides: refused


# ------------------------------------------------------------------------------------------------ R9 end to end


def test_r9_an_index_scanned_with_another_table_gets_no_ink_through_the_model(qapp, tmp_path, caplog):
    model = _open(tmp_path, _gs_line_pdf())
    source = model.vector_page_source(1)
    streams, frame = source[0], source[1]
    wrong = scan_page(tuple(streams), frame)  # EMPTY table on a page whose capture has /GS1
    assert bytes(wrong.extgstate_digest) == EMPTY_DIGEST
    assert model.install_vector_index(1, wrong)
    with caplog.at_level(logging.INFO):
        _click(model, (100.0, 100.0), 1.0)
    assert vector_queries.cached_ink(wrong) is None  # no ink: bytes-only
    assert any("digest differs" in r.getMessage() for r in caplog.records)
    right = scan_page(tuple(streams), frame, extgstate=source[2].table)
    assert model.install_vector_index(1, right)
    _click(model, (100.0, 100.0), 1.0)
    assert vector_queries.cached_ink(right) is not None


# ------------------------------------------------------------------------------------------------ publish rebind


def test_after_a_delete_the_first_click_does_not_evict_or_rescan(qapp, tmp_path):
    model = _open(tmp_path, _gs_line_pdf())
    _scan(qapp, model)
    sources: list[int] = []
    original = model.vector_page_source
    model.vector_page_source = lambda page: sources.append(page) or original(page)  # type: ignore[method-assign]
    command = _delete_row(qapp, model, (165.0, 165.0), 1)
    assert command is not None
    evictions = model.vector_index_evictions
    derived = model.vector_index(1)
    assert derived is not None and set(derived.extgstate) == {b"/GS1"}
    assert model.vector_index_current(1) is derived
    assert model.vector_index_evictions == evictions and sources == []

    def after(off: int | None) -> bytes:
        return _page_pdf(GS_LINE_ROWS[:1], GS_LINE_RESOURCES, off=off)

    assert _oracle(after, GS_LINE_ROWS[:1], OFF_LINE, 1.0) == 0
    assert _click(model, OFF_LINE, 1.0) is not None and _picked(model) == 0
    assert vector_queries.cached_ink(derived) is not None and sources == []


def test_after_a_delete_whose_recapture_changes_the_digest_the_click_rescans(qapp, tmp_path):
    # /G1 << /LC 1.0 >> is refused at the source (a real cap) and never recorded; the draft prints it as /LC 1, the
    # serialized handle admits it, the map has no verdict for it: the whole table is over budget (EMPTY) after a delete
    resources = "<< /ExtGState << /GS1 << /LW 8 >> /G1 << /LC 1.0 >> >> >>"
    model = _open(tmp_path, _page_pdf(GS_LINE_ROWS, resources))
    _scan(qapp, model)
    assert set(model.vector_index(1).extgstate) == {b"/GS1"}
    _delete_row(qapp, model, (165.0, 165.0), 1)
    assert set(_fresh_capture(model.doc, serialized=True, attestations=model._vector_attestations()).table) == set()
    assert model.vector_index(1) is None  # the derived index was not kept: its digest is not the new capture's
    assert model.vector_index_current(1) is None
    index = _scan(qapp, model)  # the rescan
    assert bytes(index.extgstate_digest) == EMPTY_DIGEST and model.vector_index_current(1) is index


# ------------------------------------------------------------------------------------------------ D40: capture before serialize


def _objstm_gs_line(tmp_path: Path) -> Path:
    with fitz.open(stream=_page_pdf(GS_LINE_ROWS, "<< /ExtGState << /GS1 3 0 R >> >>", extra=(SHARED_STATE,)),
                   filetype="pdf") as doc:
        data = doc.tobytes(use_objstms=1)
    path = tmp_path / "objstm.pdf"
    path.write_bytes(data)
    return path


def test_a_page_captured_when_its_index_is_built_keeps_its_table_after_the_live_handle_is_serialized(
    qapp, tmp_path, monkeypatch,
):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    path = _objstm_gs_line(tmp_path)
    with fitz.open(path) as doc:
        assert _entry(doc, 3)[0] == "o"  # the state sits in an object stream
    # control: a page first captured after a serialization of the live handle cannot be proved (bytes-only)
    late = PDFModel()
    _KEEP.append(late)
    late.open_pdf(str(path))
    doc_bytes.serialize_in_memory(late.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    assert _fresh_capture(late.doc).table == EMPTY_EXTGSTATE
    # the model captures the page when its page index is built, before any serialization
    model = PDFModel()
    _KEEP.append(model)
    model.open_pdf(str(path))
    model.ensure_page_index_built(1)
    doc_bytes.serialize_in_memory(model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    index = _scan(qapp, model)
    assert set(index.extgstate) == {b"/GS1"}
    assert _oracle(_gs_line_pdf, GS_LINE_ROWS, OFF_LINE, 1.0) == 0  # same rows and pen, inline state
    assert _click(model, OFF_LINE, 1.0) is not None and _picked(model) == 0


def _objstm_two_pages(tmp_path: Path) -> Path:
    """Two pages, each with its OWN state object in an object stream (page 1 /LW 8, page 2 /LW 6): the attestation
    map is keyed by (name, print digest), so a verdict recorded for one page cannot stand in for the other."""
    data = _raw_pdf(
        [("<< /ExtGState << /GS1 3 0 R >> >>", 0), ("<< /ExtGState << /GS1 4 0 R >> >>", 1)],
        [_body(GS_LINE_ROWS), _body(GS_LINE_ROWS)],
        ("<< /Type /ExtGState /LW 8 >>", "<< /Type /ExtGState /LW 6 >>"),
    )
    with fitz.open(stream=data, filetype="pdf") as doc:
        out = doc.tobytes(use_objstms=1)
    path = tmp_path / "objstm2.pdf"
    path.write_bytes(out)
    return path


def test_open_captures_every_page_before_any_serialization_of_the_live_handle(qapp, tmp_path, monkeypatch):
    """D42 (c): a page nobody has clicked yet is still table-backed after a Save-like serialization of the live handle,
    because the open read every page's table first (no ``ensure_page_index_built``, no click, no scan before it)."""
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    path = _objstm_two_pages(tmp_path)
    model = PDFModel()
    _KEEP.append(model)
    model.open_pdf(str(path))
    assert sorted(model._vector_capture_cache()) == [1, 2]
    doc_bytes.serialize_in_memory(model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    for page, width in ((2, 6.0), (1, 8.0)):
        index = _scan(qapp, model, page=page)
        assert dict(index.extgstate) == {b"/GS1": (width, None, None, None, None, None)}, page


def test_open_captures_nothing_while_vector_editing_is_off(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "0")
    path = _objstm_two_pages(tmp_path)
    model = PDFModel()
    _KEEP.append(model)
    model.open_pdf(str(path))
    assert model._vector_capture_cache() == {}


def test_open_capture_stops_at_its_time_budget_and_leaves_the_rest_to_first_use(qapp, tmp_path, monkeypatch, caplog):
    import model.pdf_model as pdf_model

    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    monkeypatch.setattr(pdf_model, "_OPEN_CAPTURE_BUDGET_S", -1.0)
    path = _objstm_two_pages(tmp_path)
    model = PDFModel()
    _KEEP.append(model)
    with caplog.at_level(logging.INFO, logger="model.pdf_model"):
        model.open_pdf(str(path))
    assert model._vector_capture_cache() == {}
    assert any("open-time ExtGState capture stopped before page 1" in r.getMessage() for r in caplog.records)
    assert model._vector_capture(2, recapture=False) is not None  # first use still captures


def test_open_capture_stops_before_the_attestation_map_could_fill(qapp, tmp_path, monkeypatch, caplog):
    """A full map makes the next page's table EMPTY for the whole session, so the open stops short of that."""
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    monkeypatch.setattr("model.vector_paths.extgstate.MAX_STATE_ENTRIES", 8192)  # the first page's one verdict leaves no room for another full page
    path = _objstm_two_pages(tmp_path)
    model = PDFModel()
    _KEEP.append(model)
    with caplog.at_level(logging.INFO, logger="model.pdf_model"):
        model.open_pdf(str(path))
    assert sorted(model._vector_capture_cache()) == [1]
    assert any("attestation map is nearly full" in r.getMessage() for r in caplog.records)


def test_open_survives_a_page_whose_capture_fails_and_logs_it(qapp, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    real = PDFModel._vector_capture

    def flaky(self, page_num, *, recapture):
        if page_num == 1:
            raise RuntimeError("unreadable page")
        return real(self, page_num, recapture=recapture)

    monkeypatch.setattr(PDFModel, "_vector_capture", flaky)
    path = _objstm_two_pages(tmp_path)
    model = PDFModel()
    _KEEP.append(model)
    with caplog.at_level(logging.WARNING, logger="model.pdf_model"):
        model.open_pdf(str(path))
    assert sorted(model._vector_capture_cache()) == [2]  # the failure of page 1 did not stop page 2
    assert any("open-time ExtGState capture of page 1 failed" in r.getMessage() for r in caplog.records)


# ------------------------------------------------------------------------------------------------ 6c (e): shared /Resources, D26


def _shared_resources_pdf(tmp_path: Path, pages: int = 4, states: int = 6):
    """``pages`` pages that share ONE indirect /Resources whose ExtGState holds ``states`` indirect states, all in
    object streams.  Returns (path, state xrefs, ExtGState dict xref, /Resources xref)."""
    with fitz.open() as doc:
        for _ in range(pages):
            doc.new_page()
        refs = []
        for i in range(states):
            xref = doc.get_new_xref()
            doc.update_object(xref, f"<< /Type /ExtGState /LW {2 + i} >>")
            refs.append(xref)
        egs = doc.get_new_xref()
        doc.update_object(egs, "<< " + " ".join(f"/G{i} {x} 0 R" for i, x in enumerate(refs)) + " >>")
        res = doc.get_new_xref()
        doc.update_object(res, f"<< /ExtGState {egs} 0 R >>")
        for page in doc:
            doc.xref_set_key(page.xref, "Resources", f"{res} 0 R")
        path = tmp_path / "shared.pdf"
        doc.save(str(path), use_objstms=1, garbage=0)
    return path, refs, egs, res


def _open_flagged(monkeypatch, path: Path) -> PDFModel:
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    model = PDFModel()
    _KEEP.append(model)
    model.open_pdf(str(path))
    return model


def test_pages_that_share_a_resources_object_share_one_table_and_one_set_of_records(qapp, tmp_path, monkeypatch):
    path, refs, _egs, _res = _shared_resources_pdf(tmp_path)
    model = _open_flagged(monkeypatch, path)
    captures = [model._vector_capture_cache()[page][2] for page in (1, 2, 3, 4)]
    assert len(captures[0].table) == len(refs)
    assert all(c.table is captures[0].table and c.digest == captures[0].digest for c in captures)
    shared = [id(r) for r in captures[0].deps.objects]
    assert all(len({id(r) for r in c.deps.objects} & set(shared)) >= len(refs) for c in captures[1:])
    assert captures[0].table == _fresh_capture(model.doc, 1).table  # what an unshared resolve reads


def test_a_shared_resources_object_is_resolved_once_for_the_whole_document(qapp, tmp_path, monkeypatch):
    from model.vector_paths import extgstate

    calls = []
    real = extgstate._Resolver._state

    def counting(self, obj):
        calls.append(1)
        return real(self, obj)

    monkeypatch.setattr(extgstate._Resolver, "_state", counting)
    path, refs, _egs, _res = _shared_resources_pdf(tmp_path, pages=6)
    _open_flagged(monkeypatch, path)
    assert len(calls) == len(refs)  # not pages x states


def test_pages_that_share_a_table_are_counted_once_in_the_capture_bytes(qapp, tmp_path, monkeypatch):
    one, *_ = _shared_resources_pdf(tmp_path, pages=1, states=40)
    single = _open_flagged(monkeypatch, one).vector_capture_bytes()
    (tmp_path / "many").mkdir()
    many, *_ = _shared_resources_pdf(tmp_path / "many", pages=8, states=40)
    shared = _open_flagged(monkeypatch, many).vector_capture_bytes()
    assert single > 10_000  # the estimate sees a dense table
    assert shared < 2 * single  # eight pages cost one table and a pointer array each, not eight tables


def test_a_state_edited_after_the_first_resolve_is_not_served_from_the_memo(qapp, tmp_path, monkeypatch):
    path, refs, _egs, _res = _shared_resources_pdf(tmp_path)
    model = _open_flagged(monkeypatch, path)
    model.doc.update_object(refs[0], "<< /Type /ExtGState /LW 9 >>")  # in place, the revision is not bumped
    model._vector_capture_cache().pop(3)
    capture = model._vector_capture(3, recapture=False)
    assert capture.table == _fresh_capture(model.doc, 2).table
    assert capture.table.get(b"/G0") != (2.0, None, None, None, None, None)  # never the table read before the edit


def test_a_resources_object_redirected_after_the_first_resolve_gets_the_new_table(qapp, tmp_path, monkeypatch):
    path, refs, _egs, res = _shared_resources_pdf(tmp_path)
    model = _open_flagged(monkeypatch, path)
    other = model.doc.get_new_xref()
    model.doc.update_object(other, "<< /G0 << /Type /ExtGState /LW 33 >> >>")
    model.doc.update_object(res, f"<< /ExtGState {other} 0 R >>")  # the states and their dictionary are untouched
    model._vector_capture_cache().pop(3)
    capture = model._vector_capture(3, recapture=False)
    assert capture.table == _fresh_capture(model.doc, 2).table
    assert capture.table != model._vector_capture_cache()[1][2].table


def test_over_the_byte_budget_captures_without_an_index_go_first_and_the_verdicts_stay(qapp, tmp_path, monkeypatch):
    """D26: the captures are counted with the indexes; a dropped one costs a read at first use, and a page read before
    any serialization is still table-backed after it, because its verdicts are in the attestation map."""
    path = _objstm_two_pages(tmp_path)
    model = _open_flagged(monkeypatch, path)
    assert sorted(model._vector_capture_cache()) == [1, 2] and model.vector_capture_bytes() > 0
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)
    model._trim_vector_cache()
    assert model._vector_capture_cache() == {} and model.vector_capture_bytes() == 0
    doc_bytes.serialize_in_memory(model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    for page, width in ((2, 6.0), (1, 8.0)):
        assert dict(_scan(qapp, model, page=page).extgstate) == {b"/GS1": (width, None, None, None, None, None)}, page


def test_a_capture_whose_page_has_an_index_survives_the_budget_trim(qapp, tmp_path, monkeypatch):
    path = _objstm_two_pages(tmp_path)
    model = _open_flagged(monkeypatch, path)
    _scan(qapp, model, page=1)
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)
    model._trim_vector_cache()
    assert sorted(model._vector_capture_cache()) == [1]


def test_an_index_the_trim_evicts_takes_the_capture_it_pinned_with_it(qapp, tmp_path, monkeypatch):
    """The trim drops unindexed captures first, then indexes; the captures those indexes pinned are dropped too when
    the model is still over its budget (the active session's newest index is the one that stays)."""
    path = _objstm_two_pages(tmp_path)
    model = _open_flagged(monkeypatch, path)
    _scan(qapp, model, page=1)
    _scan(qapp, model, page=2)
    assert sorted(model._vector_capture_cache()) == [1, 2] and sorted(model._vector_index_cache()) == [1, 2]
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)
    model._trim_vector_cache()
    assert len(model._vector_index_cache()) == 1
    assert set(model._vector_capture_cache()) == set(model._vector_index_cache())


def test_the_trim_drops_only_as_many_captures_as_the_budget_needs_and_counts_a_shared_table_once(
    qapp, tmp_path, monkeypatch,
):
    path, _refs, _egs, _res = _shared_resources_pdf(tmp_path, pages=6, states=40)
    model = _open_flagged(monkeypatch, path)
    held = model.vector_capture_bytes()
    own = model._vector_capture_cache()[1][2].own_bytes
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", held - own)  # room for five pages' pointers, one table
    model._trim_vector_cache()
    assert len(model._vector_capture_cache()) == 5  # one page dropped: the table is still held by the others
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)
    model._trim_vector_cache()
    assert model._vector_capture_cache() == {} and model.vector_capture_bytes() == 0  # the last page took it along


def test_a_new_refusal_in_the_map_misses_the_memo(qapp, tmp_path):
    """Only the refusal count guards this: ``identity_holds`` takes the count it checks from the capture itself."""
    from model.vector_paths.extgstate import ResourcesMemo

    path, *_ = _shared_resources_pdf(tmp_path)
    memo, attestations = ResourcesMemo(), ExtGStateAttestations()
    with fitz.open(path) as doc:
        capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False, memo=memo)
        capture_extgstate(doc, doc[1].xref, attestations=attestations, serialized=False, memo=memo)
        assert memo.hits == 1  # control: the second page reuses the first
        attestations.record(b"/Other", b"x" * 32, refused=True)
        capture_extgstate(doc, doc[2].xref, attestations=attestations, serialized=False, memo=memo)
        assert memo.hits == 1  # the refusal count moved: resolved again


def test_a_serialized_resolve_never_reuses_an_entry_of_a_file_resolve(qapp, tmp_path):
    from model.vector_paths.extgstate import ResourcesMemo

    path, *_ = _shared_resources_pdf(tmp_path)
    memo, attestations = ResourcesMemo(), ExtGStateAttestations()
    with fitz.open(path) as doc:
        capture_extgstate(doc, doc[0].xref, attestations=attestations, serialized=False, memo=memo)
        capture_extgstate(doc, doc[1].xref, attestations=attestations, serialized=True, memo=memo)
        assert memo.hits == 0
        capture_extgstate(doc, doc[2].xref, attestations=attestations, serialized=True, memo=memo)
        assert memo.hits == 1  # its own kind is reused


def test_the_rebind_on_a_candidate_handle_does_not_use_the_memo(qapp, tmp_path, monkeypatch):
    path, *_ = _shared_resources_pdf(tmp_path)
    model = _open_flagged(monkeypatch, path)
    seen = []
    real = PDFModel._capture_vector_page_on

    def spy(self, doc, page_num, **kwargs):
        seen.append(kwargs.get("memo"))
        return real(self, doc, page_num, **kwargs)

    monkeypatch.setattr(PDFModel, "_capture_vector_page_on", spy)
    model._rebind_vector_capture(model.doc, 2, SimpleNamespace(extgstate_digest=b""))
    assert seen == [None]


def test_the_resources_memo_stays_inside_its_byte_cap_and_discards_one_entry_at_a_time():
    from model.vector_paths.extgstate import ResourcesMemo, _MemoEntry

    def entry(nbytes: int) -> _MemoEntry:
        made = _MemoEntry((), {}, False, 0)
        made.nbytes = nbytes
        return made

    memo = ResourcesMemo()
    again = entry(1000)
    memo.publish(((9,), False), entry(1000))
    memo.publish(((9,), False), again)  # the same key again: the replaced entry leaves the count
    assert memo.nbytes == 1000
    memo.clear()
    first, second =entry(ResourcesMemo.MAX_BYTES // 2 + 1), entry(ResourcesMemo.MAX_BYTES // 2 + 1)
    memo.publish(((1,), False), first)
    memo.publish(((2,), False), second)  # over the cap: the memo starts over with this one
    assert list(memo.entries.values()) == [second] and memo.nbytes == second.nbytes
    memo.discard(first)  # not held: nothing changes
    assert memo.nbytes == second.nbytes
    memo.discard(second)
    assert memo.entries == {} and memo.nbytes == 0


def test_the_open_keeps_no_capture_past_its_byte_cap_but_keeps_every_verdict(qapp, tmp_path, monkeypatch, caplog):
    import model.pdf_model as pdf_model

    monkeypatch.setattr(pdf_model, "_OPEN_CAPTURE_BYTES", 0)
    path = _objstm_two_pages(tmp_path)
    with caplog.at_level(logging.INFO, logger="model.pdf_model"):
        model = _open_flagged(monkeypatch, path)
    assert model._vector_capture_cache() == {}
    assert sum("later pages keep their verdicts only" in r.getMessage() for r in caplog.records) == 1  # logged once
    doc_bytes.serialize_in_memory(model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    for page, width in ((2, 6.0), (1, 8.0)):
        assert dict(_scan(qapp, model, page=page).extgstate) == {b"/GS1": (width, None, None, None, None, None)}, page


# ------------------------------------------------------------------------------------------------ controller click path


def _start(qapp, monkeypatch, path: Path):
    import main

    monkeypatch.setenv("PDF_EDITOR_RENDER_WORKER", "thread")
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    startup = main.run(argv=[str(path)], start_event_loop=False)
    controller, view, model = startup["controller"], startup["view"], startup["model"]
    view.show()
    _pump(qapp, 0.2)
    coordinator = VectorEditCoordinator(controller, in_process=True)
    controller._vector_edit_coordinator = coordinator
    scans: list[int] = []
    original = coordinator.ensure_index
    coordinator.ensure_index = lambda page: scans.append(page) or original(page)  # type: ignore[method-assign]
    return controller, view, model, coordinator, scans


def _pump(qapp, seconds: float) -> None:
    for _ in range(max(1, round(seconds / 0.005))):
        qapp.processEvents()
        time.sleep(0.005)


def _close(qapp, view, model, controller) -> None:
    from test_scripts.qt_teardown import dispose_pdf_view

    model.command_manager.mark_saved()
    model.edit_count = 0
    model.secure_save_required = False
    dispose_pdf_view(view, controller, model)
    _pump(qapp, 0.05)
    qapp.setStyleSheet("")


def _controller_click(qapp, controller, coordinator, page: int, user: tuple[float, float], tol: float) -> None:
    vx, vy = _visual(user)
    controller._on_vector_select(page, vx, vy, tol, "replace", 0)
    end = time.monotonic() + 60.0
    while time.monotonic() < end and (getattr(controller, "_vector_pending", None) is not None or coordinator.busy):
        qapp.processEvents()
        time.sleep(0.005)
    assert getattr(controller, "_vector_pending", None) is None


def test_controller_click_after_a_raw_write_rescans_once_and_reads_the_new_table(qapp, tmp_path, monkeypatch):
    path = tmp_path / "r5.pdf"
    path.write_bytes(_r5_pdf())
    assert _oracle(_r5_pdf, R5_ROWS, OFF_LINE, 1.0) == 0

    def thin(off: int | None) -> bytes:
        return _page_pdf(R5_ROWS, "<< /ExtGState << /GS1 3 0 R >> >>", extra=("<< /Type /ExtGState /LW 2 >>",), off=off)

    assert _oracle(thin, R5_ROWS, OFF_LINE, 1.0) is None
    controller, view, model, coordinator, scans = _start(qapp, monkeypatch, path)
    try:
        _controller_click(qapp, controller, coordinator, 1, (100.0, 103.5), 1.0)
        assert scans == [1] and _picked(model) == 0
        _controller_click(qapp, controller, coordinator, 1, (100.0, 103.5), 1.0)
        assert scans == [1]  # the identity holds: no rescan
        revision = model.published_revision()
        xref_set_key_exact(model.doc, 3, "LW", "2")  # raw, the revision held still
        assert model.published_revision() == revision
        _controller_click(qapp, controller, coordinator, 1, (100.0, 103.5), 1.0)
        assert scans == [1, 1]  # evicted at the click, scanned again with the new table
        assert model.vector_index(1).extgstate[b"/GS1"][0] == 2.0
        assert _picked(model) is None  # a 2 pt line is not under a click 3.5 pt from its centre (tol 1 pt)
    finally:
        _close(qapp, view, model, controller)


def _never_verifies(doc: fitz.Document, page: int) -> None:
    """An in-memory array nested deeper than the identity record reads (``extgstate._MAX_SOURCE_DEPTH``) in the page's
    inline ExtGState dictionary: the page's dependency record is unreadable, so the capture can never verify."""
    pdf = mupdf.pdf_document_from_fz_document(doc.this)
    states = mupdf.pdf_dict_getp(mupdf.pdf_load_object(pdf, doc[page].xref), "Resources/ExtGState")
    inner = top = mupdf.pdf_new_array(pdf, 1)
    for _ in range(300):
        nxt = mupdf.pdf_new_array(pdf, 1)
        mupdf.pdf_array_push(top, nxt)
        top = nxt
    mupdf.pdf_dict_puts(states, "X", inner)


def test_a_capture_that_never_verifies_is_bytes_only_with_one_scan_per_revision(qapp, tmp_path, monkeypatch):
    path = tmp_path / "two.pdf"
    body = _body(GS_LINE_ROWS)
    path.write_bytes(_raw_pdf([(GS_LINE_RESOURCES, 0), (GS_LINE_RESOURCES, 1)], [body, body]))
    assert _oracle(_gs_line_pdf, GS_LINE_ROWS, OFF_LINE, 1.0) == 0  # page 2 draws exactly this page
    controller, view, model, coordinator, scans = _start(qapp, monkeypatch, path)
    try:
        _never_verifies(model.doc, 0)
        attestations = ExtGStateAttestations()
        capture = _fresh_capture(model.doc, 0, attestations=attestations)
        assert set(capture.table) == {b"/GS1"}  # the table itself resolves; only its identity can never verify
        evictions = model.vector_index_evictions
        for _ in range(4):
            _controller_click(qapp, controller, coordinator, 1, (165.0, 165.0), 3.0)
        assert scans == [1]  # one scan for the revision, never one per click
        assert model.vector_index_evictions == evictions
        assert bytes(model.vector_index(1).extgstate_digest) == EMPTY_DIGEST  # counted as bytes-only
        # page 2, the same table and a capture that verifies: the gs stroke is picked through the controller
        _controller_click(qapp, controller, coordinator, 2, (100.0, 103.5), 1.0)
        assert scans == [1, 2]
        assert set(model.vector_index(2).extgstate) == {b"/GS1"} and _picked(model) == 0
    finally:
        _close(qapp, view, model, controller)


def test_a_state_holder_that_is_also_a_pages_node_is_not_hidden_by_the_memo():
    """Carbon slice review 12-18: the page's own walk reads the /Pages node, which here is also the /ExtGState dictionary
    (its keys are the states); a memo hit must not replay the entry's old record over the live one."""
    from model.vector_paths.extgstate import ResourcesMemo, capture_extgstate

    with fitz.open() as doc:
        doc.new_page()
        doc.new_page()
        node = int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0])
        resources = doc.get_new_xref()
        doc.update_object(resources, f"<< /ExtGState {node} 0 R >>")
        for page in (doc[0], doc[1]):
            doc.xref_set_key(page.xref, "Resources", "null")  # inherited from the /Pages node
        doc.xref_set_key(node, "Resources", f"{resources} 0 R")
        doc.xref_set_key(node, "GS1", "<< /ca 0.2 >>")
        source = doc.tobytes()
    with fitz.open(stream=source, filetype="pdf") as doc:
        memo = ResourcesMemo()
        first = capture_extgstate(doc, doc[0].xref, attestations=None, serialized=False, memo=memo)
        assert first.table[b"/GS1"][4] == pytest.approx(0.2)
        xref_set_key_exact(doc, node, "GS1", "<< /ca 0.9 >>")
        second = capture_extgstate(doc, doc[1].xref, attestations=None, serialized=False, memo=memo)
        fresh = capture_extgstate(doc, doc[1].xref, attestations=None, serialized=False)
        assert fresh.table[b"/GS1"][4] == pytest.approx(0.9)
        assert second.table == fresh.table


def test_the_trim_drops_an_index_of_a_gone_handle_even_when_it_is_the_only_one(qapp, tmp_path, monkeypatch):
    """Carbon slice review 12-18: the "keep the newest index" rule must not keep one that can never be served."""
    path = _objstm_two_pages(tmp_path)
    model = _open_flagged(monkeypatch, path)
    _scan(qapp, model, page=1)
    cache = model._vector_index_cache()
    cache[1] = (model.handle_generation - 1, *cache[1][1:])  # a handle swap left it behind
    monkeypatch.setattr(PDFModel, "_VECTOR_CACHE_BYTES", 1)
    model._trim_vector_cache()
    assert model._vector_index_cache() == {}


# ------------------------------------------------------------------------------------------------ D60: layout-only drift


LIVE_READERS = (
    "capture_worker_snapshot_bytes",
    "_capture_doc_snapshot",
    "cached_isolated_copy",
    "save_private",
    "open_isolated_copy_with_bytes",
)


def _read_live(model: PDFModel, reader: str, tmp_path: Path) -> None:
    """One MuPDF write of the LIVE handle that publishes nothing (D60: each moves the object-stream entries o -> n)."""
    if reader == "capture_worker_snapshot_bytes":
        model.capture_worker_snapshot_bytes()
    elif reader == "_capture_doc_snapshot":
        model._capture_doc_snapshot()
    elif reader == "cached_isolated_copy":
        with model.cached_isolated_copy():
            pass
    elif reader == "save_private":
        doc_bytes.save_private(model.doc, tmp_path / "private.pdf")
    else:
        copy, _data = doc_bytes.open_isolated_copy_with_bytes(model.doc, None)
        copy.close()


def _move_layout(model: PDFModel) -> None:
    doc_bytes.serialize_in_memory(model.doc, garbage=0, no_new_id=1, encryption=fitz.PDF_ENCRYPT_KEEP)
    assert _entry(model.doc, 3)[0] == "n"  # the state's entry moved out of its object stream


def _select_gs_line(qapp, model: PDFModel) -> int:
    """Scan page 1 of ``_objstm_gs_line`` and pick the /GS1 line (the oracle's pick, as in the D40 test)."""
    _scan(qapp, model)
    info = _click(model, OFF_LINE, 1.0)
    assert info is not None and _picked(model) == 0
    assert _entry(model.doc, 3)[0] == "o"  # the selection's capture was taken before any move
    return info.token


@pytest.mark.parametrize("reader", LIVE_READERS)
def test_a_selection_made_before_a_live_write_moves_the_object_stream_layout_still_plans_and_deletes(
    qapp, tmp_path, monkeypatch, reader,
):
    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    token = _select_gs_line(qapp, model)
    _read_live(model, reader, tmp_path)
    assert _entry(model.doc, 3)[0] == "n"  # the layout moved: without the fix the capture misses identity here
    inputs = model.vector_plan_inputs(token)
    assert inputs is not None
    assert model.vector_plan_inputs(token) is not None  # the kept re-capture holds on the next read
    command = model.record_vector_delete(plan_delete(*inputs), token)
    assert command is not None, model.last_object_op_refusal
    body = model.doc[0].read_contents()
    assert b"180 100 l S" not in body and b"150 150 30 30 re f" in body  # the line went, the square stayed


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda doc: xref_set_key_exact(doc, 3, "LW", "8.0"), id="reals_only"),
        pytest.param(lambda doc: doc.update_object(3, SHARED_STATE), id="offset_only"),
    ],
)
def test_a_raw_write_after_the_layout_move_that_keeps_the_table_is_still_stale(qapp, tmp_path, monkeypatch, write):
    """The re-capture's table digest is the stored one, so only the record comparison can refuse it: a raw write is
    never a layout-only drift (``/LW 8.0`` changes the reals; the same text written again moves the entry offset)."""
    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    token = _select_gs_line(qapp, model)
    stored = bytes(model.vector_index(1).extgstate_digest)
    _move_layout(model)
    write(model.doc)
    again, verifiable = model._capture_vector_page_on(model.doc, 1, serialized=False)
    assert verifiable and bytes(again.digest) == stored  # the premise: the digest alone cannot tell
    for _ in range(2):  # twice: a refused re-capture is never stored, so the second read is stale too
        assert model.vector_plan_inputs(token) is None
        assert model.vector_page_capture(1) is None
    assert model.live_vector_selection_token() == token  # the selection is kept; the next click evicts
    assert model.vector_index_current(1) is None


def test_a_page_first_captured_after_the_layout_move_stays_bytes_only(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "0")
    model = PDFModel()
    _KEEP.append(model)
    model.open_pdf(str(_objstm_gs_line(tmp_path)))
    assert model._vector_capture_cache() == {}  # flag off at open: no verdict recorded before the move
    monkeypatch.setenv("PDF_EDITOR_VECTOR_EDIT", "1")
    _move_layout(model)
    for _ in range(2):  # the file cannot prove the moved state and no verdict was recorded: no table (bytes-only)
        capture = model.vector_page_capture(1)
        assert capture is not None and bytes(capture.digest) == EMPTY_DIGEST and capture.table == EMPTY_EXTGSTATE


def _spy_captures(model: PDFModel, monkeypatch) -> list[int]:
    calls: list[int] = []
    real = model._capture_vector_page_on

    def spy(doc, page_num, **kwargs):
        calls.append(page_num)
        return real(doc, page_num, **kwargs)

    monkeypatch.setattr(model, "_capture_vector_page_on", spy)
    return calls


def test_a_layout_move_costs_at_most_one_recapture_per_page(qapp, tmp_path, monkeypatch):
    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    token = _select_gs_line(qapp, model)
    calls = _spy_captures(model, monkeypatch)
    _move_layout(model)
    for _ in range(3):
        assert model.vector_plan_inputs(token) is not None
    assert model.vector_index_current(1) is not None and model.vector_page_capture(1) is not None
    assert calls == [1]
    _move_layout(model)  # a second write of the live handle: nothing is left to move
    assert model.vector_plan_inputs(token) is not None and calls == [1]


def test_a_refused_layout_recapture_is_not_retried_for_the_same_capture(qapp, tmp_path, monkeypatch):
    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    token = _select_gs_line(qapp, model)
    calls = _spy_captures(model, monkeypatch)
    _move_layout(model)
    xref_set_key_exact(model.doc, 3, "LW", "8.0")
    for _ in range(3):
        assert model.vector_plan_inputs(token) is None
    assert model.vector_page_capture(1) is None
    assert calls == [1]


def _refused_after_a_move(qapp, model: PDFModel) -> int:
    token = _select_gs_line(qapp, model)
    _move_layout(model)
    xref_set_key_exact(model.doc, 3, "LW", "8.0")
    assert model.vector_plan_inputs(token) is None  # the one attempt, refused: the capture is marked
    return token


def test_a_refused_mark_dies_with_its_capture_after_evict_and_close(qapp, tmp_path, monkeypatch):
    import gc
    import weakref

    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    _refused_after_a_move(qapp, model)
    mark = model._vector_layout_refused()[1]
    capture = weakref.ref(model._vector_capture_cache()[1][2])
    session = weakref.ref(model._active_session())
    assert mark() is capture() is not None
    model._evict_vector_page(1)
    model.close_all_sessions()
    gc.collect()
    assert capture() is None and mark() is None  # the mark pins nothing: no capture outside the D26 budget
    # D61's "a closed session may linger" was this test's own ``mark`` under the strong-mark mutation (a closure held by
    # the local); the session itself is gone
    assert session() is None


def test_two_tabs_on_the_same_page_number_keep_their_own_refused_marks(qapp, tmp_path, monkeypatch):
    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    first = model.get_active_session_id()
    _refused_after_a_move(qapp, model)
    (tmp_path / "second").mkdir()
    second = model.open_pdf(str(_objstm_gs_line(tmp_path / "second")), append=True)  # the open file is share-locked
    assert second != first and model.get_active_session_id() == second
    assert 1 not in model._vector_layout_refused()  # the other tab's mark is not this tab's
    _move_layout(model)
    assert model.vector_page_capture(1) is not None  # this tab's own layout move is re-captured and kept
    assert model.activate_session(first)
    assert 1 in model._vector_layout_refused() and model.vector_page_capture(1) is None  # still refused, not retried


def _forged_recapture(model: PDFModel, monkeypatch, forge) -> None:
    """The re-capture returns ``forge(real capture, verifiable)``: a seam for the guards the real flow cannot isolate
    (an unverifiable capture is EMPTY there, so its digest alone would already refuse it)."""
    real = model._capture_vector_page_on

    def forged(doc, page_num, **kwargs):
        return forge(*real(doc, page_num, **kwargs))

    monkeypatch.setattr(model, "_capture_vector_page_on", forged)


@pytest.mark.parametrize(
    "forge",
    [
        pytest.param(lambda capture, verifiable: (capture, False), id="unverifiable"),
        pytest.param(
            lambda capture, verifiable: (dataclasses.replace(capture, digest=b"\x01" * 32), verifiable),
            id="other_digest",
        ),
    ],
)
def test_a_layout_recapture_is_kept_only_when_it_verifies_and_reads_the_same_table(qapp, tmp_path, monkeypatch, forge):
    from model.vector_paths.extgstate import layout_only_drift

    model = _open_flagged(monkeypatch, _objstm_gs_line(tmp_path))
    token = _select_gs_line(qapp, model)
    stored = model._vector_capture_cache()[1][2]
    _move_layout(model)
    fresh, verifiable = model._capture_vector_page_on(model.doc, 1, serialized=False)
    assert verifiable and layout_only_drift(stored.deps, fresh.deps)  # the drift helper alone would keep it
    _forged_recapture(model, monkeypatch, forge)
    assert model.vector_plan_inputs(token) is None
    assert model._vector_capture_cache()[1][2] is stored  # nothing was stored


def test_an_identity_miss_without_a_layout_move_never_recaptures(qapp, tmp_path, monkeypatch):
    path = tmp_path / "r5.pdf"
    path.write_bytes(_r5_pdf())
    model = _open_flagged(monkeypatch, path)
    _scan(qapp, model)
    info = _click(model, SQUARE, 1.0)
    assert info is not None and _picked(model) == 2
    calls = _spy_captures(model, monkeypatch)
    model.doc.xref_set_key(3, "LW", "2")  # an R5 raw write: no object stream, nothing moved
    assert model.vector_plan_inputs(info.token) is None and model.vector_page_capture(1) is None
    assert calls == []


def _deps(*records: tuple, serialized: bool = False, refusals: int = 0, attestations=None):
    from model.vector_paths.extgstate import ExtGStateDeps

    return ExtGStateDeps(tuple(records), serialized, refusals, attestations)


def test_layout_only_drift_accepts_only_a_strict_o_to_n_move():
    from model.vector_paths.extgstate import layout_only_drift

    d3, d5, d6 = (bytes([k]) * 32 for k in (3, 5, 6))
    page_o, page_n = (5, 0, "o", 2, 6, False, (), d5), (5, 0, "n", 0, 6, False, (), d5)
    state_o, state_n = (3, 0, "o", 1, 6, False, ((1, 8.0),), d3), (3, 0, "n", 0, 6, False, ((1, 8.0),), d3)
    container = (6, 0, "n", 0, 206, False, (), d6)  # the object stream both sat in: read only while they were "o"
    other = (7, 0, "n", 0, 300, False, (), d6)
    attest = ExtGStateAttestations()
    stored = _deps(page_o, container, state_o, other, attestations=attest)
    assert layout_only_drift(stored, _deps(page_n, state_n, other, attestations=attest))
    assert layout_only_drift(stored, _deps(page_n, container, state_n, other, attestations=attest))

    def refused(*fresh: tuple, **kwargs) -> None:
        kwargs.setdefault("attestations", attest)
        assert not layout_only_drift(stored, _deps(*fresh, **kwargs)), fresh

    refused(page_n, state_n, (7, 0, "n", 1, 300, False, (), d6))  # n -> n with another entry gen: a replacement
    refused(page_n, state_n, (7, 0, "n", 0, 301, False, (), d6))  # n -> n at another offset
    refused(page_n, (3, 0, "n", 0, 0, False, ((1, 8.0),), d3), other)  # moved AND rewritten (offset 6 -> 0)
    refused(page_n, (3, 0, "n", 0, 6, False, (), d3), other)  # the reals changed
    refused(page_n, (3, 0, "n", 0, 6, False, ((1, 8.0),), d6), other)  # the print changed
    refused(page_n, (3, 0, "n", 0, 6, True, ((1, 8.0),), d3), other)  # now an in-memory stream buffer
    refused(page_n, (3, 1, "n", 0, 6, False, ((1, 8.0),), d3), other)  # another object generation
    refused(page_n, (3, 0, "f", 0, 6, False, ((1, 8.0),), d3), other)  # o -> free
    refused(page_n, state_n)  # a record that is no container went missing
    refused(page_n, state_n, other, (8, 0, "n", 0, 400, False, (), d6))  # the fresh capture read one more object
    refused(page_n, state_n, other, (3, 0, "n", 0, 6, False, ((1, 8.0),), d3))  # a duplicate record
    refused(page_o, container, state_o, other)  # nothing moved: not a drift (identity would hold)
    refused(page_n, state_n, other, serialized=True)
    refused(page_n, state_n, other, refusals=1)
    refused(page_n, state_n, other, attestations=ExtGStateAttestations())
    refused(page_n, (3, 0, "n", 0, 6, False, None, None), other)  # unreadable
    back = _deps(page_n, container, state_n, other, attestations=attest)
    assert not layout_only_drift(back, stored)  # n -> o is no drift either

