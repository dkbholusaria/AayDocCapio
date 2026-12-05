"""Records for GST reconciliation reports (F-137).

Pure data only: no Qt, no Playwright, no file access. A report builder turns a
``ReportContext`` into a ``ReportResult`` and the page and the Excel writer
render that result without knowing which report it came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.gst_returns.model import ReportTable

#: Coverage states, one per month per required report.
COVERAGE_OK = "ok"                 # stored and complete
COVERAGE_NO_DATA = "no_data"       # portal said no records / not filed
COVERAGE_MISSING = "missing"       # never downloaded
COVERAGE_PARTIAL = "partial"       # record present, a file is missing/changed
COVERAGE_FAILED = "failed"         # last fetch failed

#: States that make a month a gap the user can fill with a download.
GAP_STATES = frozenset({COVERAGE_MISSING, COVERAGE_PARTIAL, COVERAGE_FAILED})

#: Severity used when several reports sit on the same month.
_SEVERITY = {
    COVERAGE_OK: 0,
    COVERAGE_NO_DATA: 0,
    COVERAGE_PARTIAL: 2,
    COVERAGE_MISSING: 3,
    COVERAGE_FAILED: 3,
}

_STATE_LABEL = {
    COVERAGE_OK: "Downloaded",
    COVERAGE_NO_DATA: "No data",
    COVERAGE_MISSING: "Missing",
    COVERAGE_PARTIAL: "Incomplete",
    COVERAGE_FAILED: "Failed",
}


def worst_state(states) -> str:
    """The most serious coverage state of a group."""
    ordered = sorted(states or [COVERAGE_OK],
                     key=lambda state: _SEVERITY.get(state, 3), reverse=True)
    return ordered[0] if ordered else COVERAGE_OK


def state_label(state: str) -> str:
    return _STATE_LABEL.get(state, state.replace("_", " ").title())


@dataclass
class CoverageCell:
    """Coverage of one month across every report a report spec needs."""

    period_key: str
    label: str
    state: str = COVERAGE_OK
    per_report: dict[str, str] = field(default_factory=dict)
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "period_key": self.period_key,
            "label": self.label,
            "state": self.state,
            "per_report": dict(self.per_report),
            "detail": self.detail,
        }

    @property
    def is_gap(self) -> bool:
        return self.state in GAP_STATES


@dataclass
class Kpi:
    """One headline number above a report."""

    label: str
    value: str
    note: str = ""
    tone: str = "neutral"      # neutral | good | warn | bad


@dataclass
class Finding:
    """A plain-English observation about the report."""

    text: str
    tone: str = "info"         # info | success | warning | error
    period_key: str = ""


@dataclass
class ReportResult:
    """Everything the page and the workbook need for one built report."""

    code: str
    title: str
    sections: list[ReportTable] = field(default_factory=list)
    kpis: list[Kpi] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    coverage: list[CoverageCell] = field(default_factory=list)
    subtitle: str = ""
    complete: bool = True
    #: (column, plain-English meaning, GST reference) for the ReadMe sheet.
    readme: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def gaps(self) -> list[CoverageCell]:
        return [cell for cell in self.coverage if cell.is_gap]

    @property
    def summary_table(self) -> ReportTable | None:
        return self.sections[0] if self.sections else None
