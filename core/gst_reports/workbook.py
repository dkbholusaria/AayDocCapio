"""Excel workbook for a GST reconciliation report (F-137).

Cover, Summary, one sheet per detail section, then a ReadMe that explains every
column in plain English. The styling follows the F-51 workbook so a CA sees the
same look everywhere: header fill, frozen headers, real numbers with two
decimals, and a totals row.
"""

from __future__ import annotations

import os
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.gst_returns.store import dedupe_path, safe_segment
from core.gst_reports.model import ReportResult, state_label

_HEADER_FILL = PatternFill("solid", fgColor="E8EEF7")
_TOTAL_FILL = PatternFill("solid", fgColor="F4F6FA")
_TITLE_FILL = PatternFill("solid", fgColor="DDE7F5")
_WARN_FILL = PatternFill("solid", fgColor="FFF7ED")
_BAD_FILL = PatternFill("solid", fgColor="FEF2F2")
_GOOD_FILL = PatternFill("solid", fgColor="F0FDF4")
_MONEY = "#,##0.00"
_BAD_SHEET = re.compile(r"[\\/*?:\[\]]")

MONEY_HINTS = ("taxable", "value", "igst", "cgst", "sgst", "cess", "tax",
               "difference", "gap", "итс", "itc", "excess", "short", "ytd",
               "annual", "net claimed", "tax short", "claimed", "available")


def _sheet(name: str, used: set[str]) -> str:
    title = _BAD_SHEET.sub("-", name or "Sheet").strip()[:31] or "Sheet"
    base, index = title, 2
    while title in used:
        suffix = f" {index}"
        title = base[:31 - len(suffix)] + suffix
        index += 1
    used.add(title)
    return title


def _is_money(header: str) -> bool:
    lowered = header.strip().lower()
    return any(hint in lowered for hint in MONEY_HINTS) and "%" not in lowered


def _as_number(value):
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return str(value)


def _write_table(sheet, table, start_row: int) -> int:
    row = start_row
    title = sheet.cell(row=row, column=1, value=table.name)
    title.font = Font(bold=True, size=12)
    title.fill = _TITLE_FILL
    row += 1

    columns = list(table.headers or [])
    if not columns and table.rows:
        columns = list(table.rows[0])
    if not columns:
        sheet.cell(row=row, column=1, value="No data")
        return row + 1

    for col, name in enumerate(columns, start=1):
        cell = sheet.cell(row=row, column=col, value=name)
        cell.font = Font(bold=True)
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)
    header_row = row
    row += 1

    totals = {name: 0.0 for name in columns if _is_money(name)}
    for record in table.rows:
        is_total = str(record.get(columns[0], "")).strip().lower().startswith("total")
        for col, name in enumerate(columns, start=1):
            value = record.get(name, "")
            if _is_money(name):
                number = _as_number(value)
                cell = sheet.cell(row=row, column=col, value=number)
                if isinstance(number, (int, float)):
                    cell.number_format = _MONEY
                    if not is_total:
                        totals[name] += float(number)
            else:
                cell = sheet.cell(row=row, column=col, value=value)
            if is_total:
                cell.font = Font(bold=True)
                cell.fill = _TOTAL_FILL
        row += 1

    if totals and not any(str(record.get(columns[0], "")).lower().startswith("total")
                          for record in table.rows):
        label = sheet.cell(row=row, column=1, value="Total")
        label.font = Font(bold=True)
        for col, name in enumerate(columns, start=1):
            if name not in totals:
                continue
            cell = sheet.cell(row=row, column=col, value=round(totals[name], 2))
            cell.number_format = _MONEY
            cell.font = Font(bold=True)
        row += 1

    sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)
    for col, name in enumerate(columns, start=1):
        sample = [str(record.get(name, "")) for record in table.rows[:120]]
        width = max(9, min(38, len(str(name)) + 3))
        if sample:
            width = max(width, min(38, max(len(item) for item in sample) + 2))
        sheet.column_dimensions[get_column_letter(col)].width = width
    return row + 1


