"""Unit tests for the GST notices downloader pure functions + model + adapter."""
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.gst.notices import (
    normalise_rows,
    notice_key,
    merge_meta,
    merge_api_rows,
    load_meta,
    _field_for_header,
    _pick,
    distinct_id,
    _responded,
    _is_order,
    sanitize_name,
    dedupe_path,
)
from ui.gst_proceedings_model import (
    build_cases,
    filter_cases,
    kpis,
    _parse_date,
    _display_date,
)
from core.litigation.adapters.gst import GstAdapter
from core.litigation.model import EVENT_REPLY, MODULE_GST


def _row(**cells):
    headers = {
        "notice_type": "Notice/Order Type",
        "ref_id": "Reference No",
        "gstin": "GSTIN",
        "trade_name": "Trade Name",
        "section": "Section",
        "description": "Description",
        "issued_on": "Notice/Order Date",
        "due_date": "Due Date",
        "status": "Status",
    }
    mapped = {headers[key]: value for key, value in cells.items()}
    return {"cells": mapped, "actions": [], "table_index": 0, "row_index": 0}


def test_header_mapping_aliases():
    assert _field_for_header("Notice/Order Date") == "issued_on"
    assert _field_for_header("Ref. No.") == "ref_id"
    assert _field_for_header("GSTIN/UIN") == "gstin"
    assert _field_for_header("Unknown Column") == ""
    # Due-date headers used to land on issued_on because "date" matched first.
    for header in ("Due Date", "Reply Due Date", "Notice/Order Due Date",
                   "Notice/Order Reply Due Date", "Due Dt",
                   "Notice/Order Due Date (DD-MM-YYYY)"):
        assert _field_for_header(header) == "due_date", header
    assert _field_for_header("Case ID") == "case_id"
    assert _field_for_header("CaseID") == "case_id"
    assert _field_for_header("Application Def ID") == "app_def_id"
    assert _field_for_header("Demand Order ID") == "ref_id"
    assert _field_for_header("ARN") == "ref_id"
    assert _field_for_header("Date") == "issued_on"
    assert _field_for_header("Section/Act") == "section"


def test_header_aliases_are_unique_per_field():
    from automation.gst.notices import _HEADER_ALIASES
    seen = {}
    for field, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            assert alias not in seen, f"{alias!r} in {seen.get(alias)} and {field}"
            seen[alias] = field


def test_normalise_rows_basic():
    rows = normalise_rows([
        _row(notice_type="ASMT-10", ref_id="AA000000000000A", gstin="00AAAAA0000A0Z0",
             issued_on="01-Jan-2026", due_date="15-Jan-2026", status="Pending",
             description="Show cause notice"),
        {"cells": {"Column 1": "x"}, "actions": []},
    ])
    assert len(rows) == 1
    notice = rows[0]
    assert notice["notice_type"] == "ASMT-10"
    assert notice["ref_id"] == "AA000000000000A"
    assert notice["gstin"] == "00AAAAA0000A0Z0"
    assert notice["due_date"] == "15-Jan-2026"
    assert notice["is_order"] is False
    assert notice["index"] == 1


def test_is_order_and_responded():
    assert _is_order("DRC-07", "Demand order") is True
    assert _is_order("ASMT-10", "Scrutiny notice") is False
    assert _is_order("DRC-01", "Show cause") is False
    assert _responded("Replied", []) is True
    assert _responded("Pending", [{"text": "Reply"}]) is True
    assert _responded("Pending", []) is False


def test_notice_key_fallbacks():
    assert notice_key({"ref_id": "AA1", "issued_on": "01-Jan-2026"}) == "AA1|01-Jan-2026"
    assert notice_key({"gstin": "00X", "notice_type": "DRC-01",
                       "issued_on": "01-Jan-2026"}) == "00X|DRC-01|01-Jan-2026"
    assert notice_key({}) == ""


def test_sanitize_and_dedupe():
    assert sanitize_name("a/b:c") == "a_b_c"
    with tempfile.TemporaryDirectory() as tmp:
        first = dedupe_path(tmp, "x.pdf")
        open(first, "w").close()
        second = dedupe_path(tmp, "x.pdf")
        assert os.path.basename(second) == "x (1).pdf"


