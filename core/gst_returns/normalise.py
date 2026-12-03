"""Portal response normalisers: returns and ledgers.

Everything here is pure: take a parsed portal JSON (or CSV rows) and return
normalised records, summaries, counts or transactions. No Playwright, no Qt.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Iterable

from core.gst_returns.model import (
    STATUS_NO_RECORDS,
    STATUS_OK,
    LedgerBalance,
    LedgerTxn,
    money,
    txn_uid,
)

HEADS = ("igst", "cgst", "sgst", "cess")
MINOR_HEADS = ("tx", "intr", "pen", "fee", "oth", "tot")

_DATE_ALIASES = ("dt", "dpt_dt", "tran_date", "date", "trandate", "txn_dt")
_REF_ALIASES = ("ref_no", "refNo", "ref", "reference_no", "reference")
_DESC_ALIASES = ("desc", "description", "narration")
_PERIOD_ALIASES = ("ret_period", "retperiod", "period", "tax_period")
_TYPE_ALIASES = ("tr_typ", "tr_type", "type", "dr_cr")


def _first(row: dict, aliases: Iterable[str], default: Any = "") -> Any:
    lower = {str(key).lower(): value for key, value in (row or {}).items()}
    for alias in aliases:
        if alias.lower() in lower and lower[alias.lower()] not in (None, ""):
            return lower[alias.lower()]
    return default


def _to_float(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _head_values(row: dict, head: str) -> dict:
    """Read one tax head from a ledger row in either portal shape.

    Shapes seen in portal responses:

    * nested: ``igst: {tx, intr, pen, fee, oth, tot}``
    * flat:   ``igstTaxAmt``, ``igstIntrAmt``, ``igstPenAmt``, ``igstFeeAmt``,
      ``igstOthAmt``, ``igstTotAmt``
    """
    lower = {str(key).lower(): value for key, value in (row or {}).items()}
    nested = lower.get(head)
    if isinstance(nested, dict):
        out = {minor: money(nested.get(minor)) for minor in MINOR_HEADS}
        if not nested.get("tot"):
            out["tot"] = money(sum(_to_float(nested.get(m)) for m in
                                   ("tx", "intr", "pen", "fee", "oth")))
        return out

    prefix = {"igst": "igst", "cgst": "cgst", "sgst": "sgst", "cess": "cess"}[head]
    # ``camt``/``samt``/``iamt``/``csamt`` are the item-level names used by the
    # return tables; ledger rows use the ``cgstTaxAmt`` family.
    item_level = {"igst": "iamt", "cgst": "camt", "sgst": "samt", "cess": "csamt"}[head]
    mapping = {
        "tx": (f"{prefix}taxamt", item_level),
        "intr": (f"{prefix}intramt",),
        "pen": (f"{prefix}penamt",),
        "fee": (f"{prefix}feeamt",),
        "oth": (f"{prefix}othamt",),
        "tot": (f"{prefix}totamt",),
    }
    out = {}
    for minor, keys in mapping.items():
        value = next((lower[key] for key in keys if key in lower), None)
        out[minor] = money(value)
    if not _to_float(out["tot"]):
        out["tot"] = money(sum(_to_float(out[m]) for m in
                               ("tx", "intr", "pen", "fee", "oth")))
    return out


def _balance_values(row: dict) -> dict:
    lower = {str(key).lower(): value for key, value in (row or {}).items()}
    out = {}
    for head in HEADS:
        nested = lower.get(f"{head}bal")
        if isinstance(nested, dict):
            out[head] = money(nested.get("tot") or nested.get("tx"))
        else:
            out[head] = money(lower.get(f"{head}taxbal",
                                        lower.get(f"{head}bal", 0)))
    return out


def normalise_ledger_rows(rows: Iterable[dict], *, ledger_code: str,
                          gstin: str) -> tuple[list[LedgerTxn], LedgerBalance]:
    """Turn portal ledger rows into transactions plus a closing balance.

    The portal closes a ledger with a ``Closing Balance`` row; that row is not
    emitted as a transaction.
    """
    txns: list[LedgerTxn] = []
    opening: dict = {}
    closing: dict = {}
    total_debit: dict = {head: 0.0 for head in HEADS}
    total_credit: dict = {head: 0.0 for head in HEADS}
    as_of = ""

    for seq, row in enumerate(rows or [], start=1):
        description = str(_first(row, _DESC_ALIASES, "")).strip()
        txn_date = str(_first(row, _DATE_ALIASES, "")).strip()
        balance = _balance_values(row)
        if description.lower().startswith("closing balance"):
            closing = balance
            as_of = txn_date or as_of
            continue
        if description.lower().startswith("opening balance"):
            opening = balance
            continue

        heads = {head: _head_values(row, head) for head in HEADS}
        tr_type = str(_first(row, _TYPE_ALIASES, "")).strip()
        for head in HEADS:
            amount = _to_float(heads[head].get("tot"))
            if tr_type.lower().startswith("cr"):
                total_credit[head] += amount
            else:
                total_debit[head] += amount

        txns.append(LedgerTxn(
            txn_uid=txn_uid(gstin, ledger_code, txn_date,
                            str(_first(row, _REF_ALIASES, "")), seq),
            ledger_code=ledger_code,
            gstin=gstin,
            txn_date=txn_date,
            description=description,
            ref_no=str(_first(row, _REF_ALIASES, "")),
            period=str(_first(row, _PERIOD_ALIASES, "")),
            tr_type=tr_type,
            heads=heads,
            balance=balance,
            total=money(sum(_to_float(heads[h].get("tot")) for h in HEADS)),
            running_balance=money(sum(_to_float(v) for v in balance.values())),
        ))

    if not closing and txns:
        closing = txns[-1].balance
        as_of = as_of or txns[-1].txn_date
    return txns, LedgerBalance(
        ledger_code=ledger_code,
        as_of=as_of,
        opening=opening or {head: "0.00" for head in HEADS},
        total_debit={head: money(v) for head, v in total_debit.items()},
        total_credit={head: money(v) for head, v in total_credit.items()},
        closing=closing or {head: "0.00" for head in HEADS},
        reported=bool(closing),
    )


def ledger_rows_from_payload(payload: Any) -> list[dict]:
    """Find the transaction rows in a ledger API response."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    data = payload.get("data", payload)
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for key in ("tr", "transactions", "rows", "data"):
            value = data.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def is_no_data(payload: Any) -> bool:
    """True when a portal response is an explicit no-data answer."""
    if not isinstance(payload, dict):
        return False
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    text = " ".join(str(value).lower() for value in (
        payload.get("error_cd", payload.get("error_cd", "")),
        error.get("message", ""), payload.get("message", ""),
        payload.get("msg", ""),
    ))
    data = payload.get("data")
    if isinstance(data, dict) and data.get("status") == 0:
        return True
    return "no record" in text or "no data" in text


