"""Guards distilled from PITFALLS (lane U5): each rule is shown red on a plant and on near misses before the tree is judged."""
from __future__ import annotations

import textwrap

import fitz
import pytest

from scripts.static_guards import foreign_calls, mupdf_errors
from scripts.static_guards.sources import PRODUCT, tree_sources

# (path, scope, calls) -> why it may stay.  May only shrink: a new finding is fixed, not listed.
KNOWN_MUPDF_ERRORS = {
    ("controller/pdf_controller.py", "PDFController.update_toc", ("set_toc",)): (
        "no damaged outline tried so far gets past the ValueError of set_toc; fix proposed in plans/u5-mupdf-errors.diff"
    ),
    ("model/text_paint_state.py", "_Walker._invoke", ("xref_get_key",)): (
        "the same object was read two statements earlier under except Exception, so no file is known to reach it; "
        "fix proposed in plans/u5-mupdf-errors.diff"
    ),
}
KNOWN_FOREIGN_CALLS = {
    ("main.py", "SetCurrentProcessExplicitAppUserModelID", ("argtypes",)): "one str argument: ctypes passes it as wchar_t*",
}


def _errors(source: str, **others: str) -> list[tuple[str, tuple[str, ...]]]:
    sources = {"model/a.py": textwrap.dedent(source)}
    sources |= {f"model/{name}.py": textwrap.dedent(text) for name, text in others.items()}
    return [(f.where, f.calls) for f in mupdf_errors.find(sources)]


def test_the_premise_mupdf_errors_are_not_runtime_errors() -> None:
    assert not issubclass(fitz.mupdf.FzErrorBase, (RuntimeError, ValueError, OSError))
    with pytest.raises(fitz.mupdf.FzErrorBase):
        fitz.Font("no-such-font-name")


def test_a_handler_that_cannot_catch_mupdf_is_found() -> None:
    planted = """
        class Reader:
            def key(self, doc):
                try:
                    return doc.xref_get_key(5, "Matrix")
                except (RuntimeError, ValueError):
                    return None
    """
    assert _errors(planted) == [("Reader.key", ("xref_get_key",))]


@pytest.mark.parametrize(
    "handler",
    ["except Exception:", "except:", "except (RuntimeError, fitz.mupdf.FzErrorBase):", "except READ:", "except (KeyError, *READ):",
     "except shared.READ:"],
)
def test_a_covering_handler_is_not_a_finding(handler: str) -> None:
    source = f"""
        from model.shared import READ
        def key(doc):
            try:
                return doc.xref_get_key(5, "Matrix")
            {handler}
                return None
    """
    assert _errors(source, shared="READ = (RuntimeError, fitz.mupdf.FzErrorBase)") == []


def test_a_named_tuple_without_mupdf_or_without_a_definition_does_not_cover() -> None:
    source = """
        from model.shared import READ
        def key(doc):
            try:
                return doc.xref_get_key(5, "Matrix")
            except READ:
                return None
    """
    assert _errors(source, shared="READ = (RuntimeError, ValueError)") == [("key", ("xref_get_key",))]
    assert _errors(source) == [("key", ("xref_get_key",))]


def test_which_try_answers_for_a_call() -> None:
    outer_covers = """
        def f(doc):
            try:
                try:
                    doc.xref_object(1)
                except ValueError:
                    pass
            except Exception:
                pass
    """
    assert _errors(outer_covers) == []
    covering_try_is_around_the_function_not_the_call = """
        def f(doc):
            try:
                def later():
                    try:
                        doc.xref_object(1)
                    except ValueError:
                        pass
            except Exception:
                pass
    """
    assert _errors(covering_try_is_around_the_function_not_the_call) == [("f.later", ("xref_object",))]
    handler_body_is_not_covered_by_its_own_try = """
        def f(doc):
            try:
                try:
                    pass
                except ValueError:
                    doc.xref_object(1)
            except KeyError:
                pass
    """
    assert _errors(handler_body_is_not_covered_by_its_own_try) == [("f", ("xref_object",))]


def test_names_shared_with_other_libraries_need_a_document_receiver() -> None:
    source = """
        def f(array, doc, settings):
            try:
                {call}
            except ValueError:
                pass
    """
    assert _errors(source.format(call="array.tobytes()")) == []
    assert _errors(source.format(call="settings.save()")) == []
    assert _errors(source.format(call="document_settings.save()")) == []
    assert _errors(source.format(call="working_doc.save()")) == [("f", ("save",))]
    assert _errors(source.format(call="doc.tobytes()")) == [("f", ("tobytes",))]


def test_no_new_product_handler_misses_mupdf_errors() -> None:
    sources = tree_sources()
    assert len(sources) > 100, "the file listing is broken: an empty scan proves nothing"
    found = {f.key for f in mupdf_errors.find(sources)}
    assert found - set(KNOWN_MUPDF_ERRORS) == set(), "add fitz.mupdf.FzErrorBase to these handlers"
    assert set(KNOWN_MUPDF_ERRORS) - found == set(), "fixed: remove these entries from KNOWN_MUPDF_ERRORS"


def test_a_repo_helper_that_lets_the_error_through_counts_as_the_call() -> None:
    source = """
        def f(doc):
            try:
                {call}
            except (RuntimeError, ValueError):
                pass
    """
    assert _errors(source.format(call='xref_set_key_exact(doc, 1, "A", "null")')) == [("f", ("xref_set_key_exact",))]
    assert _errors(source.format(call="xref_object_exact(doc, 1)")) == []  # raises MuPdfObjectError, a RuntimeError


