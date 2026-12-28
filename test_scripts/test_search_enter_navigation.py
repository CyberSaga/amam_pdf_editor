from __future__ import annotations

import fitz
from PySide6.QtWidgets import QStyledItemDelegate

from view.pdf_view import PDFView


def _results() -> list[tuple[int, str, fitz.Rect]]:
    return [
        (1, "first", fitz.Rect(10, 10, 20, 20)),
        (2, "second", fitz.Rect(30, 30, 40, 40)),
    ]


def test_enter_searches_once_then_cycles_results(qapp) -> None:
    view = PDFView()
    searches: list[str] = []
    jumps: list[tuple[int, fitz.Rect]] = []
    view.sig_search.connect(searches.append)
    view.sig_jump_to_result.connect(lambda page, rect: jumps.append((page, rect)))
    try:
        view.search_input.setText("needle")
        view._trigger_search()
        assert searches == ["needle"]

        view.display_search_results(_results())
        view._trigger_search()
        view._trigger_search()

        assert searches == ["needle"]
        assert [page for page, _rect in jumps] == [1, 2]
        assert view.current_search_index == 1
    finally:
        view.close()
        view.deleteLater()


def test_enter_does_not_navigate_while_results_are_streaming(qapp) -> None:
    view = PDFView()
    searches: list[str] = []
    jumps: list[tuple[int, fitz.Rect]] = []
    view.sig_search.connect(searches.append)
    view.sig_jump_to_result.connect(lambda page, rect: jumps.append((page, rect)))
    try:
        view.search_input.setText("needle")
        view._trigger_search()
        view.append_search_results(_results()[:1])

        view._trigger_search()

        assert searches == ["needle"]
        assert jumps == []
        assert view.search_status_label.text() == "搜尋中..."
    finally:
        view.close()
        view.deleteLater()


def test_streamed_results_do_not_measure_every_earlier_row_again(qapp) -> None:
    """6486 hits in 402 batches measured 1.3 million rows: the window stood still for up to 5 s."""

    class CountingDelegate(QStyledItemDelegate):
        measured = 0

        def sizeHint(self, option, index):  # noqa: N802 (Qt override)
            CountingDelegate.measured += 1
            return super().sizeHint(option, index)

    view = PDFView()
    delegate = CountingDelegate()
    try:
        rows = view.search_results_list
        rows.setItemDelegate(delegate)
        for page in range(1, 101):
            view.append_search_results([(page, f"hit {n}", fitz.Rect(0, 0, 9, 9)) for n in range(10)])
            rows.doItemsLayout()  # what the event loop does between two batches
        assert rows.count() == len(view.current_search_results) == 1000
        assert CountingDelegate.measured < 1000  # about 50 000 when each batch measures every row
    finally:
        view.search_results_list.setItemDelegate(QStyledItemDelegate(view.search_results_list))
        view.close()
        view.deleteLater()


def test_a_result_row_shows_the_snippet_as_the_model_gave_it(qapp) -> None:
    view = PDFView()
    try:
        view.append_search_results([(3, "…the <b>words</b> beside it", fitz.Rect(0, 0, 9, 9))])
        view.display_search_results([*view.current_search_results, (4, "short", fitz.Rect(0, 0, 9, 9))])
        first, second = (view.search_results_list.item(i) for i in range(2))
        assert first.text() == "頁 3: …the <b>words</b> beside it"
        assert second.text() == "頁 4: short" and second.toolTip() == "short"
        assert "&lt;b&gt;" in first.toolTip()  # document text is never read as markup
    finally:
        view.close()
        view.deleteLater()


def test_editing_query_forces_a_new_search(qapp) -> None:
    view = PDFView()
    searches: list[str] = []
    view.sig_search.connect(searches.append)
    try:
        view.search_input.setText("first")
        view._trigger_search()
        view.display_search_results(_results())

        view.search_input.setText("second")
        view._on_search_query_edited("second")
        view._trigger_search()

        assert searches == ["first", "second"]
    finally:
        view.close()
        view.deleteLater()
