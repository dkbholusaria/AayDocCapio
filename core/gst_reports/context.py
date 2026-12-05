"""Read-side context for one reconciliation report (F-137).

Loads the stored records and payloads once per report build, so a builder never
touches the file system directly and every rule stays testable.
"""

from __future__ import annotations

from datetime import date

from core.gst_returns.model import (
    STATUS_FAILED,
    STATUS_NO_RECORDS,
    STATUS_NOT_APPLICABLE,
    STATUS_NOT_FILED,
    STATUS_OK,
    STATUS_PARTIAL,
    Period,
    iter_periods,
)
from core.gst_returns.query import load_payload
from core.gst_returns.store import find_returns, record_complete

from core.gst_reports.model import (
    COVERAGE_FAILED,
    COVERAGE_MISSING,
    COVERAGE_NO_DATA,
    COVERAGE_OK,
    COVERAGE_PARTIAL,
    CoverageCell,
    worst_state,
)

_RESOLVED_WITHOUT_DATA = {
    STATUS_NO_RECORDS,
    STATUS_NOT_APPLICABLE,
    STATUS_NOT_FILED,
}


class ReportContext:
    """One client, GSTIN and financial year, with the stored records loaded."""

    def __init__(self, client_dir: str, gstin: str, fy_key: str, *,
                 months: list[str] | None = None,
                 client_name: str = "", today: date | None = None):
        self.client_dir = client_dir
        self.gstin = gstin or ""
        self.fy_key = fy_key
        self.client_name = client_name or ""
        self.today = today or date.today()
        self.months = list(months) if months else [
            period.key for period in iter_periods([fy_key], kind="month")]
        self._records: dict[str, list] = {}
        self._payloads: dict[tuple[str, str], object] = {}

    # ------------------------------------------------------------------
    # Periods
    # ------------------------------------------------------------------
    @property
    def periods(self) -> list[Period]:
        out = []
        for key in self.months:
            try:
                out.append(Period.parse(key, kind="month"))
            except ValueError:
                continue
        return out

    @property
    def fy_months(self) -> list[str]:
        """Every month of the financial year, for a whole-year search."""
        return [period.key for period in iter_periods([self.fy_key], kind="month")]

    def label(self, period_key: str) -> str:
        try:
            return Period.parse(period_key, kind="month").label
        except ValueError:
            return period_key

    # ------------------------------------------------------------------
    # Records
    # ------------------------------------------------------------------
    def records(self, code: str) -> list:
        key = code.upper()
        if key not in self._records:
            found = find_returns(self.client_dir, fy=self.fy_key,
                                 report_code=key)
            if self.gstin:
                exact = [record for record in found
                         if not record.gstin or record.gstin == self.gstin]
                found = exact or found
            self._records[key] = sorted(found, key=lambda record: record.period_key)
        return self._records[key]

    def record(self, code: str, period_key: str):
        """The record stored exactly under this portal period key."""
        for record in self.records(code):
            if record.period_key == period_key:
                return record
        return None

    def covering_record(self, code: str, period_key: str):
        """A quarterly record whose span contains the month.

        An annual (``03YYYY``) record is never treated as covering a month: the
        report reads each month's own return, and a missing month must stay a
        gap the user can fill rather than hide behind the annual return.
        """
        try:
            month = Period.parse(period_key, kind="month")
        except ValueError:
            return None
        for record in self.records(code):
            if record.period_key == period_key:
                continue
            if record.period_key.startswith("03"):
                continue
            if record.period_key[:2] not in {"06", "09", "12"}:
                continue
            try:
                stored = Period.parse(record.period_key, kind="quarter")
            except ValueError:
                continue
            if stored.start <= month.start <= stored.end:
                return record
        return None

    def payload(self, code: str, period_key: str):
        """The parsed JSON of the record stored for this period, or None."""
        cache_key = (code.upper(), period_key)
        if cache_key in self._payloads:
            return self._payloads[cache_key]
        record = self.record(code, period_key)
        payload = None
        if record is not None and record.files:
            payload = load_payload(self.client_dir, record)
        self._payloads[cache_key] = payload
        return payload

    def payloads(self, code: str) -> list[tuple[str, object]]:
        """(period_key, payload) for every stored record of a report."""
        out = []
        for record in self.records(code):
            if record.period_key not in self.months:
                continue
            payload = self.payload(code, record.period_key)
            if payload is not None:
                out.append((record.period_key, payload))
        return out

    # ------------------------------------------------------------------
    # Coverage
    # ------------------------------------------------------------------
    def classify(self, code: str, period_key: str) -> tuple[str, str]:
        """(state, note) for one report in one month."""
        record = self.record(code, period_key)
        if record is None:
            covering = self.covering_record(code, period_key)
            if covering is not None:
                return COVERAGE_OK, f"Filed in {self.label(covering.period_key)}"
            return COVERAGE_MISSING, "Not downloaded"
        if record.status in _RESOLVED_WITHOUT_DATA and not record.files:
            return COVERAGE_NO_DATA, record.error_message or "No data on the portal"
        if not record_complete(self.client_dir, record):
            return COVERAGE_PARTIAL, "A saved file is missing or changed"
        if record.status == STATUS_OK:
            return COVERAGE_OK, ""
        if record.status == STATUS_PARTIAL:
            return COVERAGE_PARTIAL, record.error_message or "Partly downloaded"
        if record.status == STATUS_FAILED:
            return COVERAGE_FAILED, record.error_message or "Last download failed"
        return COVERAGE_MISSING, record.error_message or "Not downloaded"

    def coverage(self, codes: tuple[str, ...] | list[str]) -> list[CoverageCell]:
        cells: list[CoverageCell] = []
        for period_key in self.months:
            per_report: dict[str, str] = {}
            notes: list[str] = []
            for code in codes:
                state, note = self.classify(code, period_key)
                per_report[code] = state
                if note and state != COVERAGE_OK:
                    notes.append(f"{code}: {note}")
            cells.append(CoverageCell(
                period_key=period_key,
                label=self.label(period_key),
                state=worst_state(per_report.values()),
                per_report=per_report,
                detail="; ".join(notes),
            ))
        return cells

    def missing_pairs(self, codes: tuple[str, ...] | list[str]) -> list[dict]:
        """Every (report, month) that still needs a download."""
        pairs = []
        for cell in self.coverage(codes):
            for code in codes:
                state = cell.per_report.get(code, COVERAGE_MISSING)
                if state in {COVERAGE_MISSING, COVERAGE_PARTIAL, COVERAGE_FAILED}:
                    pairs.append({
                        "code": code,
                        "period_key": cell.period_key,
                        "label": cell.label,
                        "state": state,
                    })
        return pairs
