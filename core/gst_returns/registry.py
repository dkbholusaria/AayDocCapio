"""Registry of GST report and ledger types.

The Returns page is driven by this table. Adding a report means adding one
entry here; the page, the fetcher and the viewer read the same definition.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Fetch flows
FLOW_OFFLINE = "offline_generate"
FLOW_DIRECT = "direct_json"
FLOW_SUMMARY_PAIR = "summary_pair"
FLOW_LEDGER = "ledger"

# Formats
JSON = "json"
PDF = "pdf"
XLSX = "xlsx"
CSV = "csv"

#: Route confidence. ``unknown`` means WS1 still has to capture the endpoint
#: from the portal network tab; the released feature must not ship an unknown
#: in-scope route.
CONF_OFFICIAL = "official"
CONF_OBSERVED = "observed"
CONF_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ReportDef:
    code: str
    display: str
    host: str
    flow: str
    formats: tuple[str, ...]
    requires_filing: bool = False
    parser: str = ""
    preview_columns: str = ""
    confidence: str = CONF_OFFICIAL
    group: str = "return"
    #: Portal API path template, when it is known. ``{period}``, ``{gstin}``,
    #: ``{flag}`` and ``{file_type}`` are substituted by the client.
    path: str = ""

    @property
    def is_ledger(self) -> bool:
        return self.group == "ledger"


REPORT_REGISTRY: dict[str, ReportDef] = {
    "GSTR1": ReportDef(
        code="GSTR1",
        display="GSTR-1",
        host="return.gst.gov.in",
        flow=FLOW_OFFLINE,
        formats=(JSON, PDF, XLSX),
        requires_filing=True,
        parser="gstr1",
        preview_columns="gstr1",
        path="/returns/auth/api/offline/download/generate",
    ),
    "GSTR2A": ReportDef(
        code="GSTR2A",
        display="GSTR-2A",
        host="return.gst.gov.in",
        flow=FLOW_OFFLINE,
        formats=(JSON, XLSX, PDF),
        requires_filing=False,
        parser="gstr2a",
        preview_columns="gstr2a",
        path="/returns/auth/api/offline/download/generate",
    ),
    "GSTR2B": ReportDef(
        code="GSTR2B",
        display="GSTR-2B",
        host="gstr2b.gst.gov.in",
        flow=FLOW_DIRECT,
        formats=(JSON, XLSX, PDF),
        requires_filing=False,
        parser="gstr2b",
        preview_columns="gstr2b",
        path="/gstr2b/auth/api/gstr2b/getjson",
    ),
    "GSTR3B": ReportDef(
        code="GSTR3B",
        display="GSTR-3B",
        host="return.gst.gov.in",
        flow=FLOW_SUMMARY_PAIR,
        formats=(JSON, PDF, XLSX),
        requires_filing=True,
        parser="gstr3b",
        preview_columns="gstr3b",
        path="/returns/auth/api/gstr3b/summary",
    ),
    "CASH": ReportDef(
        code="CASH",
        display="Electronic Cash Ledger",
        host="payment.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX, PDF),
        parser="cash_ledger",
        preview_columns="ledger",
        confidence=CONF_OBSERVED,
        group="ledger",
        path="/payment/auth/api/cashdetls",
    ),
    "CREDIT": ReportDef(
        code="CREDIT",
        display="Electronic Credit Ledger",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX, PDF),
        parser="credit_ledger",
        preview_columns="ledger",
        confidence=CONF_OBSERVED,
        group="ledger",
        path="/returns/auth/api/itcdtls",
    ),
    "LIABILITY_I": ReportDef(
        code="LIABILITY_I",
        display="Electronic Liability Register — Part I",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX, PDF),
        parser="liability_ledger",
        preview_columns="ledger",
        confidence=CONF_UNKNOWN,
        group="ledger",
    ),
    "LIABILITY_II": ReportDef(
        code="LIABILITY_II",
        display="Electronic Liability Register — Part II",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX, PDF),
        parser="liability_ledger",
        preview_columns="ledger",
        confidence=CONF_UNKNOWN,
        group="ledger",
    ),
    "REVERSAL": ReportDef(
        code="REVERSAL",
        display="Electronic Credit Reversal and Re-claimed Statement",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX),
        parser="reversal",
        preview_columns="ledger",
        confidence=CONF_UNKNOWN,
        group="ledger",
    ),
    "RCM": ReportDef(
        code="RCM",
        display="RCM Liability/ITC Statement",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(JSON, XLSX, PDF),
        parser="rcm",
        preview_columns="ledger",
        confidence=CONF_UNKNOWN,
        group="ledger",
    ),
    "NEGATIVE_LIABILITY": ReportDef(
        code="NEGATIVE_LIABILITY",
        display="Negative Liability Statement",
        host="return.gst.gov.in",
        flow=FLOW_LEDGER,
        formats=(CSV, XLSX),
        parser="negative_liability",
        preview_columns="ledger",
        confidence=CONF_UNKNOWN,
        group="ledger",
    ),
}


def get_report(code: str) -> ReportDef:
    key = (code or "").strip().upper()
    if key not in REPORT_REGISTRY:
        raise KeyError(f"unknown GST report: {code!r}")
    return REPORT_REGISTRY[key]


def returns() -> list[ReportDef]:
    return [item for item in REPORT_REGISTRY.values() if not item.is_ledger]


def ledgers() -> list[ReportDef]:
    return [item for item in REPORT_REGISTRY.values() if item.is_ledger]
