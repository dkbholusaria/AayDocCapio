"""Flat tables for GST ledgers, used by the viewer and the Excel writer."""

from __future__ import annotations

from typing import Any

from core.gst_returns.model import ReportTable
from core.gst_returns.normalise import (
    normalise_ledger_rows,
    normalise_negative_liability_csv,
)

HEADS = ("IGST", "CGST", "SGST", "Cess")


def _head_value(values: dict, name: str) -> str:
    return str((values or {}).get(name.lower(), "0.00"))


def ledger_tables(payload: Any, ledger_code: str, *, gstin: str = "") -> list[ReportTable]:
    """Turn one ledger response into Summary, Transactions and Closing tables."""
    code = (ledger_code or "").upper()
    if isinstance(payload, str) and code == "NEGATIVE_LIABILITY":
        txns, balance = normalise_negative_liability_csv(payload, gstin=gstin)
    elif isinstance(payload, str):
        txns, balance = [], None
    else:
        from core.gst_returns.normalise import ledger_rows_from_payload
        rows = ledger_rows_from_payload(payload)
        txns, balance = normalise_ledger_rows(rows, ledger_code=code, gstin=gstin)

    tables: list[ReportTable] = []

    summary_rows = []
    if balance is not None:
        for head in HEADS:
            summary_rows.append({
                "Head": head,
                "Opening": _head_value(balance.opening, head),
                "Debit": _head_value(balance.total_debit, head),
                "Credit": _head_value(balance.total_credit, head),
                "Closing": _head_value(balance.closing, head),
            })
    tables.append(ReportTable(
        name="Summary",
        headers=["Head", "Opening", "Debit", "Credit", "Closing"],
        rows=summary_rows))

    txn_rows = []
    for txn in txns:
        heads = txn.heads or {}
        txn_rows.append({
            "Date": txn.txn_date,
            "Description": txn.description,
            "Reference": txn.ref_no,
            "Period": txn.period,
            "Type": txn.tr_type,
            "IGST": (heads.get("igst") or {}).get("tot", "0.00"),
            "CGST": (heads.get("cgst") or {}).get("tot", "0.00"),
            "SGST": (heads.get("sgst") or {}).get("tot", "0.00"),
            "Cess": (heads.get("cess") or {}).get("tot", "0.00"),
            "Total": txn.total,
            "Balance IGST": (txn.balance or {}).get("igst", "0.00"),
            "Balance CGST": (txn.balance or {}).get("cgst", "0.00"),
            "Balance SGST": (txn.balance or {}).get("sgst", "0.00"),
            "Balance Cess": (txn.balance or {}).get("cess", "0.00"),
        })
    if txn_rows:
        tables.append(ReportTable(name="Transactions",
                                  headers=list(txn_rows[0]), rows=txn_rows))

    closing_rows = []
    if balance is not None:
        for head in HEADS:
            closing_rows.append({
                "Head": head,
                "Closing Balance": _head_value(balance.closing, head),
                "As Of": balance.as_of or "",
            })
    if closing_rows:
        tables.append(ReportTable(
            name="Closing Balance",
            headers=["Head", "Closing Balance", "As Of"],
            rows=closing_rows))

    return tables
