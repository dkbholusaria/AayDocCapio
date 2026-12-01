"""Tests for the shared data-level table sorter (F-47, SP-1)."""

import os
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QTableWidget  # noqa: E402

from ui.table_sort import (  # noqa: E402
    HeaderSorter,
    date_key,
    number_key,
    rank_key,
    sort_rows,
    text_key,
)

ASC = Qt.SortOrder.AscendingOrder
DESC = Qt.SortOrder.DescendingOrder


def _parse(value):
    try:
        return datetime.strptime(value, "%d-%b-%Y").date()
    except ValueError:
        return None


def test_text_key_is_case_insensitive_and_strips():
    assert text_key("  b") == "b"
    assert text_key("Alpha") == text_key("alpha")
    assert text_key(None) == ""


def test_number_key_handles_rupees_and_sentinels():
    assert number_key("₹1,250") == 1250.0
    assert number_key("12") == 12.0
    assert number_key("NA") is None
    assert number_key("—") is None
    assert number_key(None) is None


def test_date_key_parses_and_passes_through_dates():
    key = date_key(_parse)
    assert key("05-Dec-2026") == date(2026, 12, 5)
    assert key(date(2025, 1, 2)) == date(2025, 1, 2)
    assert key(datetime(2025, 1, 2, 10, 30)) == date(2025, 1, 2)
    assert key("") is None
    assert key("junk") is None


def test_rank_key_follows_given_order_and_unknowns_last():
    key = rank_key(["High", "Medium", "Low"])
    assert key("High") == 0
    assert key("medium") == 1
    assert key("Low") == 2
    assert key("Other") == 3
    assert key("") is None


def test_sort_rows_text_ascending_and_descending():
    rows = [{"n": "b"}, {"n": "A"}, {"n": "c"}]
    keys = {0: lambda r: text_key(r["n"])}
    assert [r["n"] for r in sort_rows(rows, keys, 0, ASC)] == ["A", "b", "c"]
    assert [r["n"] for r in sort_rows(rows, keys, 0, DESC)] == ["c", "b", "A"]


def test_sort_rows_dates_chronological_not_alphabetical():
    rows = [{"d": "05-Dec-2026"}, {"d": "01-Oct-2026"}, {"d": "17-Nov-2025"}]
    keys = {0: lambda r: date_key(_parse)(r["d"])}
    ordered = [r["d"] for r in sort_rows(rows, keys, 0, ASC)]
    assert ordered == ["17-Nov-2025", "01-Oct-2026", "05-Dec-2026"]


def test_sort_rows_keeps_blanks_last_in_both_directions():
    rows = [{"d": "01-Oct-2026"}, {"d": "—"}, {"d": "17-Nov-2025"}]
    keys = {0: lambda r: date_key(_parse)(r["d"])}
    asc = [r["d"] for r in sort_rows(rows, keys, 0, ASC)]
    desc = [r["d"] for r in sort_rows(rows, keys, 0, DESC)]
    assert asc[-1] == "—" and asc[0] == "17-Nov-2025"
    assert desc[-1] == "—" and desc[0] == "01-Oct-2026"


def test_sort_rows_is_stable_for_equal_values():
    rows = [{"v": 1, "id": "a"}, {"v": 2, "id": "b"}, {"v": 1, "id": "c"}]
    keys = {0: lambda r: r["v"]}
    ordered = [r["id"] for r in sort_rows(rows, keys, 0, ASC)]
    assert ordered == ["a", "c", "b"]


def test_sort_rows_ignores_unknown_column():
    rows = [3, 1, 2]
    assert sort_rows(rows, {1: lambda r: r}, 0, ASC) == [3, 1, 2]


def test_sort_rows_survives_bad_key_function():
    rows = [{"v": 1}, {}]
    ordered = sort_rows(rows, {0: lambda r: r["v"]}, 0, ASC)
    assert ordered[0] == {"v": 1} and ordered[-1] == {}


def test_sort_rows_falls_back_on_mixed_types():
    rows = [{"v": "b"}, {"v": 2}]
    ordered = sort_rows(rows, {0: lambda r: r["v"]}, 0, ASC)
    assert len(ordered) == 2


def test_header_sorter_needs_qt_widget(qapp):
    table = QTableWidget(0, 3)
    calls = []
    sorter = HeaderSorter(
        table,
        {0: lambda r: r, 2: lambda r: r},
        on_change=lambda col, order: calls.append((col, order)),
    )
    header = table.horizontalHeader()
    assert header.isSortIndicatorShown() is False

    sorter.toggle(1)                      # no key -> ignored
    assert sorter.state.active is False
    assert calls == []

    sorter.toggle(0)
    assert sorter.state.column == 0 and sorter.state.order == ASC
    assert header.sortIndicatorSection() == 0
    assert header.isSortIndicatorShown() is True

    sorter.toggle(0)
    assert sorter.state.order == DESC
    assert header.sortIndicatorOrder() == DESC

    sorter.toggle(2)
    assert sorter.state.column == 2 and sorter.state.order == ASC
    assert calls == [(0, ASC), (0, DESC), (2, ASC)]


def test_header_sorter_sort_is_passthrough_until_a_header_is_clicked(qapp):
    table = QTableWidget(0, 2)
    sorter = HeaderSorter(table, {0: lambda r: text_key(r)})
    assert sorter.sort(["b", "a"]) == ["b", "a"]
    sorter.toggle(0)
    assert sorter.sort(["b", "a"]) == ["a", "b"]


def test_attach_item_sorting_moves_rows_and_keeps_blanks_last(qapp):
    from PyQt6.QtWidgets import QTableWidgetItem
    from ui.table_sort import attach_item_sorting

    table = QTableWidget(3, 2)
    for row, (name, status) in enumerate(
            [("Beta", "Open"), ("alpha", "Closed"), ("—", "Open")]):
        table.setItem(row, 0, QTableWidgetItem(name))
        table.setItem(row, 1, QTableWidgetItem(status))

    sorter = attach_item_sorting(table, [0, 1])
    sorter.toggle(0)
    assert [table.item(r, 0).text() for r in range(3)] == ["alpha", "Beta", "—"]
    sorter.toggle(0)
    assert [table.item(r, 0).text() for r in range(3)] == ["Beta", "alpha", "—"]

