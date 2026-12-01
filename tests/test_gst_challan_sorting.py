"""F-47 SP-3 — GST proceedings and challan viewer sorting keys."""

import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402

from ui.table_sort import sort_rows  # noqa: E402

ASC = Qt.SortOrder.AscendingOrder


def _gst_case(case_id, **extra):
    from ui.gst_proceedings_model import GstCase
    values = dict(
        id=case_id, client_key="GSTLOGIN01", client_name="Sample Client",
        gstin="00AAAAA0000A0Z0", trade_name="", notice_type="DRC-01",
        ref_id=f"AA{case_id}", description="Sample notice", section="73",
        issued="", due="", raw_status="Pending", status="Open",
        responded=False, is_order=False,
    )
    values.update(extra)
    return GstCase(**values)


def test_gst_keys_cover_every_data_column():
    """The checkbox column (0) is not sortable; every data column is."""
    from ui.gst_proceedings import _CHECK_COLUMN, _COLUMNS, _GST_SORT_KEYS
    assert _CHECK_COLUMN == 0
    assert set(_GST_SORT_KEYS) == set(range(1, len(_COLUMNS) + 1))
    assert 0 not in _GST_SORT_KEYS


def test_gst_issued_and_due_sort_as_dates():
    from ui.gst_proceedings import _GST_SORT_KEYS
    cases = [
        _gst_case("a", issued="05-Dec-2026", due="05-Dec-2026"),
        _gst_case("b", issued="17-Nov-2025", due="17-Nov-2025"),
        _gst_case("c", issued="01-Oct-2026", due="As Applicable*"),
    ]
    assert [c.id for c in sort_rows(cases, _GST_SORT_KEYS, 1, ASC)] == ["b", "c", "a"]
    assert [c.id for c in sort_rows(cases, _GST_SORT_KEYS, 6, ASC)] == ["b", "a", "c"]


def test_gst_amount_sorts_numerically():
    from ui.gst_proceedings import _GST_SORT_KEYS
    cases = [
        _gst_case("a", amount="₹1,250"),
        _gst_case("b", amount="75"),
        _gst_case("c", amount="NA"),
    ]
    assert [c.id for c in sort_rows(cases, _GST_SORT_KEYS, 7, ASC)] == ["b", "a", "c"]


def test_gst_status_uses_lifecycle_order():
    from ui.gst_proceedings import _GST_SORT_KEYS
    cases = [
        _gst_case("closed", status="Closed"),
        _gst_case("open", status="Open"),
        _gst_case("replied", status="Replied"),
    ]
    assert [c.id for c in sort_rows(cases, _GST_SORT_KEYS, 8, ASC)] == [
        "open", "replied", "closed"]


def _record(**extra):
    values = dict(
        client_id="AABCP1234F", client_label="Sample Client",
        client_name="Sample Client", year="2025-26", status="Paid",
        doc_type="Challan", payment_type="", filename="challan.pdf",
        mtime=datetime(2025, 12, 5, 10, 30).timestamp(), size=1024,
        path="/tmp/challan.pdf",
    )
    values.update(extra)
    return values


def test_challan_keys_cover_every_column():
    from ui.challan_viewer import _CHALLAN_SORT_KEYS, ViewChallansDialog
    assert set(_CHALLAN_SORT_KEYS) == set(range(len(ViewChallansDialog.COLUMNS)))


def test_challan_date_and_size_sort_typed():
    from ui.challan_viewer import _CHALLAN_SORT_KEYS
    rows = [
        _record(path="/b", mtime=datetime(2026, 12, 5).timestamp(), size=2048),
        _record(path="/a", mtime=datetime(2025, 11, 17).timestamp(), size=100),
        _record(path="/c", mtime=datetime(2026, 10, 1).timestamp(), size=4096),
    ]
    assert [r["path"] for r in sort_rows(rows, _CHALLAN_SORT_KEYS, 5, ASC)] == [
        "/a", "/c", "/b"]
    assert [r["path"] for r in sort_rows(rows, _CHALLAN_SORT_KEYS, 6, ASC)] == [
        "/a", "/b", "/c"]