def test_merge_meta_preserves_and_numbers():
    old = {"notices": [
        {"ref_id": "OLD1", "issued_on": "01-Jan-2026", "files": ["notice-01/old1.pdf"],
         "notice_type": "DRC-01"},
    ]}
    rows = normalise_rows([_row(notice_type="DRC-01", ref_id="NEW1",
                                issued_on="02-Feb-2026")])
    key = notice_key(rows[0])
    meta = merge_meta(old, rows, {key: {"files": ["notice-01/new1.pdf"]}},
                      "2026-02-02 10:00:00")
    refs = [entry["ref_id"] for entry in meta["notices"]]
    assert refs == ["NEW1", "OLD1"]
    assert meta["notices"][0]["files"] == ["notice-01/new1.pdf"]
    assert meta["notices"][1]["files"] == ["notice-01/old1.pdf"]
    assert meta["module"] == "gst"
    assert meta["downloaded_at"] == "2026-02-02 10:00:00"


def _write_meta(root, client_folder, notices):
    import json
    base = os.path.join(root, client_folder, "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "module": "gst",
                   "downloaded_at": "2026-02-02 10:00:00",
                   "notices": notices}, handle)


def test_model_build_cases_statuses():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "DRC-01", "ref_id": "A", "section": "61",
             "issued_on": "01-Jan-2026", "due_date": "01-Feb-2026",
             "status": "Pending", "responded": False, "is_order": False,
             "files": ["notice-01/a.pdf"], "reply_files": [], "order_files": []},
            {"index": 2, "notice_type": "DRC-07", "ref_id": "B", "section": "",
             "issued_on": "01-Jan-2026", "due_date": "01-Feb-2026",
             "status": "Order passed", "responded": True, "is_order": True,
             "files": ["notice-02/b.pdf"],
             "order_files": ["notice-02/b.pdf"], "reply_files": []},
        ])
        cases = build_cases(tmp, [], today=date(2026, 3, 1))
        assert len(cases) == 2
        by_ref = {case.ref_id: case for case in cases}
        assert by_ref["A"].status == "Overdue"
        assert by_ref["B"].status == "Open"
        assert by_ref["B"].is_order is True
        counts = kpis(cases)
        assert counts["total"] == 2
        assert counts["orders"] == 1


def test_filter_cases_search_and_status():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "DRC-01", "ref_id": "A",
             "issued_on": "01-Jan-2026", "due_date": "01-Feb-2026",
             "status": "Pending", "responded": False, "is_order": False,
             "files": ["notice-01/a.pdf"]},
        ])
        cases = build_cases(tmp, [], today=date(2026, 1, 15))
        assert len(filter_cases(cases, "sample", "")) == 1
        assert len(filter_cases(cases, "", "Open")) == 1
        assert len(filter_cases(cases, "", "Replied")) == 0


def test_parse_date_formats():
    assert _parse_date("01-Jan-2026") == date(2026, 1, 1)
    assert _parse_date("2026-01-01") == date(2026, 1, 1)
    assert _parse_date("") is None
    assert _parse_date("17 Nov 2025") == date(2025, 11, 17)
    assert _parse_date("17-Nov-25") == date(2025, 11, 17)
    assert _parse_date("2025-11-17 10:00:00") == date(2025, 11, 17)
    assert _parse_date("As Applicable*") is None


def test_gst_adapter_builds_case_and_reply_event():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "DRC-01", "ref_id": "A", "section": "61",
             "issued_on": "01-Jan-2026", "due_date": "01-Mar-2026",
             "status": "Pending", "responded": False, "is_order": False,
             "files": ["notice-01/a.pdf"]},
        ])
        adapter = GstAdapter()
        cases = adapter.collect_cases(tmp, [], store=_FakeStore(), today=date(2026, 2, 1))
        assert len(cases) == 1
        assert cases[0].module == MODULE_GST
        events = adapter.collect_events(cases, _FakeStore(), today=date(2026, 2, 1))
        # B-40 WS-2 adds one limitation event per computed clock; the reply
        # event is still exactly one per case.
        replies = [e for e in events if e.kind == EVENT_REPLY]
        assert len(replies) == 1
        assert replies[0].date == date(2026, 3, 1)
        assert replies[0].visible is True
        assert all(e.module == MODULE_GST for e in events)


# ---------------------------------------------------------------------------
# B-40 / WS-1 regression tests — headers, ids, dates, legacy meta
# ---------------------------------------------------------------------------

def test_due_date_header_is_not_ingested_as_issued():
    rows = normalise_rows([{
        "cells": {"Notice/Order Type": "ASMT-10", "Reference No": "AA000000000001",
                  "Notice/Order Date": "17 Nov 2025",
                  "Notice/Order Due Date": "15 Dec 2025"},
        "actions": [],
    }])
    assert rows[0]["issued_on"] == "17 Nov 2025"
    assert rows[0]["due_date"] == "15 Dec 2025"


