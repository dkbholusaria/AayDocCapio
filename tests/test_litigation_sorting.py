"""F-47 SP-2 — sorting on the litigation tables (Litigation hub).

Covers the dashboard header sort (dates, urgency rank, selection kept), and
the GSTAT / ITAT / matters-fee key maps. Offscreen; synthetic rows only.
"""

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402

from core.litigation.model import UnifiedCase  # noqa: E402

ASC = Qt.SortOrder.AscendingOrder
DESC = Qt.SortOrder.DescendingOrder


class _Handlers:
    matter_options = staticmethod(lambda: [])

    def __getattr__(self, name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


def _case(native, **extra):
    values = dict(
        uid=f"it:{native}", module="it", native_id=native,
        client_pan="AABCP1234F", client_name="Sample Client",
        title=f"Notice {native}", assessment_year="2025-26",
        status="Open", urgency="High", case_type="notice",
    )
    values.update(extra)
    return UnifiedCase(**values)


def _dashboard(qapp):
    from ui.litigation.dashboard import LitigationDashboard
    dash = LitigationDashboard(_Handlers())
    dash.resize(1400, 800)
    return dash


def _client_column():
    from ui.litigation.dashboard import _COLS
    return _COLS.index("Client")


def _urgency_column():
    from ui.litigation.dashboard import _COLS
    return _COLS.index("Urgency")


def _due_column():
    from ui.litigation.dashboard import _COLS
    return _COLS.index("Reply due")


def test_default_order_stays_urgency_first(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("low", client_name="C client", urgency="Low"),
        _case("high", client_name="Z client", urgency="High"),
        _case("mid", client_name="A client", urgency="Medium"),
    ], [])
    assert [c.urgency for c in dash._rows] == ["High", "Medium", "Low"]
    assert dash._table.horizontalHeader().isSortIndicatorShown() is False


def test_clicking_client_sorts_by_client_and_toggles(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("b", client_name="Beta", urgency="Low"),
        _case("a", client_name="alpha", urgency="High"),
        _case("c", client_name="Gamma", urgency="Medium"),
    ], [])
    col = _client_column()
    dash._sorter.toggle(col)
    assert [c.client_name for c in dash._rows] == ["alpha", "Beta", "Gamma"]
    dash._sorter.toggle(col)
    assert [c.client_name for c in dash._rows] == ["Gamma", "Beta", "alpha"]
    header = dash._table.horizontalHeader()
    assert header.isSortIndicatorShown() is True
    assert header.sortIndicatorOrder() == DESC


def test_reply_due_sorts_by_date_not_text(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("a", due="05-Dec-2026", due_date=date(2026, 12, 5)),
        _case("b", due="17-Nov-2025", due_date=date(2025, 11, 17)),
        _case("c", due="01-Oct-2026", due_date=date(2026, 10, 1)),
        _case("d", due="", due_date=None),
    ], [])
    dash._sorter.toggle(_due_column())
    assert [c.native_id for c in dash._rows] == ["b", "c", "a", "d"]
    dash._sorter.toggle(_due_column())
    assert dash._rows[-1].native_id == "d"      # blank stays last


def test_urgency_sorts_high_medium_low_blank(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("none", urgency=""),
        _case("low", urgency="Low"),
        _case("high", urgency="High"),
        _case("mid", urgency="Medium"),
    ], [])
    dash._sorter.toggle(_urgency_column())
    assert [c.urgency for c in dash._rows] == ["High", "Medium", "Low", ""]


def test_sort_keeps_the_selected_case_open_in_the_side_pane(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("z", client_name="Zed", title="Zed notice"),
        _case("a", client_name="Aarav", title="Aarav notice"),
    ], [])
    # select the Zed row whatever its position, then sort by Client
    for row, case in enumerate(dash._rows):
        if case.native_id == "z":
            dash._table.selectRow(row)
            break
    assert dash._selected_case is not None
    dash._sorter.toggle(_client_column())
    assert dash._selected_case.native_id == "z"
    assert dash._table.currentRow() == dash._rows.index(dash._selected_case)


def test_sort_survives_a_filter_change(qapp):
    dash = _dashboard(qapp)
    dash.set_data([
        _case("b", client_name="Beta"),
        _case("a", client_name="alpha"),
    ], [])
    dash._sorter.toggle(_client_column())
    dash._search.setText("a")          # matches both (pan contains 'a')
    assert [c.client_name for c in dash._rows] == ["alpha", "Beta"]


def test_gstat_keys_cover_every_column():
    from ui.litigation.gstat_view import _COLS, _SORT_KEYS
    assert set(_SORT_KEYS) == set(range(len(_COLS)))


def test_gstat_date_fields_sort_chronologically():
    from ui.litigation.gstat_view import _SORT_KEYS
    rows = [
        {"next_hearing": "05-Dec-2026"},
        {"next_hearing": "17-Nov-2025 11:30"},
        {"next_hearing": ""},
        {"next_hearing": "01-Oct-2026"},
    ]
    from ui.table_sort import sort_rows
    ordered = sort_rows(rows, _SORT_KEYS, 8, ASC)
    assert [r["next_hearing"] for r in ordered] == [
        "17-Nov-2025 11:30", "01-Oct-2026", "05-Dec-2026", ""]


def test_itat_keys_cover_every_column():
    from ui.litigation.itat_view import _COLS, _SORT_KEYS
    assert set(_SORT_KEYS) == set(range(len(_COLS)))


def test_matter_fee_keys_cover_every_column_and_sort_amounts():
    from ui.litigation.matters import _FEE_COLS, _FEE_SORT_KEYS
    from core.litigation.model import FeeEntry
    from ui.table_sort import sort_rows
    assert set(_FEE_SORT_KEYS) == set(range(len(_FEE_COLS)))
    fees = [
        FeeEntry(id="a", matter_id="m", kind="billed", label="A", amount=500.0,
                 status="billed", date="05-Dec-2026"),
        FeeEntry(id="b", matter_id="m", kind="agreed", label="B", amount=1250.0,
                 status="unpaid", date="17-Nov-2025"),
        FeeEntry(id="c", matter_id="m", kind="received", label="C", amount=75.0,
                 status="received", date=""),
    ]
    assert [f.id for f in sort_rows(fees, _FEE_SORT_KEYS, 2, ASC)] == ["c", "a", "b"]
    assert [f.id for f in sort_rows(fees, _FEE_SORT_KEYS, 4, ASC)] == ["b", "a", "c"]
