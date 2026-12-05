"""B-40 / WS-2 — GST case lifecycle: derived close, manual override, remand.

Pure model tests (no Qt). All fixtures are synthetic: `Sample Client`,
`00AAAAA0000A0Z0`, `GSTLOGIN01`.
"""

import json
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ui.gst_proceedings_model import (
    LIMITATION_NOTE,
    GstCase,
    build_cases,
    case_chain_key,
    build_chains,
)

TODAY = date(2026, 11, 30)


def _write_meta(root, notices, schema=2):
    base = os.path.join(root, "GSTLOGIN01-Sample Client", "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema": schema, "module": "gst",
                   "downloaded_at": "2026-11-28 10:00:00",
                   "notices": notices}, handle)
    return base


def _notice(index, notice_type="DRC-01", **extra):
    row = {"index": index, "notice_type": notice_type,
           "ref_id": f"AA{index:010d}", "gstin": "00AAAAA0000A0Z0",
           "section": "73", "issued_on": "17 Nov 2025",
           "due_date": "15-Dec-2026", "status": "Pending",
           "responded": False, "is_order": False, "files": []}
    row.update(extra)
    return row


def _case(cid="GSTLOGIN01:01", **extra):
    values = dict(id=cid, client_key="GSTLOGIN01", client_name="Sample Client",
                  gstin="00AAAAA0000A0Z0", trade_name="", notice_type="DRC-01",
                  ref_id="AA1", description="Sample notice", section="73",
                  issued="17-Nov-2025", due="15-Dec-2026", raw_status="Pending",
                  status="Open", responded=False, is_order=False)
    values.update(extra)
    return GstCase(**values)


# -- T10 --------------------------------------------------------------------

def test_order_stays_open_even_when_portal_closed():
    with tempfile.TemporaryDirectory() as tmp:
        # A recent order: its s.107 appeal window is still running.
        _write_meta(tmp, [_notice(1, "DRC-07", is_order=True,
                                  status="Closed", issued_on="17 Nov 2026",
                                  order_files=["order.pdf"])])
        cases = build_cases(tmp, [], today=TODAY)
    assert len(cases) == 1
    case = cases[0]
    assert case.portal_closed is False     # an order is not a closed chain
    assert case.case_open is True
    assert case.status == "Open"


# -- T11 --------------------------------------------------------------------

def test_manual_close_wins_over_an_order():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1, "DRC-07", is_order=True,
                                  order_files=["order.pdf"])])
        cases = build_cases(
            tmp, [], today=TODAY,
            case_state={"GSTLOGIN01:01": {"closed": True}})
    case = cases[0]
    assert case.case_open is False
    assert case.status == "Closed"


# -- T12 --------------------------------------------------------------------

def test_manual_close_wins_over_an_open_notice():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1)])
        cases = build_cases(
            tmp, [], today=TODAY,
            case_state={"GSTLOGIN01:01": {"closed": True}})
    assert cases[0].case_open is False
    assert cases[0].status == "Closed"


def test_state_entry_without_closed_key_is_ignored():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1)])
        cases = build_cases(
            tmp, [], today=TODAY,
            case_state={"GSTLOGIN01:01": {"updated": "01-Jan-2026"}})
    assert cases[0].case_open is True


# -- T13 --------------------------------------------------------------------

def test_manual_state_survives_renumbering():
    """A close stored against ref_id re-binds after the index changes."""
    with tempfile.TemporaryDirectory() as tmp:
        base = _write_meta(tmp, [_notice(1)])
        state = {"GSTLOGIN01:01": {"closed": True, "ref_id": "AA0000000001"}}
        # The portal inserts a newer row first, so the old row becomes :02.
        _write_meta(tmp, [
            _notice(1, ref_id="AA0000000009", issued_on="20-Nov-2025"),
            {"index": 2, "notice_type": "DRC-01", "ref_id": "AA0000000001",
             "gstin": "00AAAAA0000A0Z0", "section": "73",
             "issued_on": "17 Nov 2025", "due_date": "15-Dec-2026",
             "status": "Pending", "files": []},
        ])
        cases = build_cases(tmp, [], today=TODAY, case_state=state)
    by_ref = {case.ref_id: case for case in cases}
    assert by_ref["AA0000000001"].id == "GSTLOGIN01:02"
    assert by_ref["AA0000000001"].case_open is False
    assert by_ref["AA0000000009"].case_open is True