def _cover_sheet(sheet, result: ReportResult, header: dict, gaps: str) -> None:
    sheet.column_dimensions["A"].width = 26
    sheet.column_dimensions["B"].width = 92
    sheet.cell(row=1, column=1, value=result.title).font = Font(bold=True, size=15)
    tone_fill = {
        "bad": _BAD_FILL, "error": _BAD_FILL, "warn": _WARN_FILL,
        "warning": _WARN_FILL, "good": _GOOD_FILL, "success": _GOOD_FILL,
    }
    row = 3
    for key, value in header.items():
        label = sheet.cell(row=row, column=1, value=key)
        label.font = Font(bold=True)
        sheet.cell(row=row, column=2, value=value)
        row += 1
    if gaps:
        cell = sheet.cell(row=row, column=1, value="Months not included")
        cell.font = Font(bold=True)
        missing = sheet.cell(row=row, column=2, value=gaps)
        missing.fill = _WARN_FILL
        row += 1

    row += 1
    sheet.cell(row=row, column=1, value="Headline figures").font = Font(bold=True, size=12)
    row += 1
    for kpi in result.kpis:
        label = sheet.cell(row=row, column=1, value=kpi.label)
        label.font = Font(bold=True)
        value = sheet.cell(row=row, column=2, value=kpi.value + (f"   {kpi.note}" if kpi.note else ""))
        fill = tone_fill.get(kpi.tone)
        if fill:
            value.fill = fill
        row += 1

    if result.findings:
        row += 1
        sheet.cell(row=row, column=1, value="Findings").font = Font(bold=True, size=12)
        row += 1
        for finding in result.findings:
            tone = {"error": "bad", "warning": "warn", "success": "good"}.get(
                finding.tone, "")
            cell = sheet.cell(row=row, column=1, value=_tone_word(finding.tone))
            cell.font = Font(bold=True)
            text = sheet.cell(row=row, column=2, value=finding.text)
            text.alignment = Alignment(wrap_text=True, vertical="top")
            fill = tone_fill.get(tone)
            if fill:
                text.fill = fill
            row += 1

    row += 1
    note = sheet.cell(
        row=row, column=1,
        value=("Reconciliation aid only. Prepared from the returns already saved "
               "by this app; not a substitute for checking the portal, and not "
               "filing advice. Figures are shown to two decimals with a ₹1 "
               "tolerance applied before anything is called a difference."))
    note.font = Font(italic=True, size=9)
    note.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.merge_cells(start_row=row, start_column=1, end_row=row + 3, end_column=2)


def _tone_word(tone: str) -> str:
    return {"error": "Check", "warning": "Note", "success": "OK",
            "info": "Info"}.get(tone, "Info")


def _readme_sheet(sheet, result: ReportResult) -> None:
    sheet.column_dimensions["A"].width = 30
    sheet.column_dimensions["B"].width = 70
    sheet.column_dimensions["C"].width = 30
    headers = ("Column", "Plain English", "GST reference")
    for col, name in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=col, value=name)
        cell.font = Font(bold=True)
        cell.fill = _HEADER_FILL
    row = 2
    generic = [
        ("Month / Period", "The GST return month this row belongs to.", "MMYYYY on the portal"),
        ("State", "Whether both sources agree (OK), need a look (Minor), or "
                  "differ enough to explain (Check).", "—"),
        ("Difference / Gap", "Third figure minus the second. A positive number "
                             "means more in GSTR-3B than in the source statement.",
         "—"),
        ("Taxable value", "Value of supply before tax.", "Section 15, CGST Act 2017"),
        ("IGST / CGST / SGST / Cess", "The tax heads as filed.",
         "Section 9, CGST Act 2017; IGST Act 2017"),
        ("ITC available", "Input tax credit the portal shows as available to the "
                          "taxpayer for the period.",
         "Section 16, CGST Act 2017; Rule 60(7), CGST Rules 2017"),
        ("ITC claimed", "Input tax credit actually taken in the return.",
         "Section 16 read with Section 38, CGST Act 2017"),
    ]
    for column, meaning, reference in list(result.readme) + generic:
        sheet.cell(row=row, column=1, value=column).font = Font(bold=True)
        cell = sheet.cell(row=row, column=2, value=meaning)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.cell(row=row, column=3, value=reference)
        row += 1
    row += 1
    sheet.cell(row=row, column=1, value="Disclaimer").font = Font(bold=True)


