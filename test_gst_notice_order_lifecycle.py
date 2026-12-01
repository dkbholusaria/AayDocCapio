"""Synthetic tests for the GST notice -> order chain lifecycle (B-134).

No real client data is used anywhere in this file.
"""

import json
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.gst.notices import merge_api_rows, merge_meta, normalise_rows
from core.litigation.adapters.gst import GstAdapter
from ui.gst_proceedings_model import (
    _parse_date,
    build_cases,
    case_chain_key,
    proceedings_groups,
)


def _write_meta(root, notices, client_folder="GSTLOGIN01-Sample Client",
                schema=2):
    base = os.path.join(root, client_folder, "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": schema, "module": "gst",
                   "downloaded_at": "2026-04-01 10:00:00",
                   "notices": notices}, handle)


def _entry(index, notice_type, ref_id, issued, **extra):
    entry = {
        "index": index,
        "notice_type": notice_type,
        "ref_id": ref_id,
        "issued_on": issued,
        "due_date": extra.pop("due_date", "01-Feb-2026"),
        "status": extra.pop("status", "Pending"),
        "responded": extra.pop("responded", False),
        "is_order": extra.pop("is_order", False),
        "files": extra.pop("files", []),
        "reply_files": extra.pop("reply_files", []),
        "order_files": extra.pop("order_files", []),
    }
    entry.update(extra)
    return entry


class _FakeVault:
    def get_setting(self, key, default=None):
        return default


class _FakeStore:
    def __init__(self, overrides=None):
        self._overrides = overrides or {}
        self._vault = _FakeVault()

    def case_matter_map(self):
        return {}

    def case_ignored(self, uid):
        return False

    def case_close_overrides(self):
        return dict(self._overrides)


def test_notice_and_later_order_share_case_id():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-01", "N1", "01-Jan-2026", case_id="1652700",
                   files=["notice-01/notice.pdf"]),
            _entry(2, "DRC-07", "O1", "01-Mar-2026", case_id="1652700",
                   is_order=True, status="Order passed",
                   files=["notice-02/order.pdf"],
                   order_files=["notice-02/order.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        by_ref = {case.ref_id: case for case in cases}
        assert by_ref["N1"].status == "Closed"
        assert by_ref["O1"].status == "Open"
        assert by_ref["O1"].case_open is True
        assert case_chain_key(by_ref["N1"]) == case_chain_key(by_ref["O1"]) == "1652700"
        groups = proceedings_groups(cases)
        assert len(groups) == 1
        assert groups[0]["count"] == 2


def test_cnreg_notice_and_order_link_by_filename_arn():
    arn = "AA000000000001N"
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "Registration Cancellation", "N2", "01-Jan-2026",
                   appln_cd="CNREG", case_id="",
                   files=[f"notice-01/{arn}_notice.pdf"]),
            _entry(2, "Order", "O2", "01-Mar-2026", appln_cd="CNREG",
                   case_id="", is_order=True, status="Order passed",
                   files=[f"notice-02/{arn}_order.pdf"],
                   order_files=[f"notice-02/{arn}_order.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        by_ref = {case.ref_id: case for case in cases}
        assert by_ref["N2"].appln_cd == "CNREG"
        assert case_chain_key(by_ref["N2"]) == f"cnreg|{arn}"
        assert case_chain_key(by_ref["O2"]) == f"cnreg|{arn}"
        assert by_ref["N2"].status == "Closed"
        assert by_ref["O2"].status == "Open"
        assert len(proceedings_groups(cases)) == 1


def test_cnreg_legacy_ref_as_case_id_still_links_by_arn():
    arn = "ZD000000000002P"
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "Registration Cancellation", "LEGACYREF", "01-Jan-2026",
                   appln_cd="CNREG", case_id="LEGACYREF",
                   files=[f"notice-01/{arn}.pdf"]),
            _entry(2, "Order", "O2B", "01-Mar-2026", appln_cd="CNREG",
                   case_id="", is_order=True, status="Order passed",
                   files=[f"notice-02/{arn}.pdf"],
                   order_files=[f"notice-02/{arn}.pdf"]),
        ], schema=1)
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        by_ref = {case.ref_id: case for case in cases}
        assert case_chain_key(by_ref["LEGACYREF"]) == f"cnreg|{arn}"
        assert by_ref["LEGACYREF"].status == "Closed"
        assert by_ref["O2B"].status == "Open"


def test_apl3a_rows_do_not_collapse_into_one_chain():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "APL3A", "APL1", "01-Jan-2026", appln_cd="APL3A"),
            _entry(2, "APL3A", "APL2", "01-Feb-2026", appln_cd="APL3A"),
            _entry(3, "APL3A", "APL3", "01-Mar-2026", appln_cd="APL3A"),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        keys = {case_chain_key(case) for case in cases}
        assert len(keys) == 3
        assert len(proceedings_groups(cases)) == 3