def test_reply_due_date_header_maps_to_due():
    rows = normalise_rows([{
        "cells": {"Notice/Order Type": "ASMT-10", "Reference No": "AA000000000002",
                  "Notice/Order Date": "01-Jan-2026",
                  "Notice/Order Reply Due Date": "20-Jan-2026"},
        "actions": [],
    }])
    assert rows[0]["due_date"] == "20-Jan-2026"
    assert rows[0]["issued_on"] == "01-Jan-2026"


def test_notice_and_order_date_collide_on_issued():
    # Notice row without a document kind: the more specific "Notice Date"
    # beats the generic "Order Date" alias (both map to issued_on), so the
    # column order in the DOM cannot change the answer.
    notice = normalise_rows([{
        "cells": {"Notice/Order Type": "DRC-01", "Reference No": "AA1",
                  "Notice Date": "05-Jan-2025", "Order Date": "06-Jan-2025"},
        "actions": [],
    }])[0]
    assert notice["issued_on"] == "05-Jan-2025"
    assert notice["due_date"] == ""
    assert normalise_rows([{
        "cells": {"Notice/Order Type": "DRC-01", "Reference No": "AA1",
                  "Order Date": "06-Jan-2025", "Notice Date": "05-Jan-2025"},
        "actions": [],
    }])[0]["issued_on"] == "05-Jan-2025"
    # Order row: its Order Date wins.
    order = normalise_rows([{
        "cells": {"Notice/Order Type": "Order", "Reference No": "AA2",
                  "Notice Date": "05-Jan-2025", "Order Date": "06-Jan-2025"},
        "actions": [],
    }])[0]
    assert order["is_order"] is True
    assert order["issued_on"] == "06-Jan-2025"
    # The combined header wins when the portal shows one.
    combined = _pick({"Notice Date": "05-Jan-2025", "Order Date": "06-Jan-2025",
                      "Notice/Order Date": "07-Jan-2025"}, "issued_on",
                     prefer=("order date",))
    assert combined == "07-Jan-2025"


def test_case_id_header_is_not_reference():
    rows = normalise_rows([{
        "cells": {"Notice/Order Type": "Appeal", "Reference No": "REF-1",
                  "Case ID": "9001234", "Notice/Order Date": "01-Jan-2026"},
        "actions": [],
    }])
    assert rows[0]["ref_id"] == "REF-1"
    assert rows[0]["case_id"] == "9001234"
    # A "Case ID" cell that only repeats the reference is not an id.
    same = normalise_rows([{
        "cells": {"Notice/Order Type": "Appeal", "Reference No": "REF-1",
                  "Case ID": "ref-1", "Notice/Order Date": "01-Jan-2026"},
        "actions": [],
    }])
    assert same[0]["case_id"] == ""
    assert same[0]["ref_id"] == "REF-1"


def test_application_def_id_header_maps():
    rows = normalise_rows([{
        "cells": {"Notice/Order Type": "DRC-01B", "Reference No": "REF-2",
                  "Application Def ID": "36856209",
                  "Notice/Order Date": "01-Jan-2026"},
        "actions": [],
    }])
    assert rows[0]["app_def_id"] == "36856209"
    assert rows[0]["case_id"] == ""


def test_merge_meta_keeps_real_case_id_and_app_def_id():
    rows = merge_api_rows(
        normalise_rows([_row(notice_type="Notice", ref_id="AA1",
                             issued_on="01-Jan-2026")]),
        [{"noticeOrderId": "AA1", "type": "Notice", "descr": "x",
          "appDefId": 36856209, "addtnlDocs": []}],
        [{"refId": "CASE1", "taskDesc": "Appeal filed", "caseTypeName": "First Appeal",
          "assignmentDt": "01-Jan-2026", "caseId": 123, "arn": "ARN1"}],
    )
    meta = merge_meta({}, rows, {}, "2026-01-02 00:00:00")
    by_ref = {entry["ref_id"]: entry for entry in meta["notices"]}
    assert by_ref["CASE1"]["case_id"] == "123"
    assert by_ref["CASE1"]["app_def_id"] == ""
    assert by_ref["AA1"]["app_def_id"] == "36856209"
    assert by_ref["AA1"]["case_id"] == ""


def test_merge_meta_never_copies_ref_into_case_id():
    rows = normalise_rows([_row(notice_type="DRC-01", ref_id="AA9",
                                issued_on="01-Jan-2026")])
    meta = merge_meta({}, rows, {}, "2026-01-02 00:00:00")
    entry = meta["notices"][0]
    assert entry["case_id"] == ""
    assert entry["ref_id"] == "AA9"


def test_merge_meta_schema_bumped():
    rows = normalise_rows([_row(notice_type="DRC-01", ref_id="AA1",
                                issued_on="01-Jan-2026")])
    meta = merge_meta({}, rows, {}, "2026-01-02 00:00:00")
    assert meta["schema"] == 2