# -- T14 --------------------------------------------------------------------

def test_remanded_chain():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, details=[{"bucket": "remand",
                                 "doc_type": "Remand order"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    case = cases[0]
    assert case.remanded is True
    assert case.case_open is True
    assert case.status == "Remanded"


def test_under_appeal_status():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DRC-07", is_order=True, order_files=["o.pdf"],
                    case_id="CASE-1"),
            _notice(2, "APL-04", is_order=True, order_files=["a.pdf"],
                    case_id="CASE-1", details=[{"bucket": "order",
                                                "doc_type": "Appeal order"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    by_type = {case.notice_type: case for case in cases}
    assert by_type["APL-04"].detail_kind == "appeal-order"
    assert by_type["DRC-07"].has_appeal_order is True
    assert by_type["DRC-07"].chain_key == "CASE-1"


# -- chains -----------------------------------------------------------------

def test_case_chain_key_priority():
    assert case_chain_key(_case(case_id="CASE1", app_def_id="APP1")) == "CASE1"
    assert case_chain_key(_case(case_id="", app_def_id="APP1")) == "APP1"
    assert case_chain_key(_case(case_id="", app_def_id="")) \
        == "GSTLOGIN01|AA1"
    plain = _case(case_id="", app_def_id="", ref_id="", id="GSTLOGIN01:07")
    assert case_chain_key(plain) == "GSTLOGIN01|DRC-01|2025-11-17"
    # With no ids, reference or date, the row's own id is last resort.
    bare = _case(case_id="", app_def_id="", ref_id="", id="", issued="")
    assert case_chain_key(bare) == "GSTLOGIN01|row"


def test_chains_keep_multi_row_groups_after_ws1():
    rows = [
        _case("GSTLOGIN01:01", case_id="", app_def_id="", ref_id="REF1",
              issued="01-Nov-2025"),
        _case("GSTLOGIN01:02", case_id="", app_def_id="", ref_id="REF1",
              issued="20-Nov-2025"),
        _case("GSTLOGIN02:01", case_id="", app_def_id="", ref_id="REF1",
              client_key="GSTLOGIN02", issued="10-Nov-2025"),
    ]
    chains = build_chains(rows)
    assert len(chains) == 2
    assert chains[0]["key"] == "GSTLOGIN01|REF1"
    assert [c.id for c in chains[0]["cases"]] == ["GSTLOGIN01:02",
                                                  "GSTLOGIN01:01"]
    assert chains[1]["key"] == "GSTLOGIN02|REF1"


def test_chains_expose_close_and_remand_flags():
    order = _case("GSTLOGIN01:02", is_order=True, ref_id="REF1",
                  case_id="CASE1", portal_closed=True)
    remanded = _case("GSTLOGIN01:01", ref_id="REF1", case_id="CASE1",
                     details=[{"bucket": "remand"}])
    chain = build_chains([order, remanded])[0]
    assert chain["portal_closed"] is True
    assert chain["remanded"] is True


def test_chain_siblings_are_attached_to_each_case():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1, ref_id="REF1"),
                          _notice(2, ref_id="REF1",
                                  issued_on="20-Nov-2025")])
        cases = build_cases(tmp, [], today=TODAY)
    assert {case.id for case in cases[0].chains} == {case.id for case in cases}
    assert cases[0].chain_key == cases[1].chain_key == "GSTLOGIN01|REF1"


# -- limits -----------------------------------------------------------------

def test_every_limitation_row_has_a_basis_and_the_note_exists():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1),
            _notice(2, "DRC-07", is_order=True, order_files=["o.pdf"],
                    issued_on="18-Dec-2025",
                    details=[{"bucket": "order",
                              "period_from": "01/07/2017",
                              "period_to": "31/03/2018", "section": ["73"]}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    for case in cases:
        for row in case.limitations:
            assert row.basis, (case.id, row.provision)
    assert "not legal advice" in LIMITATION_NOTE.lower()
    assert "Computed guidance" in LIMITATION_NOTE


def test_section_73_clocks():
    """s.73(1): period FY return due + 3 years; s.73(10): order FY + 3 years."""
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DRC-07", is_order=True, order_files=["o.pdf"],
                    section="73", issued_on="18-Dec-2023",
                    details=[{"bucket": "order", "period_from": "01/07/2017",
                              "period_to": "31/03/2018", "section": ["73"]}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    rows = {row.provision: row for row in cases[0].limitations}
    assert rows["s.73(1)"].due_date == "31-Dec-2021"     # FY 2017-18 return
    assert rows["s.73(10)"].due_date == "31-Dec-2027"    # FY 2023-24 return + 3y
    assert "gstr-9" in rows["s.73(1)"].basis.lower()
    assert "3 years" in rows["s.73(10)"].basis.lower()


def test_section_74_uses_its_own_provision_label():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DRC-07", is_order=True, order_files=["o.pdf"],
                    section="74", issued_on="18-Dec-2023",
                    details=[{"bucket": "order", "period_from": "01/04/2018",
                              "period_to": "31/03/2019", "section": ["74"]}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    provisions = {row.provision for row in cases[0].limitations}
    assert "s.74(1)" in provisions and "s.74(10)" in provisions


def test_unparsable_period_is_info_not_a_guess():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DRC-07", is_order=True, order_files=["o.pdf"],
                    issued_on="18-Dec-2023", details=[]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    row = next(r for r in cases[0].limitations if r.provision == "s.73(1)")
    assert row.status == "Info"
    assert row.due_date == ""


def test_first_appeal_is_strictly_three_months():
    """F-133: the 1-month condonation is not counted for the overdue flag."""
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DRC-07", is_order=True, order_files=["a.pdf"],
                    issued_on="01-Feb-2026", case_id="CASE-1"),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    row = next(r for r in cases[0].limitations if r.provision == "s.107(1)")
    assert row.due_date == "30-Apr-2026"          # 3 months, no condonation
    assert "condonation" not in row.basis.lower()
    assert cases[0].status == "Urgent overdue"    # window long gone, no appeal


def test_order_closes_when_an_appeal_is_filed_and_appeal_is_linked():
    """An appeal is its own portal case; orddtl.ordnum links it to its order."""
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "Order", is_order=True, order_files=["o.pdf"],
                    ref_id="ZD0112230106652", case_id="1652700",
                    arn="AD010923005170U", issued_on="18 Dec 2023"),
            _notice(2, "APPEAL", ref_id="ZD0103240075804", case_id="1967168",
                    arn="AD010124004095Z", issued_on="24 Jan 2024",
                    details=[{"bucket": "appeal", "doc_type": "Appeal admitted",
                              "order_number": "ZD0112230106652",
                              "appeal_date": "24/01/2024"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    order = next(c for c in cases if c.is_order)
    appeal = next(c for c in cases if c.notice_type == "APPEAL")
    assert len({c.chain_key for c in cases}) == 1      # one chain, not two
    assert order.has_appeal is True
    assert order.status == "Closed"                    # closed with its appeal
    assert appeal.linked_order is order
    row = next(r for r in order.limitations if r.provision == "s.107(1)")
    assert row.status == "Satisfied"


def test_appeal_order_opens_the_second_appeal_clock():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "Order", is_order=True, order_files=["o.pdf"],
                    ref_id="ZD0112230106652", case_id="1652700",
                    issued_on="18 Dec 2023"),
            _notice(2, "APPEAL", ref_id="ZD0103240075804", case_id="1967168",
                    issued_on="24 Jan 2024",
                    details=[{"bucket": "appeal",
                              "order_number": "ZD0112230106652"}]),
            _notice(3, "APPEAL ORDER", is_order=True, order_files=["ao.pdf"],
                    ref_id="ZP0101250000001", case_id="1967168",
                    issued_on="10 Jan 2025"),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    appeal_order = next(c for c in cases if c.ref_id == "ZP0101250000001")
    assert appeal_order.detail_kind == "appeal-order"
    row = next(r for r in appeal_order.limitations if r.provision == "s.112(1)")
    assert row.due_date == "09-Apr-2025"      # 3 months from the appeal order
    assert row.status == "Overdue"


def test_appeal_without_its_order_stays_its_own_chain():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "APPEAL", ref_id="ZD0103240075804", case_id="1967168",
                    issued_on="24 Jan 2024", due_date="",
                    details=[{"bucket": "appeal",
                              "order_number": "ZD0000000000000"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    assert cases[0].status == "Open"          # an open appeal is never overdue
    assert cases[0].limitations == []         # no order to clock against


def test_due_date_falls_back_to_the_case_folder():
    """The case-task feed says "As Applicable*"; the folder has the real date."""
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "DETERMINATION OF TAX", ref_id="ZD0106230047114",
                    case_id="", issued_on="1686853800000",
                    due_date="As Applicable*",
                    details=[{"bucket": "notice",
                              "doc_type": "Intimation DRC-01A",
                              "reply_due_date": "16/07/2023",
                              "due_date": "16/07/2023"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    case = cases[0]
    assert case.display_issued == "16-Jun-2023"     # epoch ms, shown as a date
    assert case.display_due == "16-Jul-2023"        # from the case folder
    assert case.status == "Overdue"


def test_second_appeal_three_months():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [
            _notice(1, "APL-04", is_order=True, order_files=["a.pdf"],
                    section="112", issued_on="01-Feb-2026", case_id="CASE-1",
                    details=[{"bucket": "order", "doc_type": "Appeal order"}]),
        ])
        cases = build_cases(tmp, [], today=TODAY)
    row = next(r for r in cases[0].limitations if r.provision == "s.112(1)")
    assert row.due_date == "30-Apr-2026"           # 3 months


def test_reply_due_clock_uses_the_display_due():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1, due_date="15 Dec 2026")])
        cases = build_cases(tmp, [], today=date(2026, 11, 30))
    row = next(r for r in cases[0].limitations if r.provision == "Notice")
    assert row.due_date == "15-Dec-2026"
    assert row.status == "Open"


def test_limitation_status_vocabulary():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1, due_date="15-Dec-2026")])
        soon = build_cases(tmp, [], today=date(2026, 12, 10))[0]
        later = build_cases(tmp, [], today=date(2026, 11, 1))[0]
        over = build_cases(tmp, [], today=date(2027, 1, 5))[0]
    assert next(r for r in soon.limitations if r.provision == "Notice") \
        .status == "Due soon"
    assert next(r for r in later.limitations if r.provision == "Notice") \
        .status == "Open"
    assert next(r for r in over.limitations if r.provision == "Notice") \
        .status == "Overdue"


def test_replied_notice_has_no_reply_clock():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1, responded=True,
                                  reply_files=["reply.pdf"])])
        cases = build_cases(tmp, [], today=TODAY)
    assert not [r for r in cases[0].limitations if r.provision == "Notice"]
    assert cases[0].status == "Replied"


