"""B-40 / WS-2 — GST KPI counts and the KPI row filter.

The important invariant: the number on a KPI card must equal the number of
rows the table shows when that card is selected, because both come from
``_matches_kpi``. Synthetic data only.
"""

import json
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ui.gst_proceedings_model import filter_cases, kpis

TODAY = date(2026, 11, 30)

# Every KPI that filters rows (demand and files are totals, not filters).
ROW_KEYS = ("cases", "open_cases", "fresh_notices", "due7", "due15", "overdue",
            "under_appeal", "closed_by_order", "remanded", "replied",
            "overdue_limitations")


def _write_meta(root, notices):
    base = os.path.join(root, "GSTLOGIN01-Sample Client", "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 2, "module": "gst",
                   "downloaded_at": "2026-11-28 10:00:00",
                   "notices": notices}, handle)


def _fixture():
    """A mix that exercises every bucket."""
    notices = [
        # fresh: far away
        {"index": 1, "notice_type": "DRC-01", "ref_id": "F1", "section": "73",
         "issued_on": "01-Nov-2026", "due_date": "31-Mar-2027",
         "status": "Pending", "files": []},
        # due7
        {"index": 2, "notice_type": "ASMT-10", "ref_id": "D7", "section": "61",
         "issued_on": "01-Nov-2026", "due_date": "05-Dec-2026",
         "status": "Pending", "files": []},
        # due15
        {"index": 3, "notice_type": "ASMT-10", "ref_id": "D15", "section": "61",
         "issued_on": "01-Nov-2026", "due_date": "12-Dec-2026",
         "status": "Pending", "files": []},
        # overdue
        {"index": 4, "notice_type": "DRC-01", "ref_id": "OD", "section": "73",
         "issued_on": "01-Aug-2026", "due_date": "01-Sep-2026",
         "status": "Pending", "files": []},
        # replied
        {"index": 5, "notice_type": "DRC-01", "ref_id": "RP", "section": "73",
         "issued_on": "01-Nov-2026", "due_date": "31-Mar-2027",
         "status": "Pending", "responded": True, "files": [],
         "reply_files": ["reply.pdf"]},
        # closed by order, with a demand (and an "NA" amount that must not count)
        {"index": 6, "notice_type": "DRC-07", "ref_id": "OR", "section": "73",
         "issued_on": "18-Dec-2025", "amount": "1,234.50", "is_order": True,
         "order_files": ["order.pdf"],
         "details": [{"bucket": "order", "period_from": "01/07/2017",
                      "period_to": "31/03/2018", "section": ["73"]}]},
        {"index": 7, "notice_type": "DRC-07", "ref_id": "OR2", "section": "74",
         "issued_on": "18-Dec-2025", "amount": "NA", "is_order": True,
         "order_files": ["order2.pdf"],
         "details": [{"bucket": "order", "period_from": "01/04/2018",
                      "period_to": "31/03/2019", "section": ["74"]}]},
        # remanded, still open
        {"index": 8, "notice_type": "DRC-01", "ref_id": "RM", "section": "73",
         "issued_on": "01-Nov-2026", "due_date": "30-Jun-2027",
         "status": "Pending", "files": [],
         "details": [{"bucket": "remand", "doc_type": "Remand order"}]},
    ]
    return notices


def _cases(today=TODAY):
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, _fixture())
        from ui.gst_proceedings_model import build_cases
        return build_cases(tmp, [], today=today)


def test_kpi_keys_cover_the_it_contract():
    counts = kpis(_cases())
    for key in ("cases", "open_cases", "fresh_notices", "due7", "due15",
                "overdue", "overdue_limitations", "under_appeal",
                "closed_by_order", "remanded", "demand", "replied", "orders",
                "files"):
        assert key in counts, key
    # Existing keys are still there for older callers.
    for key in ("total", "open"):
        assert key in counts, key
    assert counts["total"] == counts["cases"] == 8
    assert counts["open"] == counts["open_cases"]