def test_distinct_id_ignores_case_space_and_leading_zeros():
    assert distinct_id("AAA", "aaa") == ""
    assert distinct_id(" 007 ", "7") == ""
    assert distinct_id("123", "456") == "123"
    assert distinct_id("", "x") == ""


def test_parse_date_space_month_and_datetime():
    assert _parse_date("17 Nov 2025") == date(2025, 11, 17)
    assert _parse_date("17 November 2025") == date(2025, 11, 17)
    assert _parse_date("2025-11-17 10:00:00") == date(2025, 11, 17)
    assert _parse_date("17-Nov-2025 00:00:00") == date(2025, 11, 17)
    assert _parse_date("17-Nov-25") == date(2025, 11, 17)
    assert _parse_date("17-Nov-99") == date(1999, 11, 17)
    assert _parse_date("15/12/2025") == date(2025, 12, 15)
    for sentinel in ("As Applicable*", "NA", "n/a", "-", "", None):
        assert _parse_date(sentinel) is None, sentinel


def test_space_date_drives_overdue_status():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "DRC-01", "ref_id": "A",
             "issued_on": "17 Nov 2025", "due_date": "17 Nov 2025",
             "status": "Pending", "responded": False, "is_order": False,
             "files": []},
        ])
        cases = build_cases(tmp, [], today=date(2025, 12, 1))
        assert cases[0].status == "Overdue"


def test_display_dates_normalised():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "Appeal", "ref_id": "C1",
             "issued_on": "17 Nov 2025", "due_date": "As Applicable*",
             "status": "Pending", "responded": False, "is_order": False,
             "files": [], "source": "case", "case_id": "9001"},
        ])
        case = build_cases(tmp, [], today=date(2025, 12, 1))[0]
        assert case.display_issued == "17-Nov-2025"
        assert case.display_due == ""
        assert case.due == "As Applicable*"
        assert case.due_raw == "As Applicable*"
        assert case.issued_raw == "17 Nov 2025"
        assert case.display_case_id == "9001"
        assert case.reference == "C1"
        assert case.secondary_id_label == "Application Def ID"
        assert case.case_source == "case"


def test_filter_cases_searches_ids_and_display_dates():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            {"index": 1, "notice_type": "Appeal", "ref_id": "C1",
             "issued_on": "17 Nov 2025", "due_date": "As Applicable*",
             "status": "Pending", "responded": False, "is_order": False,
             "files": [], "source": "case", "case_id": "9001",
             "app_def_id": "36856209"},
        ])
        cases = build_cases(tmp, [], today=date(2025, 12, 1))
        assert len(filter_cases(cases, "36856209", "")) == 1
        assert len(filter_cases(cases, "9001", "")) == 1
        assert len(filter_cases(cases, "17-Nov-2025", "")) == 1


def _legacy_entry(**overrides):
    entry = {"index": 1, "notice_type": "DRC-01", "ref_id": "REF1",
             "issued_on": "01-Jan-2026", "due_date": "01-Feb-2026",
             "status": "Pending", "responded": False, "is_order": False,
             "files": []}
    entry.update(overrides)
    return entry


def test_legacy_meta_case_id_equals_ref_is_hidden():
    with tempfile.TemporaryDirectory() as tmp:
        # Schema-1 writer stored case_id = ref_id for a plain notice.
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            _legacy_entry(case_id="REF1", app_def_id="")])
        case = build_cases(tmp, [], today=date(2026, 1, 15))[0]
        assert case.case_id == ""
        assert case.display_case_id == ""
        assert case.legacy_ref_id is True
        assert case.ref_id == "REF1"


def test_legacy_meta_case_id_equals_app_def_is_moved():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            _legacy_entry(case_id="36856209", app_def_id="36856209")])
        case = build_cases(tmp, [], today=date(2026, 1, 15))[0]
        assert case.case_id == ""
        assert case.app_def_id == "36856209"
        assert case.legacy_ref_id is True


def test_legacy_meta_case_row_keeps_real_case_id():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            _legacy_entry(case_id="123", source="case", ref_id="CASE1")])
        case = build_cases(tmp, [], today=date(2026, 1, 15))[0]
        assert case.case_id == "123"
        assert case.legacy_ref_id is False