# --------------------------------------------------------------------------
# GSTR-1
# --------------------------------------------------------------------------

_GSTR1_TABLES = ("b2b", "b2cl", "b2cs", "cdnr", "cdnur", "exp", "hsn", "doc_issue")


def _gstr1_root(payload: Any) -> dict:
    if isinstance(payload, list):
        return {"raw": payload}
    if not isinstance(payload, dict):
        return {}
    for key in ("data", "gstr1", "GSTR1"):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return payload


def normalise_gstr1(payload: Any) -> dict:
    root = _gstr1_root(payload)
    counts: dict[str, int] = {}
    for table in _GSTR1_TABLES:
        value = root.get(table) or root.get(table.upper().lower()) or []
        counts[table] = len(value) if isinstance(value, list) else 0
    taxable = igst = cgst = sgst = cess = 0.0
    for table in ("b2b", "b2cl", "b2cs", "cdnr", "cdnur", "exp"):
        for row in root.get(table) or []:
            if not isinstance(row, dict):
                continue
            taxable += _to_float(row.get("txval"))
            igst += _to_float(row.get("iamt"))
            cgst += _to_float(row.get("camt"))
            sgst += _to_float(row.get("samt"))
            cess += _to_float(row.get("csamt"))
    summary = {
        "taxable_value": money(taxable),
        "igst": money(igst),
        "cgst": money(cgst),
        "sgst": money(sgst),
        "cess": money(cess),
        "total_tax": money(igst + cgst + sgst + cess),
    }
    return {"summary": summary, "counts": counts}


# --------------------------------------------------------------------------
# GSTR-2A / GSTR-2B
# --------------------------------------------------------------------------

def normalise_gstr2a(payload: Any) -> dict:
    root = _gstr1_root(payload)
    counts = {
        "b2b": len(root.get("b2b") or []),
        "b2ba": len(root.get("b2ba") or []),
        "cdnr": len(root.get("cdnr") or []),
        "cdnra": len(root.get("cdnra") or []),
        "impg": len(root.get("impg") or []),
        "itc_entries": len(root.get("itcsumm") or root.get("itc") or []),
    }
    taxable = igst = cgst = sgst = cess = 0.0
    for table in ("b2b", "b2ba", "cdnr", "cdnra"):
        for row in root.get(table) or []:
            if not isinstance(row, dict):
                continue
            taxable += _to_float(row.get("txval"))
            igst += _to_float(row.get("iamt"))
            cgst += _to_float(row.get("camt"))
            sgst += _to_float(row.get("samt"))
            cess += _to_float(row.get("csamt"))
    return {"summary": {
        "taxable_value": money(taxable),
        "igst": money(igst),
        "cgst": money(cgst),
        "sgst": money(sgst),
        "cess": money(cess),
        "total_tax": money(igst + cgst + sgst + cess),
    }, "counts": counts}