def build_workbook(path: str, result: ReportResult, *,
                   client: str = "", gstin: str = "", fy: str = "",
                   generated: datetime | None = None,
                   source: str = "GST portal returns saved by this app") -> str:
    """Write ``result`` to ``path``; returns the path."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    book = Workbook()
    book.remove(book.active)
    used: set[str] = set()
    generated = generated or datetime.now()

    gaps = ", ".join(cell.label for cell in result.gaps)
    months = len(result.coverage)
    header = {
        "Client": client,
        "GSTIN": gstin,
        "Report": result.title,
        "Financial year": fy,
        "Months included": f"{months - len(result.gaps)} of {months}",
        "Complete": "Yes" if result.complete else "No — partly built",
        "Generated": generated.strftime("%d-%m-%Y %H:%M"),
        "Data source": source,
    }
    _cover_sheet(book.create_sheet(_sheet("Cover", used)), result, header, gaps)

    for index, table in enumerate(result.sections, start=1):
        name = "Summary" if index == 1 else table.name
        sheet = book.create_sheet(_sheet(name, used))
        _write_table(sheet, table, 1)
        if table.rows and index == 1:
            # The summary sheet carries the coverage strip under the totals.
            row = len(table.rows) + 3
            cell = sheet.cell(row=row, column=1, value="Coverage")
            cell.font = Font(bold=True)
            for col, field_name in enumerate(
                    ("Month", "Included", "State", "Detail"), start=1):
                head = sheet.cell(row=row + 1, column=col, value=field_name)
                head.font = Font(bold=True)
                head.fill = _HEADER_FILL
            for offset, item in enumerate(result.coverage, start=2):
                included = "No" if item.is_gap else "Yes"
                sheet.cell(row=row + offset, column=1, value=item.label)
                sheet.cell(row=row + offset, column=2, value=included)
                sheet.cell(row=row + offset, column=3, value=state_label(item.state))
                sheet.cell(row=row + offset, column=4, value=item.detail)
            for col, width in zip("ABCD", (16, 12, 14, 60)):
                sheet.column_dimensions[col].width = width

    _readme_sheet(book.create_sheet(_sheet("ReadMe", used)), result)
    if not book.sheetnames:
        book.create_sheet("Data").cell(row=1, column=1, value="No data")
    book.save(path)
    return path


def report_filename(code: str, gstin: str, fy: str,
                    generated: datetime | None = None) -> str:
    stamp = (generated or datetime.now()).strftime("%Y%m%d-%H%M")
    return (f"{safe_segment(code)}_{safe_segment(gstin)}_{safe_segment(fy)}_"
            f"{stamp}.xlsx")


def reports_dir(client_dir: str, fy: str) -> str:
    return os.path.join(client_dir, "GST-Reports", safe_segment(fy))


def save_report_workbook(client_dir: str, result: ReportResult, *,
                         client: str = "", gstin: str = "", fy: str = "",
                         generated: datetime | None = None) -> str:
    """Write the workbook into ``<client>/GST-Reports/<FY>/`` and return its path."""
    folder = reports_dir(client_dir, fy)
    path = dedupe_path(folder, report_filename(result.code, gstin, fy, generated))
    return build_workbook(path, result, client=client, gstin=gstin, fy=fy,
                          generated=generated)