def test_order_without_notice_stays_open():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-07", "O3", "01-Mar-2026", is_order=True,
                   status="Order passed", case_id="ONLYORDER",
                   files=["notice-01/order.pdf"],
                   order_files=["notice-01/order.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        assert len(cases) == 1
        assert cases[0].is_order is True
        assert cases[0].status == "Open"
        assert cases[0].case_open is True


def test_fresh_notice_after_order_stays_open():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-01", "OLD", "01-Jan-2026", case_id="CASE-NEW",
                   files=["notice-01/old.pdf"]),
            _entry(2, "DRC-07", "ORD", "01-Feb-2026", case_id="CASE-NEW",
                   is_order=True, status="Order passed",
                   files=["notice-02/order.pdf"],
                   order_files=["notice-02/order.pdf"]),
            _entry(3, "DRC-01", "NEW", "01-Mar-2026", case_id="CASE-NEW",
                   due_date="01-May-2026", files=["notice-03/new.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        by_ref = {case.ref_id: case for case in cases}
        assert by_ref["OLD"].status == "Closed"
        assert by_ref["NEW"].status == "Open"
        assert by_ref["ORD"].status == "Open"


def test_epoch_ms_and_iso_dates_parse_and_compare():
    assert _parse_date("1704067200000") == date(2024, 1, 1)
    assert _parse_date("1704067200") == date(2024, 1, 1)
    assert _parse_date("2026-01-01T10:30:00") == date(2026, 1, 1)
    assert _parse_date("2026-01-01T10:30:00Z") == date(2026, 1, 1)

    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-01", "N4", "1704067200000", case_id="CASE4",
                   files=["notice-01/notice.pdf"]),
            _entry(2, "DRC-07", "O4", "1735689600000", case_id="CASE4",
                   is_order=True, status="Order passed",
                   files=["notice-02/order.pdf"],
                   order_files=["notice-02/order.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        by_ref = {case.ref_id: case for case in cases}
        assert by_ref["N4"].status == "Closed"
        # The order is from 2025-01-01 and this run is 2026-04-01, so its
        # strict 3-month appeal window has closed with no appeal filed.
        assert by_ref["O4"].case_open is True
        assert by_ref["O4"].status == "Urgent overdue"


def test_order_stays_open_when_portal_says_closed():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-07", "O5", "01-Mar-2026", is_order=True,
                   status="Closed", case_id="CLOSED-ORDER",
                   files=["notice-01/order.pdf"],
                   order_files=["notice-01/order.pdf"]),
        ])
        cases = build_cases(tmp, [], today=date(2026, 4, 1))
        assert cases[0].status == "Open"
        assert cases[0].case_open is True


def test_manual_case_state_overrides_order_lifecycle():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-01", "N6", "01-Jan-2026", case_id="CASE6",
                   files=["notice-01/notice.pdf"]),
            _entry(2, "DRC-07", "O6", "01-Mar-2026", case_id="CASE6",
                   is_order=True, status="Order passed",
                   files=["notice-02/order.pdf"],
                   order_files=["notice-02/order.pdf"]),
        ])
        base = build_cases(tmp, [], today=date(2026, 4, 1))
        order = next(case for case in base if case.is_order)
        assert order.status == "Open"

        closed = build_cases(tmp, [], today=date(2026, 4, 1),
                             case_state={order.id: {"closed": True}})
        assert next(c for c in closed if c.is_order).status == "Closed"

        reopened = build_cases(tmp, [], today=date(2026, 4, 1),
                               case_state={order.id: {"closed": False}})
        assert next(c for c in reopened if c.is_order).status == "Open"


def test_gst_adapter_maps_order_to_open_case():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-07", "O7", "01-Mar-2026", is_order=True,
                   status="Order passed", case_id="CASE7",
                   files=["notice-01/order.pdf"],
                   order_files=["notice-01/order.pdf"]),
        ])
        adapter = GstAdapter()
        unified = adapter.collect_cases(
            tmp, [], store=_FakeStore(), today=date(2026, 4, 1))
        assert len(unified) == 1
        assert unified[0].status == "Open"
        assert unified[0].closed is False


def test_gst_adapter_respects_manual_close_override():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _entry(1, "DRC-07", "O8", "01-Mar-2026", is_order=True,
                   status="Order passed", case_id="CASE8",
                   files=["notice-01/order.pdf"],
                   order_files=["notice-01/order.pdf"]),
        ])
        adapter = GstAdapter()
        unified = adapter.collect_cases(
            tmp, [], store=_FakeStore({"gst:GSTLOGIN01:01": True}),
            today=date(2026, 4, 1))
        assert unified[0].status == "Closed"
        assert unified[0].closed is True


def test_merge_api_rows_copies_real_case_id_and_keeps_dom_value():
    rows = normalise_rows([
        {"cells": {"Reference No": "AA1"}, "actions": []},
    ])
    api_rows = [{"noticeOrderId": "AA1", "type": "Notice", "caseId": "CASE9",
                 "dtOfIssue": "01/01/2026", "dueDate": "10/01/2026",
                 "amount": "NA", "addtnlDocs": None}]
    merged = merge_api_rows(rows, api_rows)
    assert merged[0]["case_id"] == "CASE9"

    dom_only = [{"ref_id": "AA2", "case_id": "DOMCASE", "actions": []}]
    api_without_case = [{"noticeOrderId": "AA2", "type": "Notice",
                         "dtOfIssue": "01/01/2026", "dueDate": "10/01/2026",
                         "amount": "NA", "addtnlDocs": None}]
    merged = merge_api_rows(dom_only, api_without_case)
    assert merged[0]["case_id"] == "DOMCASE"


def test_merge_meta_does_not_fall_back_to_ref_id():
    rows = normalise_rows([
        {"cells": {"Reference No": "REFONLY", "Notice/Order Type": "DRC-01",
                   "Notice/Order Date": "01-Jan-2026"},
         "actions": []},
    ])
    meta = merge_meta({}, rows, {}, "2026-01-01 00:00:00")
    assert meta["notices"][0]["ref_id"] == "REFONLY"
    assert meta["notices"][0]["case_id"] == ""
