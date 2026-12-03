"""Excel workbooks for GST returns and ledgers (F-51).

One sheet per portal table, a header block that says where the data came from,
real numbers with two decimals for money, and a totals row. The raw JSON stays
beside every workbook so it can always be regenerated.
"""

from __future__ import annotations

import os
import re
from typing import Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.gst_returns.model import ReportTable, money

MONEY_HEADERS = {
    "taxable value", "igst", "cgst", "sgst", "cess", "value", "total",
    "document value", "running balance", "balance", "interest", "penalty",
    "fee", "other", "tax",
}

_HEADER_FILL = PatternFill("solid", fgColor="E8EEF7")
_TOTAL_FILL = PatternFill("solid", fgColor="F4F6FA")
_MONEY_FORMAT = "#,##0.00"
_BAD_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")


def _sheet_title(name: str, used: set[str]) -> str:
    title = _BAD_SHEET_CHARS.sub("-", name or "Table").strip()[:31] or "Table"
    base = title
    index = 2
    while title in used:
        suffix = f" {index}"
        title = (base[:31 - len(suffix)] + suffix)
        index += 1
    used.add(title)
    return title


def _as_number(value):
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return value


def _is_money(header: str) -> bool:
    return header.strip().lower() in MONEY_HEADERS


def write_workbook(path: str, tables: Iterable[ReportTable],
                   header: dict[str, str] | None = None) -> str:
    """Write ``tables`` to ``path``; returns the path."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    book = Workbook()
    book.remove(book.active)
    used_titles: set[str] = set()

    for index, table in enumerate(tables or []):
        title = _sheet_title(table.name or f"Table{index + 1}", used_titles)
        sheet = book.create_sheet(title=title)
        row_index = 1

        for key, value in (header or {}).items():
            sheet.cell(row=row_index, column=1, value=key).font = Font(bold=True)
            sheet.cell(row=row_index, column=2, value=value)
            row_index += 1
        if header:
            row_index += 1

        columns = list(table.headers or [])
        if not columns and table.rows:
            columns = list(table.rows[0])
        if not columns:
            sheet.cell(row=row_index, column=1, value="No data")
            continue

        header_row = row_index
        for col, name in enumerate(columns, start=1):
            cell = sheet.cell(row=header_row, column=col, value=name)
            cell.font = Font(bold=True)
            cell.fill = _HEADER_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center")
        row_index += 1

        totals = {name: 0.0 for name in columns if _is_money(name)}
        for record in table.rows:
            for col, name in enumerate(columns, start=1):
                value = record.get(name, "")
                if _is_money(name):
                    number = _as_number(value)
                    cell = sheet.cell(row=row_index, column=col, value=number)
                    cell.number_format = _MONEY_FORMAT
                    if isinstance(number, (int, float)):
                        totals[name] += float(number)
                else:
                    sheet.cell(row=row_index, column=col, value=value)
            row_index += 1

        if totals:
            label_cell = sheet.cell(row=row_index, column=1, value="Total")
            label_cell.font = Font(bold=True)
            label_cell.fill = _TOTAL_FILL
            for col, name in enumerate(columns, start=1):
                if name not in totals:
                    continue
                cell = sheet.cell(row=row_index, column=col,
                                  value=round(totals[name], 2))
                cell.number_format = _MONEY_FORMAT
                cell.font = Font(bold=True)
                cell.fill = _TOTAL_FILL

        sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)
        for col, name in enumerate(columns, start=1):
            width = max(12, min(42, len(str(name)) + 4))
            sample = [str(record.get(name, "")) for record in table.rows[:50]]
            if sample:
                width = max(width, min(42, max(len(item) for item in sample) + 2))
            sheet.column_dimensions[get_column_letter(col)].width = width

    if not book.sheetnames:
        book.create_sheet("Data").cell(row=1, column=1, value="No data")
    book.save(path)
    return path


def return_workbook(path: str, tables: Iterable[ReportTable], *,
                    client: str = "", gstin: str = "", report: str = "",
                    period: str = "", fy: str = "", fetched: str = "",
                    source: str = "") -> str:
    header = {
        "Client": client,
        "GSTIN": gstin,
        "Report": report,
        "Period": period,
        "Financial year": fy,
        "Fetched": fetched,
        "Source": source,
    }
    return write_workbook(path, tables, {k: v for k, v in header.items() if v})


def ledger_workbook(path: str, txns: list, *, ledger: str = "",
                    gstin: str = "", start: str = "", end: str = "") -> str:
    rows = []
    for txn in txns:
        heads = txn.heads or {}
        rows.append({
            "Date": txn.txn_date,
            "Description": txn.description,
            "Reference": txn.ref_no,
            "Period": txn.period,
            "Type": txn.tr_type,
            "IGST": heads.get("igst", {}).get("tot", "0.00"),
            "CGST": heads.get("cgst", {}).get("tot", "0.00"),
            "SGST": heads.get("sgst", {}).get("tot", "0.00"),
            "Cess": heads.get("cess", {}).get("tot", "0.00"),
            "Total": txn.total,
            "Balance IGST": (txn.balance or {}).get("igst", "0.00"),
            "Balance CGST": (txn.balance or {}).get("cgst", "0.00"),
            "Balance SGST": (txn.balance or {}).get("sgst", "0.00"),
            "Balance Cess": (txn.balance or {}).get("cess", "0.00"),
        })
    table = ReportTable(name="Transactions", headers=list(rows[0]) if rows else [], rows=rows)
    header = {"Ledger": ledger, "GSTIN": gstin,
              "From": start, "To": end}
    return write_workbook(path, [table], {k: v for k, v in header.items() if v})