def normalise_gstr2b(payload: Any) -> dict:
    """GSTR-2B returns ``itcsumm`` and invoice tables; counts come from ``fc``."""
    data = payload.get("data") if isinstance(payload, dict) else None
    root = data if isinstance(data, dict) else (payload or {})
    counts = {
        "b2b": len(root.get("b2b") or []),
        "cdnr": len(root.get("cdnr") or []),
        "isd": len(root.get("isd") or []),
        "impg": len(root.get("impg") or []),
        "doc_count": int(_to_float(root.get("fc"))),
    }
    itc = root.get("itcsumm") or {}
    available = itc.get("itcavl") if isinstance(itc, dict) else {}
    summary = {}
    if isinstance(available, dict):
        summary = {
            "itc_available_igst": money(available.get("iamt")),
            "itc_available_cgst": money(available.get("camt")),
            "itc_available_sgst": money(available.get("samt")),
            "itc_available_cess": money(available.get("csamt")),
        }
    return {"summary": summary, "counts": counts}


# --------------------------------------------------------------------------
# GSTR-3B
# --------------------------------------------------------------------------

_GSTR3B_OUTWARD = ("osup_det", "osup_zero", "osup_nil_exmp", "isup_rev",
                   "osup_nongst")


def combine_gstr3b(summary_payload: Any, taxpayable_payload: Any) -> dict:
    """Combine the summary response with the payable response.

    The portal calls the second endpoint ``taxpayble``. The combined object
    keeps ``data`` from the summary and adds ``taxpayble`` from the second
    response, which is how the portal's own offline JSON is shaped.
    """
    summary = summary_payload if isinstance(summary_payload, dict) else {}
    payable = taxpayable_payload if isinstance(taxpayable_payload, dict) else {}
    combined = dict(summary)
    data = combined.get("data")
    if isinstance(data, dict):
        data = dict(data)
        if payable.get("status") in (1, "1") and isinstance(payable.get("data"), dict):
            data["taxpayble"] = payable["data"]
        combined["data"] = data
    elif payable.get("data"):
        combined = {"data": {"summary": summary, "taxpayble": payable.get("data")}}
    return combined


def normalise_gstr3b(payload: Any, taxpayable_payload: Any | None = None) -> dict:
    combined = combine_gstr3b(payload, taxpayable_payload) if taxpayable_payload \
        else (payload if isinstance(payload, dict) else {})
    data = combined.get("data") if isinstance(combined, dict) else {}
    data = data if isinstance(data, dict) else {}
    return {"summary": _gstr3b_summary(data), "counts": {
        "outward_tables": sum(1 for key in _GSTR3B_OUTWARD if data.get(key)),
        "itc_tables": sum(1 for key in ("itc_elg", "itc_net", "itc_rev")
                          if data.get(key)),
        "has_payable": bool(data.get("taxpayble")),
    }}


def _gstr3b_summary(data: dict) -> dict:
    outward = data.get("osup_det") if isinstance(data.get("osup_det"), dict) else {}
    itc_elg = data.get("itc_elg") if isinstance(data.get("itc_elg"), dict) else {}
    itc_avail = itc_elg.get("itc_avl") or []
    first = itc_avail[0] if isinstance(itc_avail, list) and itc_avail else {}
    first = first if isinstance(first, dict) else {}
    payable = data.get("taxpayble") if isinstance(data.get("taxpayble"), dict) else {}
    return {
        "taxable_value": money(outward.get("txval")),
        "igst": money(outward.get("iamt")),
        "cgst": money(outward.get("camt")),
        "sgst": money(outward.get("samt")),
        "cess": money(outward.get("csamt")),
        "itc_igst": money(first.get("iamt")),
        "itc_cgst": money(first.get("camt")),
        "itc_sgst": money(first.get("samt")),
        "itc_cess": money(first.get("csamt")),
        "cash_paid": money((payable.get("pdcash") or [{}])[0].get("tot")
                           if isinstance(payable.get("pdcash"), list) else 0),
    }


# --------------------------------------------------------------------------
# Negative liability CSV
# --------------------------------------------------------------------------

def normalise_negative_liability_csv(text: str, *, gstin: str) -> tuple[list[LedgerTxn], LedgerBalance]:
    reader = csv.DictReader(io.StringIO(text or ""))
    rows = [dict(row) for row in reader]
    return normalise_ledger_rows(rows, ledger_code="NEGATIVE_LIABILITY",
                                 gstin=gstin)


def result_status(payload: Any, txns: list | None = None) -> str:
    if is_no_data(payload):
        return STATUS_NO_RECORDS
    if txns is not None and not txns:
        return STATUS_NO_RECORDS
    return STATUS_OK
