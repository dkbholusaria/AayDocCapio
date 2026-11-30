"""Tests for GST proceeding grouping (F-129)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ui.gst_proceedings_model import (
    GstCase,
    history_key,
    proceedings_groups,
    group_for_case,
)


def _case(cid, case_id, ref, issued, client="Sample Client",
          gstin="00AAAAA0000A0Z0", arn=""):
    return GstCase(
        id=cid, client_key="GSTLOGIN01", client_name=client, gstin=gstin,
        trade_name="", notice_type="DRC-01", ref_id=ref,
        description="Sample notice", section="", issued=issued, due="",
        raw_status="Open", status="Open", responded=False, is_order=False,
        case_id=case_id, arn=arn,
    )


def _write_meta(root, notices, schema=1):
    import json
    base = os.path.join(root, "GSTLOGIN01-Sample Client", "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": schema, "module": "gst",
                   "downloaded_at": "2026-02-02 10:00:00",
                   "notices": notices}, handle)


def test_missing_case_and_ref_falls_back_to_id():
    assert history_key(_case("1", "CASE1", "REF1", "01-Nov-2026")) == "CASE1"
    assert history_key(_case("2", "", "REF2", "01-Nov-2026")) == "REF2"
    assert history_key(_case("3", "", "", "01-Nov-2026")) == "3"
    # The ARN sits between the real case id and the reference.
    assert history_key(_case("4", "", "REF4", "01-Nov-2026", arn="ARN4")) == "ARN4"
    assert history_key(_case("5", "", "", "01-Nov-2026", arn="ARN5")) == "ARN5"
    assert history_key(_case("6", "CASE6", "REF6", "01-Nov-2026",
                             arn="ARN6")) == "CASE6"


def test_history_key_prefers_real_case_id_then_arn():
    cases = [
        _case("1", "", "REF1", "01-Nov-2026", arn="ARN1"),
        _case("2", "", "REF2", "20-Nov-2026", arn="ARN1"),
        _case("3", "", "REF3", "10-Nov-2026", arn="ARN3"),
    ]
    groups = proceedings_groups(cases)
    assert len(groups) == 2
    assert groups[0]["key"] == "ARN1"
    assert [c.id for c in groups[0]["cases"]] == ["2", "1"]
    assert groups[1]["key"] == "ARN3"


def test_grouping_is_case_insensitive_but_displays_original():
    a = _case("1", "CASE1", "REF1", "01-Nov-2026")
    b = _case("2", "case1", "REF2", "20-Nov-2026")
    groups = proceedings_groups([a, b])
    assert len(groups) == 1
    assert groups[0]["key"].lower() == "case1"
    assert [c.id for c in group_for_case([a, b], b)["cases"]] == ["2", "1"]


def test_legacy_rows_group_by_reference():
    from datetime import date
    import tempfile
    from ui.gst_proceedings_model import build_cases
    entry = {"notice_type": "DRC-01", "ref_id": "REF1", "case_id": "REF1",
             "issued_on": "01-Nov-2026", "due_date": "01-Dec-2026",
             "status": "Pending", "responded": False, "is_order": False,
             "files": []}
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [dict(entry, index=1),
                          dict(entry, index=2, issued_on="20-Nov-2026")],
                    schema=1)
        cases = build_cases(tmp, [], today=date(2026, 11, 25))
    # The old writer stored case_id == ref_id; the model hides the fake id and
    # the chain still groups by the very same reference string.
    assert [case.case_id for case in cases] == ["", ""]
    assert all(case.legacy_ref_id for case in cases)
    groups = proceedings_groups(cases)
    assert len(groups) == 1
    assert groups[0]["key"] == "REF1"
    assert groups[0]["count"] == 2
    assert [c.id for c in groups[0]["cases"]] == ["GSTLOGIN01:02", "GSTLOGIN01:01"]
    assert group_for_case(cases, cases[0])["key"] == "REF1"


def test_groups_by_case_id_newest_first():
    cases = [
        _case("1", "CASE1", "REF1", "01-Nov-2026"),
        _case("2", "CASE1", "REF2", "20-Nov-2026"),
        _case("3", "CASE2", "REF3", "10-Nov-2026"),
    ]
    groups = proceedings_groups(cases)
    assert len(groups) == 2
    assert groups[0]["key"] == "CASE1"
    assert [c.id for c in groups[0]["cases"]] == ["2", "1"]
    assert groups[0]["latest"].id == "2"
    assert groups[0]["count"] == 2
    assert groups[1]["key"] == "CASE2"


def test_separate_ids_stay_separate():
    cases = [
        _case("1", "", "", "01-Nov-2026"),
        _case("2", "CASE1", "REF2", "02-Nov-2026"),
    ]
    groups = proceedings_groups(cases)
    assert len(groups) == 2
    assert {g["key"] for g in groups} == {"1", "CASE1"}


def test_group_for_case_returns_matching_group():
    a = _case("1", "CASE1", "REF1", "01-Nov-2026")
    b = _case("2", "CASE1", "REF2", "20-Nov-2026")
    group = group_for_case([a, b], a)
    assert group is not None
    assert group["key"] == "CASE1"
    assert len(group["cases"]) == 2
