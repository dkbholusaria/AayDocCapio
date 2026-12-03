"""GST returns and ledgers — shared model, registry, storage and query.

Pure Python. No Qt and no Playwright, so the desktop UI, the portal client and
the future drafting flow can all read the same records.
"""

from core.gst_returns.model import (  # noqa: F401
    FiscalYear,
    Period,
    LedgerBalance,
    LedgerTxn,
    LedgerWindow,
    Provenance,
    ReturnRecord,
    SourceFile,
    ReportTable,
    file_id,
    iter_periods,
    ledger_windows,
    money,
    report_uid,
    txn_uid,
)
from core.gst_returns.registry import (  # noqa: F401
    REPORT_REGISTRY,
    ReportDef,
    get_report,
    ledgers,
    returns,
)

__all__ = [
    "FiscalYear",
    "Period",
    "LedgerBalance",
    "LedgerTxn",
    "LedgerWindow",
    "Provenance",
    "ReturnRecord",
    "SourceFile",
    "ReportTable",
    "REPORT_REGISTRY",
    "ReportDef",
    "file_id",
    "get_report",
    "iter_periods",
    "ledgers",
    "ledger_windows",
    "money",
    "report_uid",
    "returns",
    "txn_uid",
]
