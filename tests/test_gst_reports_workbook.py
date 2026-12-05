"""Excel export of a reconciliation report (F-137)."""

from __future__ import annotations

from datetime import datetime

from openpyxl import load_workbook

from core.gst_reports.context import ReportContext
from core.gst_reports.registry import get_report
from core.gst_reports.workbook import (
    build_workbook,
    report_filename,
    save_report_workbook,
)
from tests.gst_report_fixtures import FY, GSTIN, seed_complete_year


def _result(tmp_path, code="THREE_WAY"):
    seed_complete_year(str(tmp_path))
    context = ReportContext(str(tmp_path), GSTIN, FY)
    return get_report(code).build(context)


def test_workbook_has_cover_summary_detail_and_readme(tmp_path):
    result = _result(tmp_path)
    path = tmp_path / "report.xlsx"
    build_workbook(str(path), result, client="Sample Pvt Ltd", gstin=GSTIN,
                   fy=FY, generated=datetime(2026, 12, 4, 10, 30))
    book = load_workbook(str(path))
    assert book.sheetnames[0] == "Cover"
    assert "Summary" in book.sheetnames
    assert "ReadMe" in book.sheetnames
    assert "Tax heads" in book.sheetnames

    cover = book["Cover"]
    values = [cover.cell(row=row, column=2).value for row in range(1, 20)]
    assert "Sample Pvt Ltd" in values
    assert "2025-26" in values


def test_summary_sheet_keeps_money_as_numbers_and_totals(tmp_path):
    result = _result(tmp_path)
    path = tmp_path / "report.xlsx"
    build_workbook(str(path), result)
    summary = load_workbook(str(path))["Summary"]
    headers = [cell.value for cell in summary[2]]
    taxable_col = headers.index("1: Taxable") + 1
    first_value = summary.cell(row=3, column=taxable_col).value
    assert isinstance(first_value, (int, float))
    assert first_value == 1000
    last_row = summary.max_row
    labels = [summary.cell(row=row, column=1).value for row in range(1, last_row + 1)]
    assert any(str(label).startswith("Total (") for label in labels)


def test_readme_explains_columns(tmp_path):
    result = _result(tmp_path)
    path = tmp_path / "report.xlsx"
    build_workbook(str(path), result)
    readme = load_workbook(str(path))["ReadMe"]
    text = " ".join(str(cell.value) for row in readme.iter_rows() for cell in row)
    assert "GSTR-3B" in text or "GSTR-3B" in text.upper()
    assert "CGST Act 2017" in text


def test_partial_report_names_missing_months_on_cover(tmp_path):
    seed_complete_year(str(tmp_path), skip=("062025",))
    context = ReportContext(str(tmp_path), GSTIN, FY)
    result = get_report("THREE_WAY").build(context)
    path = tmp_path / "partial.xlsx"
    build_workbook(str(path), result, gstin=GSTIN, fy=FY)
    cover = load_workbook(str(path))["Cover"]
    text = " ".join(str(cell.value) for row in cover.iter_rows() for cell in row)
    assert "Jun-2025" in text
    assert "No" in text            # Complete: No


def test_save_report_workbook_writes_under_gst_reports(tmp_path):
    result = _result(tmp_path)
    path = save_report_workbook(str(tmp_path), result, client="Sample Pvt Ltd",
                                gstin=GSTIN, fy=FY)
    assert path.endswith(".xlsx")
    assert "GST-Reports" in path.replace("\\", "/")
    assert FY in path
    second = save_report_workbook(str(tmp_path), result, gstin=GSTIN, fy=FY,
                                  generated=datetime(2026, 12, 4, 10, 31))
    assert second != path


def test_report_filename_is_safe_and_stamped():
    name = report_filename("P2A_VS_P2B", GSTIN, FY, datetime(2026, 12, 4, 9, 5))
    assert name.startswith("P2A_VS_P2B_")
    assert name.endswith("_20261204-0905.xlsx")