def test_schema2_case_id_equal_to_arn_is_preserved():
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, "GSTLOGIN01-Sample Client", "GST-Proceedings")
        os.makedirs(base, exist_ok=True)
        import json
        with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 2, "module": "gst",
                       "downloaded_at": "2026-02-02 10:00:00",
                       "notices": [_legacy_entry(case_id="REF1")]}, handle)
        case = build_cases(tmp, [], today=date(2026, 1, 15))[0]
        # The schema-2 writer already rejected copies of the reference, so a
        # stored schema-2 value is kept even when it repeats the ARN.
        assert case.legacy_ref_id is False
        assert case.case_source == ""
    # And app_def_id never doubles as the case id on any schema.
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, "GSTLOGIN01-Sample Client", "GST-Proceedings")
        os.makedirs(base, exist_ok=True)
        import json
        with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 2, "module": "gst",
                       "downloaded_at": "2026-02-02 10:00:00",
                       "notices": [_legacy_entry(case_id="36856209",
                                                 app_def_id="36856209")]},
                      handle)
        case = build_cases(tmp, [], today=date(2026, 1, 15))[0]
        assert case.case_id == ""
        assert case.app_def_id == "36856209"


def test_reference_and_case_id_never_identical():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, "GSTLOGIN01-Sample Client", [
            _legacy_entry(index=1, ref_id="REF1", case_id="REF1"),
            _legacy_entry(index=2, ref_id="REF2", case_id="REF2", app_def_id="REF2"),
            _legacy_entry(index=3, ref_id="REF3", case_id="777", source="case"),
            _legacy_entry(index=4, ref_id="REF4", case_id="",
                          app_def_id="36856209"),
        ])
        cases = build_cases(tmp, [], today=date(2026, 1, 15))
        assert len(cases) == 4
        for case in cases:
            assert not (case.case_id and case.case_id == case.ref_id), case.case_id


class _FakeStore:
    _vault = None

    def case_matter_map(self):
        return {}

    def case_ignored(self, uid):
        return False

    def case_close_overrides(self):
        return {}

    def doc_overrides(self):
        return {}


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:
            failed += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


def test_classify_error_lockout():
    from automation.gst.login import classify_error
    assert classify_error("Your account has been locked. Kindly access Forgot Password") == "locked"
    assert classify_error("Enter valid Letters shown") == "wrong"
    assert classify_error("Invalid Username or Password") == "credentials"


def test_merge_api_rows_dedupes_dom_rows():
    from automation.gst.notices import merge_api_rows
    rows = normalise_rows([
        _row(notice_type="Notice", ref_id="AA1", issued_on="01-Jan-2026"),
        _row(notice_type="Notice", ref_id="STALE", issued_on="01-Jan-2026"),
        _row(notice_type="Notice", ref_id="STALE", issued_on="01-Jan-2026"),
    ])
    api_rows = [{"noticeOrderId": "AA1", "type": "Notice", "descr": "",
                 "dtOfIssue": "01/01/2026", "dueDate": "10/01/2026",
                 "amount": "NA", "addtnlDocs": None}]
    merged = merge_api_rows(rows, api_rows)
    # Duplicate DOM rows collapse to one; a unique DOM-only row is preserved.
    refs = [r["ref_id"] for r in merged]
    assert refs.count("STALE") == 1
    assert refs[0] == "AA1"


def test_merge_api_rows_includes_case_tasks():
    from automation.gst.notices import merge_api_rows
    rows = normalise_rows([_row(notice_type="Notice", ref_id="AA1",
                                issued_on="01-Jan-2026")])
    notices = [{"noticeOrderId": "AA1", "type": "Notice", "descr": "x",
                "dtOfIssue": "01/01/2026", "dueDate": "10/01/2026",
                "amount": "NA", "addtnlDocs": None}]
    cases = [{"refId": "CASE1", "taskDesc": "Appeal order uploaded",
              "caseTypeName": "First Appeal", "assignmentDt": "2026-02-01",
              "caseId": 123, "caseFolderItemId": 456, "caseTpeCd": "APLAC"}]
    merged = merge_api_rows(rows, notices, cases)
    by_ref = {r["ref_id"]: r for r in merged}
    assert "CASE1" in by_ref
    assert by_ref["CASE1"]["source"] == "case"
    assert by_ref["CASE1"]["case_id"] == "123"
    assert by_ref["CASE1"]["is_order"] is True


def test_case_folder_bucket_mapping():
    from automation.gst.notices import case_folder_bucket
    assert case_folder_bucket("NOTICES") == "notice"
    assert case_folder_bucket("NOTCE") == "notice"
    assert case_folder_bucket("INTIMATIONS") == "notice"
    assert case_folder_bucket("REPLIES") == "reply"
    assert case_folder_bucket("REPLY") == "reply"
    assert case_folder_bucket("ORDERS") == "order"
    assert case_folder_bucket("ORDRS") == "order"
    assert case_folder_bucket("CLOSURE") == "order"
    assert case_folder_bucket("unknown-tab") == "notice"


