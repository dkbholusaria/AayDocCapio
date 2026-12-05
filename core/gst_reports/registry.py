"""Registry of GST reconciliation reports (F-137).

The page, the coverage check and the gap-fill download all read this table.
Adding a report later means adding one ``ReportSpec`` and one builder module;
nothing in the UI or the download engine changes.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.gst_reports.model import ReportResult

if TYPE_CHECKING:                      # pragma: no cover - typing only
    from core.gst_reports.context import ReportContext


@dataclass(frozen=True)
class ReportSpec:
    code: str
    title: str
    description: str
    #: Stored report codes the builder reads, in display order.
    needs: tuple[str, ...]
    #: ``module:function``; imported only when the report is built.
    builder: str
    #: Correlation grain the coverage check uses.
    grain: str = "financial_year"       # financial_year | month
    #: Sort order on the page.
    order: int = 0

    def build(self, context: "ReportContext") -> ReportResult:
        module_name, _, function_name = self.builder.partition(":")
        module = importlib.import_module(module_name)
        function = getattr(module, function_name)
        return function(context, self)


REGISTRY: dict[str, ReportSpec] = {
    "THREE_WAY": ReportSpec(
        code="THREE_WAY",
        title="Return reconciliation — 3B vs 1 vs 2B",
        description=(
            "Outward supplies and ITC, month by month, for GSTR-1, GSTR-3B and "
            "GSTR-2B with the difference beside each. The one-page health check "
            "for a financial year."
        ),
        needs=("GSTR1", "GSTR3B", "GSTR2B"),
        builder="core.gst_reports.three_way:build",
        grain="month",
        order=10,
    ),
    "P2A_VS_P2B": ReportSpec(
        code="P2A_VS_P2B",
        title="GSTR-2A vs GSTR-2B — where the difference is",
        description=(
            "Document-level comparison of the two inward statements: matched, "
            "amount differs, moved to a later month, only in 2A, only in 2B, "
            "and number differs. Every month is searched before a document is "
            "called missing."
        ),
        needs=("GSTR2A", "GSTR2B"),
        builder="core.gst_reports.p2a_p2b:build",
        grain="financial_year",
        order=20,
    ),
    "P3B_VS_P2B": ReportSpec(
        code="P3B_VS_P2B",
        title="GSTR-3B vs GSTR-2B — ITC claimed vs available",
        description=(
            "ITC available in GSTR-2B against ITC claimed in GSTR-3B, by month "
            "and by tax head, with the excess or short claim and the year-to-date "
            "effect."
        ),
        needs=("GSTR3B", "GSTR2B"),
        builder="core.gst_reports.p3b_p2b:build",
        grain="month",
        order=30,
    ),
}


def reports() -> list[ReportSpec]:
    return sorted(REGISTRY.values(), key=lambda spec: (spec.order, spec.code))


def get_report(code: str) -> ReportSpec:
    key = (code or "").strip().upper()
    if key not in REGISTRY:
        raise KeyError(f"unknown GST report: {code!r}")
    return REGISTRY[key]


def default_report() -> ReportSpec:
    return reports()[0]


def all_needs() -> tuple[str, ...]:
    """Every stored report code any reconciliation reads, de-duplicated."""
    seen: list[str] = []
    for spec in reports():
        for code in spec.needs:
            if code not in seen:
                seen.append(code)
    return tuple(seen)
