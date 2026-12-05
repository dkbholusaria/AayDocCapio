"""Pure helper functions behind the GST Returns page (F-51).

No Qt and no Playwright, so every rule below is testable on its own.
"""

from __future__ import annotations

import os
import zipfile

from core.gst_returns.model import (
    STATUS_NO_RECORDS,
    STATUS_NOT_FILED,
    STATUS_OK,
    Period,
    ReportTable,
    ReturnRecord,
)
from core.gst_returns.registry import REPORT_REGISTRY, get_report


def financial_year_choices(today_year: int, earliest: int = 2017) -> list[str]:
    """Financial years the portal could hold, newest first."""
    years = []
    for start in range(today_year, earliest - 1, -1):
        years.append(f"{start}-{str(start + 1)[-2:]}")
    return years


def period_choices(fy_key: str, kind: str = "month") -> list[Period]:
    """Periods inside one financial year, in portal order."""
    from core.gst_returns.model import iter_periods
    if kind == "year":
        return []          # the FY itself is the selection
    return iter_periods([fy_key], kind=kind)


def selectable_periods(fy_key: str, kind: str, timespan: str) -> list[Period]:
    """What the period picker offers for one FY and a timespan choice."""
    if timespan == "full_year":
        return []
    return period_choices(fy_key, kind)


def report_codes(group: str | None = None) -> list[str]:
    """Registry codes in display order, optionally only returns or ledgers."""
    codes = []
    for code, definition in REPORT_REGISTRY.items():
        if group and definition.group != group:
            continue
        codes.append(code)
    return codes


def default_label(code: str) -> str:
    try:
        return get_report(code).display
    except KeyError:
        return code


def safe_extract_zip(zip_path: str, target_dir: str) -> list[str]:
    """Extract a portal zip, rejecting entries that escape ``target_dir``.

    Returns the extracted file paths in archive order.
    """
    os.makedirs(target_dir, exist_ok=True)
    root = os.path.abspath(target_dir)
    extracted = []
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            name = member.filename
            if member.is_dir() or not name:
                continue
            destination = os.path.abspath(os.path.join(root, name))
            if os.path.commonpath([root, destination]) != root:
                raise ValueError(f"unsafe zip entry: {name!r}")
            parent = os.path.dirname(destination)
            os.makedirs(parent, exist_ok=True)
            with archive.open(member) as source, open(destination, "wb") as out:
                out.write(source.read())
            extracted.append(destination)
    return extracted


def files_from_zip(paths: list[str]) -> list[str]:
    """Only the JSON members of a generated return zip are records."""
    return [path for path in paths if path.lower().endswith(".json")]


def load_json_text(text: str):
    import json
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def record_state(record: ReturnRecord | None) -> tuple[str, str]:
    """(badge text, token) for a stored record, for the report list."""
    if record is None:
        return "Not downloaded", "muted"
    status = record.status
    if status == STATUS_OK:
        return "Downloaded", "success"
    if status == STATUS_NO_RECORDS:
        return "No data", "warning"
    if status == STATUS_NOT_FILED:
        return "Not filed", "muted"
    return status.replace("_", " ").title(), "error"


def table_columns(table: ReportTable) -> list[str]:
    """Every column across a table's rows, in first-seen order."""
    columns: list[str] = []
    for row in table.rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return columns


def records_to_rows(records: list[ReturnRecord]) -> list[dict]:
    """Flatten stored return records for a small summary table."""
    rows = []
    for record in records:
        rows.append({
            "Report": default_label(record.report_code),
            "Period": record.period_key,
            "Status": record.status,
            "Filed on": record.filed_on,
            "ARN": record.arn,
            "Files": len(record.files),
            "Fetched": (record.fetched_at or "")[:19],
        })
    return rows