def test_split_case_buckets_groups_and_falls_back():
    from automation.gst.notices import split_case_buckets
    buckets = split_case_buckets([
        {"path": "/tmp/a/notice.pdf", "bucket": "notice"},
        {"path": "/tmp/a/reply.pdf", "bucket": "reply"},
        {"path": "/tmp/a/order.pdf", "bucket": "order"},
        {"path": "/tmp/a/other.pdf", "bucket": "weird"},
        {"bucket": "notice"},
    ])
    assert buckets["notice"] == ["/tmp/a/notice.pdf", "/tmp/a/other.pdf"]
    assert buckets["reply"] == ["/tmp/a/reply.pdf"]
    assert buckets["order"] == ["/tmp/a/order.pdf"]


def test_case_docs_for_row_splits_notice_and_order():
    from automation.gst.notices import split_case_buckets, case_docs_for_row
    buckets = split_case_buckets([
        {"path": "/tmp/a/notice.pdf", "bucket": "notice"},
        {"path": "/tmp/a/reply.pdf", "bucket": "reply"},
        {"path": "/tmp/a/order.pdf", "bucket": "order"},
    ])
    notice_row = case_docs_for_row(buckets, is_order=False)
    order_row = case_docs_for_row(buckets, is_order=True)
    assert [d["bucket"] for d in notice_row] == ["notice", "reply"]
    assert [d["bucket"] for d in order_row] == ["order"]
    assert notice_row[0]["label"] == "notice.pdf"


def test_case_folder_bucket_covers_all_types():
    from automation.gst.notices import case_folder_bucket
    assert case_folder_bucket("APPLICATIONS") == "application"
    assert case_folder_bucket("RECTIFICATION") == "rectification"
    assert case_folder_bucket("PROCEEDINGS") == "proceedings"
    assert case_folder_bucket("ADDITIONAL DOCUMENT") == "additional"
    assert case_folder_bucket("WITHDRAWAL APPLICATION") == "withdrawal"
    assert case_folder_bucket("REMAND DETAILS") == "remand"
    assert case_folder_bucket("UPLOAD OFFLINE APL-04 ORDERS") == "order"


def test_split_keeps_new_buckets_and_splits_sides():
    from automation.gst.notices import split_case_buckets, case_docs_for_row
    buckets = split_case_buckets([
        {"path": "/tmp/a/order.pdf", "bucket": "order"},
        {"path": "/tmp/a/rect.pdf", "bucket": "rectification"},
        {"path": "/tmp/a/proc.pdf", "bucket": "proceedings"},
        {"path": "/tmp/a/appl.pdf", "bucket": "application"},
    ])
    notice_row = case_docs_for_row(buckets, is_order=False)
    order_row = case_docs_for_row(buckets, is_order=True)
    assert sorted(d["bucket"] for d in notice_row) == ["application", "proceedings"]
    assert sorted(d["bucket"] for d in order_row) == ["order", "rectification"]


def test_iter_item_docs_all_doc_lists():
    from automation.gst.notices import iter_item_docs
    item = {
        "sdtls": {"dtscn": {
            "maindocs": [{"dcupdtls": {"id": "1", "docName": "notice.pdf"}}],
            "suppdocs": [{"dcupdtls": {"id": "2", "docName": "annex.pdf"}}],
        }},
        "reply": {"maindocs": [{"dcupdtls": {"id": "3", "docName": "reply.pdf"}}]},
        "annxdocs": [{"dcupdtls": {"id": "4", "docName": "extra.pdf"}}],
        "vp": {"pysum": {"dcupdtls": {"id": "5", "docName": "challan.pdf"}}},
    }
    docs = {d["id"]: d["name"] for d in iter_item_docs(item)}
    assert docs == {"1": "notice.pdf", "2": "annex.pdf", "3": "reply.pdf",
                    "4": "extra.pdf", "5": "challan.pdf"}


