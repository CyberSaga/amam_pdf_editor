"""B7 step 7 (OA-20261220-03 = A, D62): a vector delete lets the screen repaint through every whole-document pass.

Red first.  The first delete of a session pumps too (it used to run whole: 52 s on a 334k-xref file); the source match
and the outcome check against the published handle yield like the digest passes; the outcome check is the LAST pumped
stage, and what the one known ungated writer can touch (a page object) is read again after its last yield; an exception
out of a yield refuses the delete and publishes nothing; a small document never pumps.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from model.object_op_refusal import ObjectOpRefusal  # noqa: E402
from model.vector_paths import commit as commit_module  # noqa: E402
from model.vector_paths import commit_state as cs  # noqa: E402
from test_scripts.test_vector_owner_draft import LINE, SQUARE, _history, _objects, _open, _page_stream, _plan  # noqa: E402

PASSES = ("_match_source", "digest_table", "_source_mismatches")


def _pass_of_yield() -> str:
    """The pass a yield came from: the nearest frame named in ``PASSES``, else the step's own function."""
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_name in PASSES:
            return frame.f_code.co_name
        if frame.f_code.co_name == "_attempt":
            return "_attempt"
        frame = frame.f_back
    return "?"


_OPENED: list = []


@pytest.fixture(autouse=True)
def _close_models():
    yield
    while _OPENED:
        _OPENED.pop().close()  # a published FILE draft holds its ``live_`` file open until then


@pytest.fixture(params=["ram", "file"])
def rung(request) -> str:
    return request.param


def _ready(tmp_path, rung: str):
    model = _open(tmp_path)
    _OPENED.append(model)
    if rung == "file":
        model.set_file_rung_latch(model.get_active_session_id(), True)
    return model, *_plan(model)


def test_the_first_delete_yields_in_every_whole_document_pass(tmp_path, monkeypatch, rung):
    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    model, token, plan = _ready(tmp_path, rung)
    assert model.vector_last_pass_ms <= 400.0  # a first delete: nothing measured yet
    seen: list[str] = []
    assert model.record_vector_delete(plan, token, on_yield=lambda _d, _t: seen.append(_pass_of_yield())) is not None
    slots = model.doc.xref_length() - 1
    assert seen.count("_match_source") >= slots - 1 and seen.count("_source_mismatches") >= slots - 1, seen
    assert seen.count("digest_table") >= 2 * (slots - 1), seen
    assert SQUARE not in _page_stream(model) and LINE in _page_stream(model)


def test_the_outcome_check_is_the_last_pumped_stage(tmp_path, monkeypatch, rung):
    """The after-image and the packed tables are made before it: nothing long runs unpumped after the check."""
    from model import doc_bytes

    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    model, token, plan = _ready(tmp_path, rung)
    events: list[str] = []
    for owner, name in ((doc_bytes, "serialize_in_memory"), (doc_bytes, "save_private"), (cs, "pack_table")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, _r=real, _n=name, **k: (events.append(_n), _r(*a, **k))[1])
    assert model.record_vector_delete(plan, token, on_yield=lambda _d, _t: events.append(_pass_of_yield())) is not None
    published = events[: len(events) - events[::-1].index("_source_mismatches")]
    assert "_source_mismatches" in published
    after = events[len(published):]
    assert not {"serialize_in_memory", "save_private", "pack_table", "_attempt", "digest_table"} & set(after), after


def _rotate_page_2(source) -> None:
    source.xref_set_key(source.page_xref(1), "Rotate", "0")  # what ``content_textpage`` can leave (D57)


def _edit_the_own_stream(source) -> None:
    xref = source[0].get_contents()[0]
    source.update_stream(xref, source.xref_stream(xref) + b"\n% written during a pump\n")


def _edit_the_own_stream_dictionary(source) -> None:
    source.xref_set_key(source[0].get_contents()[0], "B7Probe", "(x)")


def _repoint_the_own_contents(source) -> None:
    source.xref_set_key(source.page_xref(0), "Contents", f"[ {source[0].get_contents()[0]} 0 R {source[1].get_contents()[0]} 0 R ]")


def _touch_the_trailer(source) -> None:
    source.xref_set_key(-1, "B7Probe", "(x)")


def _grow_the_table(source) -> None:
    source.get_new_xref()


def _swap_the_pages(source) -> None:
    source.move_page(1, 0)


LATE_WRITES = (
    _rotate_page_2, _edit_the_own_stream, _edit_the_own_stream_dictionary, _repoint_the_own_contents, _touch_the_trailer,
    _grow_the_table, _swap_the_pages,
)


