"""The three reconciliation builders on synthetic archives (F-137)."""

from __future__ import annotations

from core.gst_reports.context import ReportContext
from core.gst_reports.registry import get_report
from tests.gst_report_fixtures import (
    FY,
    GSTIN,
    MONTHS,
    SUPPLIER_A,
    SUPPLIER_B,
    gstr1_payload,
    gstr2a_payload,
    gstr2b_payload,
    gstr3b_payload,
    invoice,
    seed_complete_year,
    write_record,
)


def _build(tmp_path, code):
    context = ReportContext(str(tmp_path), GSTIN, FY)
    return get_report(code).build(context)


# --------------------------------------------------------------------------
# Report A — 3B vs 1 vs 2B
# --------------------------------------------------------------------------

def test_three_way_is_ok_for_a_clean_year(tmp_path):
    seed_complete_year(str(tmp_path))
    result = _build(tmp_path, "THREE_WAY")
    assert result.complete
    summary = result.sections[0]
    assert len(summary.rows) == 13          # 12 months + total
    assert all(row["State"] == "OK" for row in summary.rows[:12])
    assert summary.rows[-1]["Δ Tax"] == "0.00"
    assert any(f.tone == "success" for f in result.findings)


def test_three_way_reports_a_gap_and_missing_months(tmp_path):
    client_dir = str(tmp_path)
    seed_complete_year(client_dir, skip=("062025",))
    write_record(client_dir, "GSTR1", "052025", gstr1_payload(taxable="1000", igst="180"))
    write_record(client_dir, "GSTR3B", "052025",
                 gstr3b_payload(taxable="1000", igst="500"))
    write_record(client_dir, "GSTR2B", "052025", gstr2b_payload())

    result = _build(tmp_path, "THREE_WAY")
    assert not result.complete
    assert [cell.label for cell in result.gaps] == ["Jun-2025"]
    may = next(row for row in result.sections[0].rows if row["Month"] == "May-2025")
    assert may["State"] == "Check"
    assert may["Δ Tax"] == "+320.00"
    assert any("May-2025" in f.text and f.tone == "error" for f in result.findings)


def test_three_way_marks_not_filed_month_as_included_without_data(tmp_path):
    client_dir = str(tmp_path)
    seed_complete_year(client_dir, skip=("102025",))
    write_record(client_dir, "GSTR1", "102025", gstr1_payload(), status="not_filed")
    write_record(client_dir, "GSTR3B", "102025", gstr3b_payload(), status="not_filed")
    write_record(client_dir, "GSTR2B", "102025", gstr2b_payload(), status="not_applicable")

    result = _build(tmp_path, "THREE_WAY")
    assert result.complete               # not filed is not a gap
    october = next(row for row in result.sections[0].rows if row["Month"] == "Oct-2025")
    assert october["State"] == "Not included"


def test_three_way_has_tax_head_section_and_findings(tmp_path):
    seed_complete_year(str(tmp_path))
    result = _build(tmp_path, "THREE_WAY")
    names = [section.name for section in result.sections]
    assert names == ["Summary", "Tax heads"]
    assert any("IGST" in header for header in result.sections[1].headers)
    assert result.findings


# --------------------------------------------------------------------------
# Report B — 2A vs 2B
# --------------------------------------------------------------------------

def _inv(number, date="01-04-2025", taxable="1000", igst="180"):
    return invoice(number, date, taxable=taxable, igst=igst)


def test_same_document_in_both_is_matched(tmp_path):
    client_dir = str(tmp_path)
    invoices = [{"ctin": SUPPLIER_A, "inv": [_inv("INV-1")]}]
    write_record(client_dir, "GSTR2A", "042025", gstr2a_payload(invoices=invoices))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload(invoices=invoices))

    result = _build(tmp_path, "P2A_VS_P2B")
    buckets = {row["Bucket"] for row in result.sections[1].rows}
    assert buckets == {"Matched"}