def test_parse_item_meta_notice_order_amounts():
    from automation.gst.notices import parse_item_meta
    notice = parse_item_meta({
        "sdtls": {"dtscn": {
            "type": "SCN u/s 73/74 and GST DRC-01", "sec": "73",
            "duedt": "31/08/2023", "phdt": "01/09/2023", "pht": "11:00",
            "venu": "Room 1", "replyDuedt": "20/08/2023",
            "pymtDuedt": "21/08/2023",
            "dmddtls": [{"dact": "CGST", "dtot": "1000"},
                        {"dact": "SGST", "dtot": "2000"}],
        }},
    }, "NOTICES")
    assert notice["bucket"] == "notice"
    assert notice["section"] == ["73"]
    assert notice["due_date"] == "31/08/2023"
    assert notice["hearing_date"] == "01/09/2023"
    assert notice["hearing_time"] == "11:00"
    assert notice["venue"] == "Room 1"
    assert notice["reply_due_date"] == "20/08/2023"
    assert notice["payment_due_date"] == "21/08/2023"
    assert notice["demand_total"] == 3000.0

    order = parse_item_meta({
        "refdt": "18/12/2023",
        "todtls": {"dt": "18/12/2023"},
        "sdtls": {"dtorder": {
            "type": "Assessment order and GST DRC-07", "sec": ["74"],
            "ntcdt": "27/09/2023", "duedt": "18/01/2024",
            "othrsn": "reason text",
            "dmddtls": [{"dact": "CGST", "dtot": "500"}],
        }},
    }, "ORDERS")
    assert order["bucket"] == "order"
    assert order["order_date"] == "18/12/2023"
    assert order["notice_date"] == "27/09/2023"
    assert order["order_reason"] == "reason text"
    assert order["demand_total"] == 500.0
    assert order["demand_breakdown"] == [{"act": "CGST", "total": 500.0}]


def test_parse_item_meta_appeal_order_decision_and_amounts():
    from automation.gst.notices import parse_item_meta
    meta = parse_item_meta({
        "sdtls": {
            "orddt": "18/12/2023", "apeldt": "24/01/2024",
            "ordnum": "ZZZ", "ordtyp": "DEMOR", "ordsts": "Rejected",
            "dispamt": {"total": {"tot": 564936}},
            "dtramt": {"total": {"tot": 123456}},
        },
        "orddtl": {
            "orddt": "18/12/2023",
            "prdofdisp": {"fromdate": "01/07/2017", "todate": "31/03/2018"},
            "predepotax": 10,
            "initamt": {"total": {"tot": 900}},
            "paidamt": {"total": {"tot": 100}},
            "payableamt": {"total": {"tot": 800}},
        },
    }, "ORDERS")
    assert meta["order_status"] == "Rejected"
    assert meta["order_number"] == "ZZZ"
    assert meta["disposed_amount"] == 564936.0
    assert meta["differential_amount"] == 123456.0
    assert meta["period_from"] == "01/07/2017"
    assert meta["period_to"] == "31/03/2018"
    assert meta["predeposit_tax"] == 10
    assert meta["initial_amount"] == 900.0
    assert meta["paid_amount"] == 100.0
    assert meta["payable_amount"] == 800.0


def test_parse_item_meta_hearing_notice():
    from automation.gst.notices import parse_item_meta
    meta = parse_item_meta({
        "sdtls": {"phdt": "05/08/2024", "pht": "11:49 AM", "venu": "DC APPEALS",
                  "ntcsubj": "PERSONAL HEARING"},
    }, "NOTICES")
    assert meta["hearing_date"] == "05/08/2024"
    assert meta["hearing_time"] == "11:49 AM"
    assert meta["venue"] == "DC APPEALS"


def test_merge_api_rows_attaches_ids_and_amounts():
    from automation.gst.notices import merge_api_rows
    rows = normalise_rows([
        _row(notice_type="Order", ref_id="AA000000000001",
             issued_on="17-Nov-2025", due_date="NA"),
        _row(notice_type="Notice", ref_id="AA000000000002",
             issued_on="15-Nov-2025", due_date="15-Dec-2025"),
    ])
    api_rows = [
        {"noticeOrderId": "AA000000000001", "type": "Order", "amount": "NA",
         "docId": 11111111, "appDefId": None, "pdfDownloadURL": None,
         "applnCd": "CNREG", "issuedBy": "System Generated", "isRead": "N",
         "status": None, "action": None, "insertTmstmp": "17/11/2025 10:00:00",
         "suppDocId": None, "addtnlDocs": None},
        {"noticeOrderId": "AA000000000002", "type": "Notice", "amount": "1,234.00",
         "docId": None, "appDefId": "36856209",
         "pdfDownloadURL": "/returns/auth/gstr3a", "applnCd": "APL3A",
         "issuedBy": "System Generated", "isRead": "Y", "status": "Replied",
         "action": None, "insertTmstmp": "15/11/2025 10:00:00",
         "suppDocId": None, "addtnlDocs": []},
    ]
    merged = merge_api_rows(rows, api_rows)
    assert merged[0]["doc_id"] == "11111111"
    assert merged[0]["is_order"] is True
    assert merged[1]["app_def_id"] == "36856209"
    assert merged[1]["amount"] == "1,234.00"
    assert merged[1]["pdf_download_url"] == "/returns/auth/gstr3a"
    assert merged[1]["responded"] is True