# -- degradation ------------------------------------------------------------

def test_legacy_meta_without_dates_or_details_does_not_raise():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [{"index": 1, "notice_type": "DRC-01",
                           "ref_id": "OLD1"}], schema=1)
        cases = build_cases(tmp, [], today=TODAY)
    case = cases[0]
    assert case.display_issued == "" and case.display_due == ""
    assert case.details == [] and case.limitations == []
    assert case.case_open is True
    assert [row.kind for row in case.history] == ["notice"]


def test_garbage_case_state_is_tolerated():
    with tempfile.TemporaryDirectory() as tmp:
        _write_meta(tmp, [_notice(1)])
        cases = build_cases(tmp, [], today=TODAY, case_state="not-a-dict")
        cases2 = build_cases(tmp, [], today=TODAY,
                             case_state={"GSTLOGIN01:01": "nope"})
    assert cases[0].case_open is True
    assert cases2[0].case_open is True


def test_merge_meta_persists_case_folder_dates():
    """Dates from case-folder details survive into _meta.json (schema 2)."""
    from automation.gst.notices import merge_meta
    rows = [{"ref_id": "ZD0106230047114", "notice_type": "DETERMINATION OF TAX",
             "issued_on": "1686853800000", "due_date": "As Applicable*",
             "details": [{"bucket": "notice", "reply_due_date": "16/07/2023",
                          "payment_due_date": "16/07/2023",
                          "hearing_date": "01/09/2023"}]}]
    meta = merge_meta({}, rows, {}, "2026-11-30 10:00:00")
    entry = meta["notices"][0]
    assert meta["schema"] == 2
    assert entry["reply_due_date"] == "16/07/2023"
    assert entry["payment_due_date"] == "16/07/2023"
    assert entry["hearing_date"] == "01/09/2023"
