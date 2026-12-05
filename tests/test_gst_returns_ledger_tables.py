"""Ledger table tests (synthetic data only)."""

from __future__ import annotations

from openpyxl import load_workbook

from core.gst_returns.ledger_tables import ledger_tables
from core.gst_returns.normalise import normalise_ledger_rows
from core.gst_returns.workbook import ledger_workbook

GSTIN = "00AAAAA0000A0Z0"


def _cash_payload():
    return {"data": {"tr": [
        {"dpt_dt": "01/04/2026", "desc": "Opening Balance",
         "cgstbal": {"tot": "100"}},
        {"dpt_dt": "05/04/2026", "desc": "Payment", "ref_no": "REF1",
         "tr_typ": "Cr", "igstTaxAmt": "50"},
        {"dpt_dt": "10/04/2026", "desc": "Set-off", "ref_no": "REF2",
         "tr_typ": "Dr", "igst": {"tx": "20", "tot": "20"},
         "igstbal": {"tot": "30"}},
        {"dpt_dt": "30/04/2026", "desc": "Closing Balance",
         "igstbal": {"tot": "30"}, "cgstbal": {"tot": "100"}},
    ]}}


def test_cash_ledger_tables_have_summary_transactions_and_closing():
    tables = ledger_tables(_cash_payload(), "CASH", gstin=GSTIN)
    names = [table.name for table in tables]
    assert names == ["Summary", "Transactions", "Closing Balance"]

    summary = tables[0]
    igst = next(row for row in summary.rows if row["Head"] == "IGST")
    assert igst["Credit"] == "50.00"
    assert igst["Debit"] == "20.00"
    assert igst["Closing"] == "30.00"

    transactions = tables[1]
    assert len(transactions.rows) == 2
    assert transactions.rows[0]["Reference"] == "REF1"
    assert transactions.rows[0]["IGST"] == "50.00"

    closing = tables[2]
    assert next(row for row in closing.rows
                if row["Head"] == "CGST")["Closing Balance"] == "100.00"


def test_empty_ledger_returns_summary_only():
    tables = ledger_tables({"data": {"tr": []}}, "CREDIT", gstin=GSTIN)
    assert tables[0].name == "Summary"
    assert not any(table.rows for table in tables if table.name == "Transactions")


def test_negative_liability_csv():
    text = ("dt,desc,ref_no,tr_typ,igstTaxAmt\n"
            "01/04/2026,Negative liability carried,REF1,Dr,100\n"
            "01/05/2026,Adjusted,REF2,Cr,40\n")
    tables = ledger_tables(text, "NEGATIVE_LIABILITY", gstin=GSTIN)
    transactions = next(t for t in tables if t.name == "Transactions")
    assert len(transactions.rows) == 2
    assert transactions.rows[0]["IGST"] == "100.00"


def test_unknown_ledger_code_is_still_normalised():
    tables = ledger_tables({"tr": [{"dt": "01/04/2026", "desc": "Entry",
                                    "camt": "9"}]}, "SOMETHING", gstin=GSTIN)
    transactions = next(t for t in tables if t.name == "Transactions")
    assert transactions.rows[0]["CGST"] == "9.00"


def test_ledger_workbook_round_trip(tmp_path):
    txns, _balance = normalise_ledger_rows(
        _cash_payload()["data"]["tr"], ledger_code="CASH", gstin=GSTIN)
    path = ledger_workbook(str(tmp_path / "cash.xlsx"), txns,
                           ledger="Electronic Cash Ledger", gstin=GSTIN,
                           start="2026-04-01", end="2026-04-30")
    book = load_workbook(path, data_only=True)
    assert "Transactions" in book.sheetnames
    sheet = book["Transactions"]
    found = None
    for row in range(1, sheet.max_row + 1):
        values = [sheet.cell(row=row, column=col).value
                  for col in range(1, sheet.max_column + 1)]
        if "IGST" in values:
            found = (row, values.index("IGST") + 1)
            break
    assert found is not None
    header_row, money_col = found
    money = [sheet.cell(row=row, column=money_col).value
             for row in range(header_row + 1, sheet.max_row + 1)]
    assert 50 in money