def test_merge_meta_carries_api_fields():
    rows = normalise_rows([_row(notice_type="Order", ref_id="AA1",
                                issued_on="17-Nov-2025")])
    rows = __import__("automation.gst.notices", fromlist=["merge_api_rows"]).merge_api_rows(
        rows, [{"noticeOrderId": "AA1", "type": "Order", "amount": "500",
                "docId": 222, "addtnlDocs": []}])
    meta = merge_meta({}, rows, {notice_key(rows[0]): {"files": ["notice-01/x.pdf"]}},
                      "2026-01-01 00:00:00")
    entry = meta["notices"][0]
    assert entry["amount"] == "500"
    assert entry["doc_id"] == "222"
    assert entry["is_order"] is True
    # A plain order row must not fake a case id from its reference.
    assert entry["case_id"] == ""


def test_amount_value_parsing():
    from ui.gst_proceedings_model import GstCase, amount_value
    def case(amount):
        return GstCase(id="x", client_key="GSTLOGIN01", client_name="S",
                       gstin="", trade_name="", notice_type="Order", ref_id="A",
                       description="", section="", issued="", due="", raw_status="",
                       status="Open", responded=False, is_order=True, amount=amount)
    assert amount_value(case("1,234.50")) == 1234.5
    assert amount_value(case("₹ 2,000")) == 2000.0
    assert amount_value(case("NA")) == 0.0
    assert amount_value(case("")) == 0.0
    # Java scientific notation: a 4.26 crore demand must not read as 4.26.
    assert amount_value(case("4.2575676E7")) == 42_575_676.0
    assert amount_value(case("1.5e6")) == 1_500_000.0


def test_demand_total_no_double_count_with_summary():
    from automation.gst.notices import _demand_total
    assert _demand_total({"dmddtls": [{"dtot": "1000"}], "ttl": "1000"}) == 1000.0
    assert _demand_total({"dmddtls": [{"dtot": "500"}, {"dtot": "500"}]}) == 1000.0
    assert _demand_total({"noticetot": "1351882"}) == 1351882.0


def test_parse_item_meta_empty_returns_empty():
    from automation.gst.notices import parse_item_meta
    assert parse_item_meta({}) == {}
    assert parse_item_meta({}, "NOTICES") == {}
    assert parse_item_meta({"unknown": 1}, "ORDERS") == {}


def test_notice_date_not_taken_from_hearing_date():
    from automation.gst.notices import parse_item_meta
    meta = parse_item_meta({
        "refdt": "25/05/2024", "arndt": "25/05/2024",
        "sdtls": {"dtscn": {"phdt": "13/06/2024"}},
    }, "NOTICES")
    assert meta["notice_date"] == "25/05/2024"
    assert meta["hearing_date"] == "13/06/2024"


def test_demand_total_ignores_total_rows():
    from automation.gst.notices import _demand_total, parse_item_meta
    item = {"sdtls": {"dtscn": {"dmddtls": [
        {"dact": "CGST", "dtot": "100"},
        {"dact": "SGST", "dtot": "100"},
        {"dact": "TOTAL", "dtot": "200"},
    ]}}}
    assert _demand_total(item) == 200.0
    meta = parse_item_meta(item, "NOTICES")
    assert meta["demand_total"] == 200.0
    acts = [row.get("act") for row in meta["demand_breakdown"]]
    assert "TOTAL" not in acts
    assert sorted(acts) == ["CGST", "SGST"]


def test_reminder_notice_date_prefers_refdt():
    from automation.gst.notices import parse_item_meta
    meta = parse_item_meta({
        "arndt": "10/01/2023", "ntcdt": "10/01/2023", "refdt": "18/10/2023",
        "sdtls": {"remnd": {"remno": "1", "duedt": "18/10/2023"}},
    }, "NOTICES")
    assert meta["notice_date"] == "18/10/2023"
    assert meta["reminder_number"] == "1"


def test_details_for_row_filters_sides():
    from automation.gst.notices import details_for_row
    details = [
        {"bucket": "notice", "doc_type": "SCN"},
        {"bucket": "reply", "reply_reason": "x"},
        {"bucket": "order", "order_status": "Rejected"},
        {"bucket": "rectification", "doc_type": "DRC-08"},
    ]
    notice_row = details_for_row(details, is_order=False)
    order_row = details_for_row(details, is_order=True)
    assert {d["bucket"] for d in notice_row} == {"notice", "reply"}
    assert {d["bucket"] for d in order_row} == {"order", "rectification"}
