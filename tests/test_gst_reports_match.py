"""Coverage, context and matching rules for GST reconciliation (F-137)."""

from __future__ import annotations

import os

from core.gst_reports import COVERAGE_MISSING, COVERAGE_NO_DATA, COVERAGE_OK
from core.gst_reports.common import (
    dec,
    documents,
    fold_amendments,
    gstr1_totals,
    gstr3b_totals,
    normalise_number,
    signed,
    within_tolerance,
)
from core.gst_reports.context import ReportContext
from core.gst_reports.model import worst_state
from tests.gst_report_fixtures import (
    FY,
    GSTIN,
    MONTHS,
    SUPPLIER_A,
    gstr1_payload,
    gstr3b_payload,
    write_record,
)


# --------------------------------------------------------------------------
# Matching primitives
# --------------------------------------------------------------------------

def test_normalise_number_ignores_noise_and_leading_zeros():
    assert normalise_number("inv-001/25") == "INV00125"
    assert normalise_number("INV 1 25") == "INV125"
    assert normalise_number("014") == "14"
    assert normalise_number("") == ""


def test_tolerance_absorbs_rounding():
    assert within_tolerance(dec("100.00"), dec("100.60"))
    assert not within_tolerance(dec("100.00"), dec("101.50"))


def test_signed_never_uses_a_bare_plus_zero():
    assert signed(dec("0")) == "0.00"
    assert signed(dec("1234.5")) == "+1,234.50"
    assert signed(dec("-20")) == "-20.00"


# --------------------------------------------------------------------------
# Documents and totals
# --------------------------------------------------------------------------

def test_documents_sum_items_and_keep_note_sign():
    payload = gstr1_payload()
    payload["cdnr"] = [{"ctin": SUPPLIER_A, "nt": [{
        "nt_num": "C-9", "nt_dt": "02-04-2025",
        "itms": [{"num": 1, "itm_det": {"txval": "500", "iamt": "90"}}]}]}]
    docs = documents(payload, source="GSTR1")
    note = next(doc for doc in docs if doc.number == "C-9")
    assert note.doc_type == "Credit Note"
    assert note.taxable == dec("-500")
    assert note.heads["igst"] == dec("-90")


def test_gstr1_totals_include_b2cs_and_exp():
    payload = gstr1_payload(taxable="1000", igst="180", b2cs="500")
    payload["exp"] = [{"txval": "200", "iamt": "0"}]
    totals = gstr1_totals(payload)
    assert totals["taxable"] == dec("1700")
    assert totals["heads"]["igst"] == dec("180")


def test_gstr3b_totals_use_every_itc_row():
    payload = gstr3b_payload(taxable="1000", igst="180")
    payload["data"]["itc_elg"]["itc_avl"].append(
        {"ty": "IMPG", "iamt": "10"})
    totals = gstr3b_totals(payload)
    assert totals["itc_heads"]["igst"] == dec("100")


def test_fold_amendments_updates_original():
    original = gstr1_payload()
    amended = {"b2ba": [{"ctin": SUPPLIER_A, "inv": [{
        "inum": "INV-1", "idt": "01-04-2025",
        "itms": [{"num": 1, "itm_det": {"txval": "1200", "iamt": "216"}}]}]}]}
    merged = fold_amendments(documents(original, source="GSTR1") +
                             documents(amended, source="GSTR1"))
    assert len(merged) == 1
    assert merged[0].taxable == dec("1200")


# --------------------------------------------------------------------------
# Context, coverage and periods
# --------------------------------------------------------------------------

def test_context_loads_records_and_coverage(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR1", "042025", gstr1_payload())
    write_record(client_dir, "GSTR3B", "042025", gstr3b_payload(),
                 status="not_filed")
    context = ReportContext(client_dir, GSTIN, FY)
    assert len(context.periods) == 12
    coverage = {cell.period_key: cell for cell in
                context.coverage(("GSTR1", "GSTR3B"))}
    assert coverage["042025"].per_report["GSTR1"] == COVERAGE_OK
    assert coverage["042025"].per_report["GSTR3B"] == COVERAGE_NO_DATA
    assert coverage["052025"].state == COVERAGE_MISSING


def test_missing_pairs_lists_only_gaps(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR1", "042025", gstr1_payload())
    context = ReportContext(client_dir, GSTIN, FY)
    pairs = context.missing_pairs(("GSTR1",))
    assert len(pairs) == len(MONTHS) - 1
    assert all(pair["period_key"] != "042025" for pair in pairs)


def test_quarterly_record_covers_its_months(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR1", "062025", gstr1_payload())
    context = ReportContext(client_dir, GSTIN, FY)
    state, _note = context.classify("GSTR1", "062025")
    assert state == COVERAGE_OK


def test_worst_state_prefers_missing_over_ok():
    assert worst_state([COVERAGE_OK, COVERAGE_MISSING]) == COVERAGE_MISSING
