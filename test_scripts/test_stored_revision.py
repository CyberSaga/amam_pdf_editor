"""B7 drafts 6b step (i): ``StoredRevision``, the one storage type of a vector command's boundary (design 2.1).

Step (i) has the RAM form only (``DocSnapshot``).  Every site that treats a boundary as ``bytes`` reads it through
the type's API, so a non-RAM revision (the FILE form of steps iv-vi; here a test double whose every bytes-like use
fails the test) never reaches ``bytes(...)``, ``len()``, ``==`` or ``_restore_doc_from_snapshot``.  The last tests
pin the readers of the boundary attributes (design test 11).  Model layer, no Qt.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest

from model import edit_commands as ec
from model.edit_commands import (
    CommandManager,
    DocSnapshot,
    SnapshotCommand,
    StoredRevision,
    VectorDeleteCommand,
    ram_bytes_of,
    revision_hash,
    revision_size,
)

REPO = Path(__file__).resolve().parents[1]


def _blake(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


class _NonRam(StoredRevision):
    """A non-RAM revision: size, hash and metadata only.  Any bytes-like use of it fails."""

    is_ram = False

    def __init__(self, data: bytes, book=None, xref_epoch=None, page_state=None) -> None:
        self._size, self._hash = len(data), _blake(data)
        self.book, self.xref_epoch, self.page_state = book, xref_epoch, page_state
        self.hash_calls = 0

    @property
    def size(self) -> int:
        return self._size

    def content_hash(self) -> bytes:
        self.hash_calls += 1
        return self._hash

    def ram_snapshot(self) -> bytes:
        raise TypeError("not a RAM revision")

    def with_metadata(self, book, xref_epoch, page_state) -> _NonRam:
        twin = _NonRam(b"", book, xref_epoch, page_state)
        twin._size, twin._hash = self._size, self._hash
        return twin

    def __bytes__(self) -> bytes:
        raise AssertionError("a non-RAM revision was read as bytes")

    def __len__(self) -> int:
        raise AssertionError("a non-RAM revision was measured with len()")

    def __eq__(self, other) -> bool:
        raise AssertionError("a non-RAM revision was compared as bytes")

    def __hash__(self) -> int:
        raise AssertionError("a non-RAM revision was put in a content-keyed set")

    def __contains__(self, item) -> bool:
        raise AssertionError("a non-RAM revision was searched as bytes")


class _Model:
    """Records the restores a SnapshotCommand asks for."""

    def __init__(self) -> None:
        self.restored: list = []

    def _restore_doc_from_snapshot(self, snapshot) -> None:
        self.restored.append(snapshot)

    def refresh_structural_indexes(self, pages) -> None:
        pass


class _Exact:
    def to_bytes(self) -> bytes:
        return b"sidecar"


def _vector(model, before, after) -> VectorDeleteCommand:
    return VectorDeleteCommand(
        model, "vector_delete", [1], before, after, "v",
        digest_before=b"t0" * 4, digest_after=b"t1" * 4, exact_before=_Exact(), exact_after=_Exact(),
    )


# ---- the type API -----------------------------------------------------------------------------------------------------
def test_a_doc_snapshot_is_the_ram_form_of_a_stored_revision():
    snap = DocSnapshot.of(b"%PDF-1.7 body", None, xref_epoch=3, page_state={"w": [1]})
    assert isinstance(snap, StoredRevision) and snap.is_ram
    assert snap.size == len(b"%PDF-1.7 body")
    assert snap.ram_snapshot() is snap  # the bytes and the metadata riding on them, not a copy
    assert (snap.book, snap.xref_epoch, snap.page_state) == (None, 3, {"w": [1]})


def test_the_content_hash_is_blake2b_256_computed_once(monkeypatch):
    calls: list[int] = []
    real = ec._blake2b_256

    def counting(data):
        calls.append(len(data))
        return real(data)

    monkeypatch.setattr(ec, "_blake2b_256", counting)
    snap = DocSnapshot.of(b"abc" * 100, None)
    assert snap.content_hash() == _blake(b"abc" * 100) and len(snap.content_hash()) == 32
    assert snap.content_hash() is snap.content_hash()
    assert calls == [300]  # lazily, once
    empty = DocSnapshot.of(b"", None)
    assert empty.size == 0 and empty.content_hash() == _blake(b"")


def test_with_metadata_is_a_new_revision_and_the_original_is_unchanged(monkeypatch):
    snap = DocSnapshot.of(b"xyz" * 10, None, xref_epoch=1, page_state={"a": 1})
    digest = snap.content_hash()
    calls: list = []
    monkeypatch.setattr(ec, "_blake2b_256", lambda data: calls.append(data) or _blake(data))
    other = snap.with_metadata(None, 9, {"b": 2})
    assert other is not snap and isinstance(other, DocSnapshot)
    assert bytes(other) == bytes(snap) and other.content_hash() == digest and calls == []  # the cached hash rides along
    assert (other.xref_epoch, other.page_state) == (9, {"b": 2})
    assert (snap.xref_epoch, snap.page_state) == (1, {"a": 1})


def test_the_helpers_take_plain_bytes_and_any_revision_and_refuse_other_types():
    assert revision_size(b"abcd") == 4 and revision_hash(b"abcd") == _blake(b"abcd") and ram_bytes_of(b"abcd") == b"abcd"
    assert revision_size(b"") == 0
    snap = DocSnapshot.of(b"abcd", None)
    assert revision_size(snap) == 4 and revision_hash(snap) == _blake(b"abcd") and ram_bytes_of(snap) is snap
    other = _NonRam(b"q" * 12)
    assert revision_size(other) == 12 and revision_hash(other) == _blake(b"q" * 12)
    with pytest.raises(TypeError):
        ram_bytes_of(other)
    for bad in (None, "text", 12, [b"a"]):
        for helper in (revision_size, revision_hash, ram_bytes_of):
            with pytest.raises(TypeError):
                helper(bad)


# ---- the migrated sites ---------------------------------------------------------------------------------------------------
def test_snapshot_chunks_and_the_budget_hold_ram_boundaries_only():
    model = _Model()
    after = DocSnapshot.of(b"b" * 10, None)
    plain = SnapshotCommand(model, "x", [1], _NonRam(b"a" * 50), after, "d")
    assert plain._snapshot_chunks() == (after,) and plain._snapshot_chunks()[0] is after
    assert plain._byte_size() == 10
    vector = _vector(model, _NonRam(b"a" * 50), DocSnapshot.of(b"c" * 20, None))
    chunks = vector._snapshot_chunks()
    assert len(chunks) == 4 and chunks[0] is vector._after_bytes
    assert vector._byte_size() == 20 + 8 + 8 + len(b"sidecar\x00sidecar")
    cm = CommandManager()
    cm._undo_stack.extend([plain, vector])
    assert cm._unique_byte_total() == 10 + 20 + 8 + 8 + len(b"sidecar\x00sidecar")


def test_a_non_ram_revision_never_reaches_the_restore():
    model = _Model()
    after = DocSnapshot.of(b"after", None)
    cmd = SnapshotCommand(model, "x", [1], _NonRam(b"before"), after, "d")
    with pytest.raises(TypeError):
        cmd.undo()
    assert model.restored == []
    cmd.execute()
    assert len(model.restored) == 1 and model.restored[0] is after  # the RAM form with its metadata, not a copy


def test_dedup_direction_rule_ram_bytes_file_hash_mixed_never(caplog):
    def pair(prev_after, curr_before):
        model = _Model()
        cm = CommandManager()
        prev = SnapshotCommand(model, "x", [1], DocSnapshot.of(b"0", None), prev_after, "p")
        curr = SnapshotCommand(model, "x", [1], curr_before, DocSnapshot.of(b"9", None), "c")
        cm._undo_stack.extend([prev, curr])
        cm._dedup_top_snapshot_pair()
        return prev, curr

    prev, curr = pair(_NonRam(b"x" * 16, xref_epoch=1), _NonRam(b"x" * 16, xref_epoch=1))
    assert curr._before_bytes is prev._after_bytes
    prev, curr = pair(_NonRam(b"x" * 16, xref_epoch=1), _NonRam(b"x" * 16, xref_epoch=2))
    assert curr._before_bytes is not prev._after_bytes  # equal content, different metadata (D26)
    prev, curr = pair(_NonRam(b"x" * 16), _NonRam(b"y" * 16))
    assert curr._before_bytes is not prev._after_bytes  # same size, different content
    prev, curr = pair(_NonRam(b"x" * 16), _NonRam(b"x" * 17))
    assert curr._before_bytes is not prev._after_bytes
    assert prev._after_bytes.hash_calls == 0 and curr._before_bytes.hash_calls == 0  # size decides first
    with caplog.at_level(logging.DEBUG, logger="model.edit_commands"):
        a, b = DocSnapshot.of(b"r" * 33, None), DocSnapshot.of(b"r" * 33, None)
        prev, curr = pair(a, b)
    assert curr._before_bytes is a
    assert any("33 bytes shared" in r.getMessage() for r in caplog.records)
    # RAM/RAM compares bytes directly: no hash is computed (the cost claim, 12-19)
    a, b = DocSnapshot.of(b"r" * 33, None), DocSnapshot.of(b"r" * 33, None)
    pair(a, b)
    assert a._content_hash is None and b._content_hash is None
    # a mixed pair is never deduplicated (design 2.7: never re-point a FILE boundary at RAM, never alias a
    # FILE revision into a plain RAM command)
    ram, non_ram = DocSnapshot.of(b"m" * 8, None), _NonRam(b"m" * 8)
    prev, curr = pair(ram, non_ram)
    assert curr._before_bytes is non_ram and non_ram.hash_calls == 0
    prev, curr = pair(non_ram, ram)
    assert curr._before_bytes is ram and non_ram.hash_calls == 0


def test_stamp_live_epoch_restamps_through_the_revision():
    model = SimpleNamespace(xref_epoch=7, capture_page_state=lambda: {"p": 1})
    other = ec._stamp_live_epoch(model, _NonRam(b"z" * 8))
    assert isinstance(other, _NonRam) and (other.xref_epoch, other.page_state, other.size) == (7, {"p": 1}, 8)
    snap = DocSnapshot.of(b"z" * 8, None)
    stamped = ec._stamp_live_epoch(model, snap)
    assert stamped is not snap and stamped.xref_epoch == 7 and snap.xref_epoch is None and bytes(stamped) == b"z" * 8
    kept = DocSnapshot.of(b"z", None, xref_epoch=3)
    assert ec._stamp_live_epoch(model, kept) is kept


def test_the_history_candidate_opens_the_ram_form_and_refuses_a_non_ram_one(monkeypatch):
    from model.vector_paths import history

    src = fitz.open()
    src.new_page(width=100, height=100)
    data = src.tobytes(garbage=0)
    src.close()
    model = SimpleNamespace(_reauthenticate_if_needed=lambda doc: doc)
    doc = history.candidate_from(model, DocSnapshot.of(data, None))
    try:
        assert doc.page_count == 1
    finally:
        doc.close()
    opened: list = []
    monkeypatch.setattr(fitz, "open", lambda *a, **k: opened.append(a))
    with pytest.raises(TypeError):
        history.candidate_from(model, _NonRam(data))
    with pytest.raises(TypeError):  # a non-RAM revision with no file opens on no rung (6b step iv)
        history.candidate_from(model, _NonRam(data), live_path=Path("live_unused.pdf"))
    assert opened == []


# ---- design test 11: the readers of a boundary are pinned ---------------------------------------------------------------
_ATTRS = ("_before" + "_bytes", "_after" + "_bytes")
_READER = re.compile(
    r"\.(?:" + "|".join(_ATTRS) + r"|before" + r"_bytes)\b"  # attribute reads and writes
    + r"|[\"'](?:" + "|".join(_ATTRS) + r")[\"']"  # getattr / setattr by name
)
_ROOTS = ("model", "controller", "view", "utils", "scripts", "test_scripts", "src")  # plus the top-level modules
_SKIP_DIRS = {"__pycache__", "test_files"}

# Every file that touches a boundary by name, with its count.  A new reader must go through StoredRevision's API
# (``revision_size`` / ``revision_hash`` / ``ram_bytes_of`` / ``.ram_snapshot()``) and be added here on purpose.
# Since 6b step (iv) a FILE revision can reach the history tests, so they read and rebuild a boundary through the API
# (test_vector_history_candidate.py ``stored_content`` / ``with_content`` / ``as_file``), never ``bytes(...)`` or ``in``.
EXPECTED_READERS = {
    # SnapshotCommand init/chunks/execute/undo/stored_boundaries (6b iii: the sweep's one reader), VectorDeleteCommand
    # chunks, dedup; 6b step (vi): the spill before eviction reads both boundaries and sets them on the command or clone
    "model/edit_commands.py": 17,
    "model/vector_paths/history.py": 2,  # the candidate seam (the rung choice picks the boundary once)
    "test_scripts/test_stored_revision.py": 14,
    "test_scripts/test_undo_memory_budget.py": 6,  # identity asserts on dedup (form-neutral: ``is`` / ``is not``)
    # 6b step (v): ``_boundaries`` (both, read through revision_size / revision_hash / is_ram) and the history-free
    # result's ``before_bytes.is_ram``
    "test_scripts/test_vector_commit_file_rung.py": 3,
    "test_scripts/test_vector_delete_model.py": 3,
    # tamper / unreadable / FILE-form swaps through the API helpers, metadata, chunk identities
    "test_scripts/test_vector_history_candidate.py": 17,
    "test_scripts/test_vector_history_controller.py": 4,  # tamper through stored_content / with_content
    "test_scripts/test_vector_history_file_rung.py": 9,  # FILE-backed commands made by the step-iv writer
    # 6b step (vi): identity (``is`` / ``is not``), form (is_ram / FileRevision) and (size, hash) through the API helpers
    "test_scripts/test_vector_spill_before_eviction.py": 56,
}


def _readers(root: Path) -> dict[str, int]:
    found: dict[str, int] = {}
    paths = [*root.glob("*.py")]
    for folder in _ROOTS:
        paths += (root / folder).rglob("*.py")
    for path in paths:
        rel = path.relative_to(root)
        if _SKIP_DIRS & set(rel.parts[:-1]):
            continue
        text = path.read_text(encoding="utf-8-sig")  # an unreadable file fails the pin, never skips it
        n = len(_READER.findall(text))
        if n:
            found[rel.as_posix()] = n
    return found


def test_the_pin_sees_attribute_and_by_name_readers(tmp_path):
    (tmp_path / "model" / "sub").mkdir(parents=True)
    attr = _ATTRS[0]
    (tmp_path / "model" / "sub" / "a.py").write_text(f"x = cmd.{attr}\ny = result.before{'_bytes'}\n", encoding="utf-8")
    (tmp_path / "b.py").write_text(f"getattr(cmd, '{_ATTRS[1]}')\nz = rss_before{'_bytes'}\n", encoding="utf-8")
    for elsewhere in ("build", ".venv"):  # build output and environments are not the code
        (tmp_path / elsewhere).mkdir()
        (tmp_path / elsewhere / "c.py").write_text(f"cmd.{attr}\n", encoding="utf-8")
    assert _readers(tmp_path) == {"model/sub/a.py": 2, "b.py": 1}


def test_every_reader_of_a_boundary_is_listed():
    assert _readers(REPO) == EXPECTED_READERS
