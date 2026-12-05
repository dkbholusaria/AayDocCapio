"""Table extraction and Excel writer tests (synthetic data only)."""

from __future__ import annotations

from openpyxl import load_workbook

from core.gst_returns.tables import (
    gstr1_tables,
    gstr2a_tables,
    gstr2b_tables,
    gstr3b_tables,
    tables_for,
)
from core.gst_returns.workbook import return_workbook


def _gstr1_payload():
    return {"b2b": [{"ctin": "11BBBBB1111B1Z1", "inv": [{
        "inum": "INV-1", "idt": "01-10-2024", "val": "1180", "pos": "11",
        "itms": [{"num": 1, "itm_det": {"rt": 18, "txval": "1000",
                                        "iamt": "180"}}],
    }]}], "b2cs": [{"typ": "OE", "pos": "11", "rt": 18,
                    "txval": "500", "camt": "45", "samt": "45"}],
        "hsn": {"hsn_b2b": [{"hsn_sc": "9997", "num": 1, "txval": "1000",
                             "iamt": "180"}]},
        "doc_issue": {"doc_det": [{"doc_num": "Invoices", "docs": [{
            "from": "1", "to": "2", "totnum": 2, "cancel": 0,
            "net_issue": 2}]}]}}


def test_gstr1_tables_flatten_invoices_and_items():
    tables = gstr1_tables(_gstr1_payload())
    names = [table.name for table in tables]
    assert "B2B" in names and "B2CS" in names and "HSN" in names
    b2b = next(table for table in tables if table.name == "B2B")
    assert b2b.rows[0]["Supplier GSTIN"] == "11BBBBB1111B1Z1"
    assert b2b.rows[0]["Document No"] == "INV-1"
    assert b2b.rows[0]["Taxable Value"] == "1000.00"
    summary = next(table for table in tables if table.name == "Summary")
    assert summary.rows[0]["Taxable Value"] == "1500.00"


def test_gstr2a_and_2b_tables():
    payload = {"b2b": [{"ctin": "11BBBBB1111B1Z1", "inv": [{
        "inum": "A-1", "idt": "01-10-2024", "val": "118",
        "itms": [{"num": 1, "itm_det": {"txval": "100", "iamt": "18"}}],
    }]}], "cdn": [{"ctin": "11BBBBB1111B1Z1", "nt": [{
        "nt_num": "CN-1", "nt_dt": "02-10-2024", "val": "59",
        "itms": [{"num": 1, "itm_det": {"txval": "50", "camt": "9"}}],
    }]}]}
    assert any(table.name == "B2B" for table in gstr2a_tables(payload))
    assert any(table.name == "Credit/Debit Notes" for table in gstr2a_tables(payload))
    assert any(table.name == "B2B" for table in gstr2b_tables(payload))


def test_gstr3b_tables():
    payload = {"data": {
        "osup_det": {"txval": "1000", "iamt": "180"},
        "itc_elg": {"itc_avl": [{"ty": "IMPG", "iamt": "50"}]},
        "taxpayble": {"pdcash": [{"iamt": "100", "tot": "100"}]},
    }}
    tables = gstr3b_tables(payload)
    names = [table.name for table in tables]
    assert "3.1 Outward Supplies" in names
    assert "4 Eligible ITC" in names
    assert "6 Payment of Tax" in names


def test_unknown_report_falls_back_to_generic_table():
    tables = tables_for("GSTR9", {"data": {"a": 1}})
    assert tables[0].name == "Data"


def test_workbook_has_header_sheets_numbers_and_totals(tmp_path):
    tables = gstr1_tables(_gstr1_payload())
    path = return_workbook(
        str(tmp_path / "GSTR1.xlsx"), tables, client="Sample Client",
        gstin="00AAAAA0000A0Z0", report="GSTR-1", period="102024",
        fy="2024-25", fetched="2026-12-02T10:00:00", source="portal")
    book = load_workbook(path, data_only=True)
    assert "B2B" in book.sheetnames
    sheet = book["B2B"]
    assert sheet["A1"].value == "Client"
    assert sheet["B1"].value == "Sample Client"
    # Header block has one row per field + one blank; header at row 9, data 10.
    assert sheet["A9"].value == "Supplier GSTIN"
    headers = [cell.value for cell in sheet[9]]
    taxable_col = headers.index("Taxable Value") + 1
    assert isinstance(sheet.cell(row=10, column=taxable_col).value, (int, float))
    assert sheet.cell(row=10, column=taxable_col).value == 1000
    total_row = sheet.max_row
    assert sheet.cell(row=total_row, column=1).value == "Total"
    assert sheet.cell(row=total_row, column=taxable_col).value == 1000


def test_multi_part_payloads_are_merged_for_preview(tmp_path):
    import json
    import os
    from core.gst_returns.model import Provenance, ReturnRecord
    from core.gst_returns.query import load_payload, preview_tables
    from core.gst_returns.store import attach_file, upsert_return

    client_dir = str(tmp_path / "client")
    folder = os.path.join(client_dir, "GST-Returns", "2024-25", "GSTR2A")
    os.makedirs(folder, exist_ok=True)
    part1 = os.path.join(folder, "GSTR2A_00AAAAA0000A0Z0_102024.json")
    part2 = os.path.join(folder, "GSTR2A_00AAAAA0000A0Z0_102024_f2.json")
    with open(part1, "w", encoding="utf-8") as handle:
        json.dump({"b2b": [{"ctin": "11BBBBB1111B1Z1", "inv": [
            {"inum": "A-1", "idt": "01-10-2024", "val": "118"}]}]}, handle)
    with open(part2, "w", encoding="utf-8") as handle:
        json.dump({"b2b": [{"ctin": "22CCCCC2222C2Z2", "inv": [
            {"inum": "B-1", "idt": "02-10-2024", "val": "236"}]}]}, handle)

    record = ReturnRecord(
        report_uid="gstret:2a", client_key="client", gstin="00AAAAA0000A0Z0",
        fy_key="2024-25", period_key="102024", report_code="GSTR2A",
        status="ok", provenance=Provenance())
    attach_file(client_dir, record.files, part1, format="json", part="main")
    attach_file(client_dir, record.files, part2, format="json", part="f2")
    upsert_return(client_dir, record)

    payload = load_payload(client_dir, record)
    assert len(payload["b2b"]) == 2
    tables = preview_tables(client_dir, record)
    b2b = next(table for table in tables if table.name == "B2B")
    assert {row["Supplier GSTIN"] for row in b2b.rows} == {
        "11BBBBB1111B1Z1", "22CCCCC2222C2Z2"}