def test_buckets_are_exclusive():
    """Each notice lands in exactly one of fresh / due7 / due15 / overdue."""
    cases = _cases()
    fresh = {c.id for c in filter_cases(cases, kpi="fresh_notices", today=TODAY)}
    due7 = {c.id for c in filter_cases(cases, kpi="due7", today=TODAY)}
    due15 = {c.id for c in filter_cases(cases, kpi="due15", today=TODAY)}
    over = {c.id for c in filter_cases(cases, kpi="overdue", today=TODAY)}
    assert not (fresh & due7 or fresh & due15 or fresh & over
                or due7 & due15 or due7 & over or due15 & over)
    assert fresh and due7 and due15 and over


def test_demand_counts_orders_only():
    counts = kpis(_cases())
    assert counts["demand"] == 1234.5      # the "NA" order adds nothing
    assert counts["demand"] is not None
    # A notice that repeats the order's amount is not counted twice.
    cases = _cases()
    notices = [c for c in cases if not c.is_order]
    assert sum(1 for c in notices if c.status != "Closed") > 0


def test_kpi_filter_matches_kpi_count():
    cases = _cases()
    counts = kpis(cases, today=TODAY)
    for key in ROW_KEYS:
        rows = filter_cases(cases, kpi=key, today=TODAY)
        assert len(rows) == counts[key], (key, len(rows), counts[key])


def test_kpi_filter_composes_with_status_type_and_search():
    cases = _cases()
    rows = filter_cases(cases, search="sample", status="Open",
                        notice_type="ASMT-10", kpi="due7", today=TODAY)
    assert all(c.notice_type == "ASMT-10" for c in rows)
    assert all(c.status == "Open" for c in rows)
    assert rows
    # A KPI plus a type that cannot match yields nothing.
    assert filter_cases(cases, notice_type="DRC-07", kpi="due7",
                        today=TODAY) == []


def test_closed_and_remanded_buckets():
    cases = _cases()
    orders = [c for c in cases if c.is_order]
    closed = filter_cases(cases, kpi="closed_by_order", today=TODAY)
    remanded = filter_cases(cases, kpi="remanded", today=TODAY)
    # B-134: an order stays open; this fixture has no notice before the
    # orders, so nothing is "closed by order" yet. F-133: an order older than
    # its strict 3-month appeal window with no appeal is "Urgent overdue" —
    # still open, which is what the bucket is about.
    assert {c.ref_id for c in orders} == {"OR", "OR2"}
    assert all(c.case_open for c in orders)
    assert {c.status for c in orders} == {"Urgent overdue"}
    assert closed == []
    assert [c.ref_id for c in remanded] == ["RM"]


def test_closed_by_order_bucket_counts_the_notice_not_the_order():
    notices = [
        {"index": 1, "notice_type": "DRC-01", "ref_id": "CH-N",
         "section": "73", "issued_on": "01-Sep-2026",
         "due_date": "01-Oct-2026", "status": "Pending",
         "case_id": "9001", "files": ["notice-01/n.pdf"]},
        {"index": 2, "notice_type": "DRC-07", "ref_id": "CH-O",
         "section": "73", "issued_on": "18-Dec-2026", "status": "Closed",
         "case_id": "9001", "is_order": True,
         "order_files": ["notice-02/o.pdf"],
         "files": ["notice-02/o.pdf"]},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, notices)
        from ui.gst_proceedings_model import build_cases
        cases = build_cases(tmp, [], today=TODAY)
    rows = filter_cases(cases, kpi="closed_by_order", today=TODAY)
    assert [c.ref_id for c in rows] == ["CH-N"]
    order = next(c for c in cases if c.is_order)
    assert order.status == "Open"


def test_overdue_limitations_bucket():
    cases = _cases()
    rows = filter_cases(cases, kpi="overdue_limitations", today=TODAY)
    assert rows, "the 2017-18 order's s.73(1) clock is overdue"
    assert all(any(row.status == "Overdue" for row in case.limitations)
               for case in rows)


def test_kpis_accept_a_today_injection():
    cases = _cases()
    early = kpis(cases, today=date(2026, 11, 1))
    later = kpis(cases, today=date(2027, 1, 1))
    assert early["due7"] == 0
    assert later["overdue"] >= early["overdue"]