def _sparse_xref_pdf() -> bytes:
    """A valid one-page file whose xref table skips slot 4 (PITFALLS: such a slot makes MuPDF raise)."""
    objects = {
        1: b"<</Type/Catalog/Pages 2 0 R>>",
        2: b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 99 99]>>",
        5: b"<</X 1>>",
    }
    data, offsets = b"%PDF-1.4\n", {}
    for number, body in objects.items():
        offsets[number] = len(data)
        data += b"%d 0 obj" % number + body + b"endobj\n"
    rows = {n: b"%010d 00000 n \n" % offset for n, offset in offsets.items()}
    table = b"xref\n0 4\n0000000000 65535 f \n" + rows[1] + rows[2] + rows[3] + b"5 1\n" + rows[5]
    return data + table + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(data)


def test_which_reads_raise_what_on_a_damaged_file() -> None:
    """The rule's method lists, shown on a real file: a new PyMuPDF that changes one of these turns this red."""
    from utils.pdf_object_source import xref_object_exact, xref_set_key_exact

    with fitz.open(stream=_sparse_xref_pdf(), filetype="pdf") as doc:
        with pytest.raises(fitz.mupdf.FzErrorBase):
            xref_set_key_exact(doc, 3, "A", "<<")
        for read in (lambda: doc.xref_get_key(4, "A"), lambda: doc.xref_get_keys(4), lambda: doc.extract_font(4)):
            with pytest.raises(fitz.mupdf.FzErrorBase):
                read()
        with pytest.raises(RuntimeError):
            doc.xref_object(4)
        with pytest.raises(RuntimeError):
            xref_object_exact(doc, 4)


def test_xref_object_needs_only_a_runtime_error_handler() -> None:
    source = """
        def f(doc):
            try:
                doc.xref_object(4)
                {more}
            except {caught}:
                pass
    """
    assert _errors(source.format(more="pass", caught="RuntimeError")) == []
    assert _errors(source.format(more="pass", caught="ValueError")) == [("f", ("xref_object",))]
    assert _errors(source.format(more="doc.xref_get_keys(4)", caught="RuntimeError")) == [("f", ("xref_get_keys",))]


def test_a_tuple_named_inside_a_class_or_function_is_resolved() -> None:
    source = """
        class Reader:
            READ = ({names})
            def key(self, doc):
                local = ({names})
                try:
                    doc.xref_object(1)
                except {used}:
                    pass
    """
    for used in ("self.READ", "local"):
        assert _errors(source.format(names="KeyError, Exception", used=used)) == []
        assert _errors(source.format(names="KeyError, ValueError", used=used)) == [("Reader.key", ("xref_object",))]


def test_a_second_definition_that_does_not_cover_is_not_hidden_by_the_first() -> None:
    source = """
        def one():
            caught = (Exception,)
        def two(doc):
            caught = (ValueError,)
            try:
                doc.xref_object(1)
            except caught:
                pass
    """
    assert _errors(source) == [("two", ("xref_object",))]


def test_except_star_and_the_pymupdf_name_are_seen() -> None:
    assert _errors("try:\n    doc.xref_object(1)\nexcept* ValueError:\n    pass") == [("<module>", ("xref_object",))]
    assert _errors('try:\n    pymupdf.open("x")\nexcept OSError:\n    pass') == [("<module>", ("pymupdf.open",))]


def _foreign(source: str) -> list[tuple[str, tuple[str, ...]]]:
    return [(f.function, f.missing) for f in foreign_calls.find({"a.py": "import ctypes\n" + textwrap.dedent(source)})]


def test_an_undeclared_handle_is_found_through_every_way_to_name_the_library() -> None:
    use = "\nhandle = {k}.GetCurrentProcess()\n{k}.K32GetProcessMemoryInfo(handle, 0, 0)\n"
    expected = [("GetCurrentProcess", ("restype",)), ("K32GetProcessMemoryInfo", ("argtypes",))]
    assert _foreign(use.format(k="ctypes.windll.kernel32")) == expected
    assert _foreign("k = ctypes.windll.kernel32" + use.format(k="k")) == expected
    assert _foreign('k = ctypes.WinDLL("kernel32", use_last_error=True)' + use.format(k="k")) == expected
    assert _foreign("call = ctypes.windll.kernel32.GetCurrentProcess\nhandle = call()") == expected[:1]


def test_declared_calls_and_safe_shapes_are_not_findings() -> None:
    declared = """
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        handle = k.GetCurrentProcess()
        k.K32GetProcessMemoryInfo(handle, 0, 0)
    """
    assert _foreign(declared) == []
    assert _foreign("ctypes.windll.user32.AllowSetForegroundWindow(-1)") == []
    assert _foreign("tick = ctypes.windll.kernel32.GetTickCount64\ntick.restype = ctypes.c_ulonglong\nnow = tick()") == []
    assert _foreign("ok = ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(4))") == []
    assert _foreign("size = ctypes.sizeof(ctypes.c_int)") == []


def test_a_large_literal_needs_argtypes() -> None:
    assert _foreign(f"ctypes.windll.kernel32.Sleep({2**31})") == [("Sleep", ("argtypes",))]


def test_no_new_undeclared_windows_call() -> None:
    sources = tree_sources((*PRODUCT, "scripts/"))
    assert "scripts/run_suite.py" in sources
    found = {f.key for f in foreign_calls.find(sources)}
    assert found - set(KNOWN_FOREIGN_CALLS) == set(), "set restype / argtypes before the call"
    assert set(KNOWN_FOREIGN_CALLS) - found == set(), "fixed: remove these entries from KNOWN_FOREIGN_CALLS"