def test_document_in_a_later_month_s_2b_is_moved_not_missing(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR2A", "042025",
                 gstr2a_payload(invoices=[{"ctin": SUPPLIER_A, "inv": [_inv("INV-7")]}]))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload())
    write_record(client_dir, "GSTR2B", "062025",
                 gstr2b_payload(invoices=[{"ctin": SUPPLIER_A,
                                           "inv": [_inv("INV-7")]}]))

    result = _build(tmp_path, "P2A_VS_P2B")
    rows = result.sections[1].rows
    moved = [row for row in rows if row["Bucket"] == "Moved month"]
    assert len(moved) == 1
    assert moved[0]["In 2B month"] == "Jun-2025"
    assert not any(row["Bucket"] == "Only in 2A" for row in rows)
    assert any("late filings" in f.text.lower() for f in result.findings)


def test_document_in_no_month_s_2b_is_only_in_2a(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR2A", "042025",
                 gstr2a_payload(invoices=[{"ctin": SUPPLIER_B,
                                           "inv": [_inv("INV-99")]}]))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload())

    result = _build(tmp_path, "P2A_VS_P2B")
    only = [row for row in result.sections[1].rows if row["Bucket"] == "Only in 2A"]
    assert len(only) == 1
    assert only[0]["2B taxable"] == "—"
    assert any(f.tone == "error" for f in result.findings)


def test_amount_difference_is_flagged(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR2A", "042025",
                 gstr2a_payload(invoices=[{"ctin": SUPPLIER_A,
                                           "inv": [_inv("INV-3", taxable="1000")]}]))
    write_record(client_dir, "GSTR2B", "042025",
                 gstr2b_payload(invoices=[{"ctin": SUPPLIER_A,
                                           "inv": [_inv("INV-3", taxable="900",
                                                        igst="162")]}]))

    result = _build(tmp_path, "P2A_VS_P2B")
    row = next(row for row in result.sections[1].rows if row["Doc no"] == "INV-3")
    assert row["Bucket"] == "Amount differs"
    assert row["Difference"] == "-100.00"


def test_different_number_same_date_and_value_is_number_differs(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR2A", "042025",
                 gstr2a_payload(invoices=[{"ctin": SUPPLIER_A,
                                           "inv": [_inv("INV-14")]}]))
    write_record(client_dir, "GSTR2B", "042025",
                 gstr2b_payload(invoices=[{"ctin": SUPPLIER_A,
                                           "inv": [_inv("INV-15")]}]))

    result = _build(tmp_path, "P2A_VS_P2B")
    buckets = {row["Bucket"] for row in result.sections[1].rows}
    assert "Number differs" in buckets


def test_p2a_vs_p2b_has_supplier_and_month_sections(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR2A", "042025",
                 gstr2a_payload(invoices=[{"ctin": SUPPLIER_B,
                                           "inv": [_inv("INV-99")]}]))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload())
    result = _build(tmp_path, "P2A_VS_P2B")
    names = [section.name for section in result.sections]
    assert names == ["Summary", "Difference detail", "By supplier", "By month"]


# --------------------------------------------------------------------------
# Report C — 3B vs 2B
# --------------------------------------------------------------------------

def test_excess_itc_claim_is_reported(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR3B", "042025",
                 gstr3b_payload(itc_igst="500"))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload(itc_igst="90"))

    result = _build(tmp_path, "P3B_VS_P2B")
    april = next(row for row in result.sections[0].rows if row["Month"] == "Apr-2025")
    assert april["State"] == "Excess"
    assert april["Excess / (Short)"] == "+410.00"
    assert any("interest" in f.text.lower() for f in result.findings)


def test_short_itc_claim_is_reported(tmp_path):
    client_dir = str(tmp_path)
    write_record(client_dir, "GSTR3B", "042025", gstr3b_payload(itc_igst="0"))
    write_record(client_dir, "GSTR2B", "042025", gstr2b_payload(itc_igst="500"))

    result = _build(tmp_path, "P3B_VS_P2B")
    april = next(row for row in result.sections[0].rows if row["Month"] == "Apr-2025")
    assert april["State"] == "Short"
    assert any("still available" in f.text for f in result.findings)


def test_p3b_p2b_has_heads_and_itc_type_sections(tmp_path):
    seed_complete_year(str(tmp_path))
    result = _build(tmp_path, "P3B_VS_P2B")
    names = [section.name for section in result.sections]
    assert names == ["Summary", "Tax heads", "ITC by type"]
    assert result.complete
    assert all(row["State"] == "OK" for row in result.sections[0].rows[:12])