@pytest.mark.parametrize("write", LATE_WRITES, ids=lambda f: f.__name__.strip("_"))
def test_what_is_written_at_the_last_yield_of_the_outcome_check_still_refuses(tmp_path, monkeypatch, rung, write):
    """An ungated writer that a pump runs after its object was compared (lane review S1): the page objects, the page
    list, the table length, the trailer and everything the delete replaces are read again after the last yield."""
    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    model, token, plan = _ready(tmp_path, rung)
    source, history, last = model.doc, _history(model), model.doc.xref_length() - 1
    wrote = []

    def on_yield(done: int, total: int) -> None:
        if _pass_of_yield() == "_source_mismatches" and done == last and not wrote:
            write(source)
            wrote.append(done)

    assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
    assert wrote and model.last_object_op_refusal.reason == ObjectOpRefusal.VECTOR_COMMIT_REJECTED
    assert model.doc is source and _history(model) == history


def _in_frame(name: str) -> bool:
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_name == name:
            return True
        frame = frame.f_back
    return False


@pytest.mark.parametrize("where", ["_write_before_image", "_write_after_image", "_match_source"])
def test_a_handlers_os_error_is_not_a_full_disk(tmp_path, monkeypatch, where):
    """Lane review S2: a pump inside the FILE rung's writes runs handlers of the whole application; an ``OSError`` of
    theirs says nothing about our file, so it is no "free some disk space" and does not clear the FILE latch."""
    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    model, token, plan = _ready(tmp_path, "file")
    source, raised = model.doc, []

    def on_yield(_done: int, _total: int) -> None:
        if _in_frame(where):
            raised.append(where)
            raise PermissionError(13, "some handler's file")

    assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
    assert raised and model.last_object_op_refusal.reason == ObjectOpRefusal.OPERATION_FAILED
    assert model.doc is source and model.file_rung_latched(model.get_active_session_id())


@pytest.mark.parametrize("where", PASSES)
def test_an_exception_out_of_a_yield_refuses_and_publishes_nothing(tmp_path, monkeypatch, rung, where):
    """Never swallowed as "this object does not load": the per-object handlers do not enclose the yields."""
    monkeypatch.setattr(cs, "PACE_MS", 0.0)
    model, token, plan = _ready(tmp_path, rung)
    source, before, history = model.doc, _objects(model.doc), _history(model)

    def on_yield(_done: int, _total: int) -> None:
        if _pass_of_yield() == where:
            raise RuntimeError(f"injected in {where}")

    assert model.record_vector_delete(plan, token, on_yield=on_yield) is None
    assert model.last_object_op_refusal.reason == ObjectOpRefusal.OPERATION_FAILED
    assert model.doc is source and _objects(source) == before and _history(model) == history
    assert not model.write_gate.active and model.edit_count == 0


def test_a_small_document_never_pumps(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "PACE_MS", 60_000.0)  # "the whole delete is shorter than the pace", whatever the machine
    model, token, plan = _ready(tmp_path, "ram")
    calls: list = []
    assert model.record_vector_delete(plan, token, on_yield=lambda d, t: calls.append((d, t))) is not None
    assert calls == []


def test_the_pacer_counts_work_between_pumps_not_pump_time():
    calls: list = []

    def slow_pump(done: int, total: int) -> None:
        calls.append((done, total))
        time.sleep(0.03)

    pace = cs.Pacer(slow_pump, every_ms=20.0)
    pace(1, 9)
    assert calls == []  # no work yet
    time.sleep(0.025)
    pace(2, 9)
    pace(3, 9)  # right after a 30 ms pump: the pump's own time is not work
    assert calls == [(2, 9)]
    pace(9, 9)
    assert calls == [(2, 9)]  # the end of a pass is no reason by itself ...
    finals = cs.Pacer(slow_pump, finals=True, every_ms=60_000.0)
    finals(9, 9)
    assert calls[-1] == (9, 9)  # ... unless asked for
    finals.step()
    assert len(calls) == 2
    cs.Pacer(None, every_ms=0.0)(1, 1)  # no pump: inert


def test_the_outcome_check_reads_the_same_with_and_without_a_pacer(tmp_path):
    model = _open(tmp_path)
    doc = model.doc
    nothing: frozenset[int] = frozenset()
    assert commit_module._source_mismatches(doc, doc, -2, nothing, nothing) == []
    assert commit_module._source_mismatches(doc, doc, -2, nothing, nothing, cs.Pacer(lambda _d, _t: None, every_ms=0.0)) == []


def test_the_outcome_check_makes_the_canonical_text_once_per_pair(tmp_path, monkeypatch, rung):
    """The published object and the draft's nearly always print alike, and the canonical text is most of the check's time."""
    model, token, plan = _ready(tmp_path, rung)
    commit_module._canon_of_last.cache_clear()
    seen: list = []
    real = commit_module._source_mismatches

    def watched(*args):
        before = commit_module._canon_of_last.cache_info()
        try:
            return real(*args)
        finally:
            after = commit_module._canon_of_last.cache_info()
            seen.append((after.hits - before.hits, after.misses - before.misses))

    monkeypatch.setattr(commit_module, "_source_mismatches", watched)
    assert model.record_vector_delete(plan, token) is not None
    ((hits, misses),) = seen
    assert misses and hits >= misses - 1, seen
