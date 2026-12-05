"""Shared helpers for GST reconciliation reports (F-137).

Everything here is pure: money arithmetic on the ``money()`` strings the
archive stores, document flattening that is aware of item-level amounts,
document-number matching and tolerance rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from core.gst_returns.model import money

HEADS = ("igst", "cgst", "sgst", "cess")
HEAD_LABELS = {"igst": "IGST", "cgst": "CGST", "sgst": "SGST", "cess": "Cess"}

#: Absolute tolerance in rupees below which two amounts are the same.
#: The portal rounds per document; strict equality produces false positives.
TOLERANCE = Decimal("1.00")

_HEAD_KEYS = {
    "igst": ("iamt",),
    "cgst": ("camt",),
    "sgst": ("samt",),
    "cess": ("csamt",),
}

_NOISE = re.compile(r"[^0-9A-Z]")


# --------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------

def dec(value) -> Decimal:
    """A Decimal from a portal value; blanks and junk read as zero."""
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def total(heads: dict) -> Decimal:
    return sum((dec(heads.get(head)) for head in HEADS), Decimal("0"))


def signed(value: Decimal) -> str:
    """A difference as a display string: ``0.00``, ``+1,234.00`` or ``-1,234.00``."""
    if abs(value) < Decimal("0.005"):
        return "0.00"
    text = f"{abs(value):,.2f}"
    return ("+" if value > 0 else "-") + text


def _group(whole: str) -> str:
    """Indian digit grouping: 2823600 → 28,23,600."""
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def amt(value) -> str:
    """A display amount with Indian grouping and two decimals."""
    number = dec(value)
    sign = "-" if number < 0 else ""
    whole, _, fraction = f"{abs(number):.2f}".partition(".")
    return f"{sign}{_group(whole)}.{fraction}"


def indian(value: Decimal) -> str:
    """An amount in Indian digit grouping, for headline numbers."""
    negative = value < 0
    return ("-" if negative else "") + _group(f"{abs(value):.0f}")


def within_tolerance(first: Decimal, second: Decimal,
                     tolerance: Decimal = TOLERANCE) -> bool:
    return abs(first - second) <= tolerance


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

@dataclass
class Document:
    """One invoice or note, item amounts already summed."""

    supplier: str = ""
    supplier_name: str = ""
    doc_type: str = "Invoice"          # Invoice | Credit Note | Debit Note
    number: str = ""
    date: str = ""
    value: Decimal = Decimal("0")
    pos: str = ""
    rchrg: str = ""
    heads: dict = field(default_factory=lambda: {head: Decimal("0") for head in HEADS})
    taxable: Decimal = Decimal("0")
    period_key: str = ""
    source: str = ""                   # GSTR2A | GSTR2B | GSTR1
    amended: bool = False
    row_count: int = 0

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.supplier.upper(), self.doc_type, normalise_number(self.number))

    @property
    def fallback_key(self) -> tuple[str, str, str]:
        return (self.supplier.upper(), self.date, str(self.value))

    @property
    def tax(self) -> Decimal:
        return total(self.heads)

    def describe(self) -> str:
        return normalise_number(self.number)


def normalise_number(value) -> str:
    """Upper-case, drop spaces, dashes, slashes and leading zeros."""
    text = _NOISE.sub("", str(value or "").upper())
    stripped = text.lstrip("0")
    return stripped or text


def normalise_date(value) -> str:
    """Portal dates are ``DD-MM-YYYY``; keep that form, blank for junk."""
    text = str(value or "").strip()
    for pattern in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y"):
        try:
            return datetime.strptime(text, pattern).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return text


def _root(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    for key in ("data", "gstr1", "GSTR1"):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return payload


def _first(item: dict, *keys):
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return value
    return ""


def _item_heads(invoice: dict) -> tuple[Decimal, dict, int]:
    """Sum one invoice's item amounts. Falls back to invoice-level amounts."""
    taxable = Decimal("0")
    heads = {head: Decimal("0") for head in HEADS}
    items = invoice.get("itms") if isinstance(invoice.get("itms"), list) else []
    current_rate = ""
    for entry in items:
        entry = entry if isinstance(entry, dict) else {}
        detail = entry.get("itm_det") if isinstance(entry.get("itm_det"), dict) else entry
        current_rate = _first(entry, "rt")
        taxable += dec(detail.get("txval"))
        for head in HEADS:
            heads[head] += sum(dec(detail.get(key)) for key in _HEAD_KEYS[head])
    if not items:
        taxable = dec(invoice.get("txval"))
        for head in HEADS:
            heads[head] = sum(dec(invoice.get(key)) for key in _HEAD_KEYS[head])
    return taxable, heads, {"items": len(items), "rate": current_rate}


def _note_type(number: str, invoice: dict) -> str:
    kind = str(_first(invoice, "inv_typ", "typ", "note_typ") or "").upper()
    prefix = normalise_number(number)[:1]
    if kind.startswith("C") or prefix == "C":
        return "Credit Note"
    if kind.startswith("D") or prefix == "D":
        return "Debit Note"
    return "Credit/Debit Note"


def documents(payload, *, source: str, period_key: str = "") -> list[Document]:
    """Flatten a GSTR-1, GSTR-2A or GSTR-2B payload to documents.

    B2B groups are read from ``b2b`` and their amendments from ``b2ba``;
    notes from ``cdn`` / ``cdnr`` and their amendments from ``cdnra``.
    Amendments are marked so the matcher can fold them into the original.
    """
    root = _root(payload)
    out: list[Document] = []

    def _group(groups, invoice_key: str, note: bool, amended: bool) -> None:
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            supplier = str(group.get("ctin") or group.get("gstin") or "")
            supplier_name = str(_first(group, "trdnm", "cfs", "lgl_nm") or "")
            for invoice in group.get(invoice_key) or []:
                if not isinstance(invoice, dict):
                    continue
                number = str(_first(invoice, "nt_num", "inum") or "")
                date = normalise_date(_first(invoice, "nt_dt", "idt", "dt", "oinum_dt"))
                taxable, heads, meta = _item_heads(invoice)
                if note:
                    doc_type = _note_type(number, invoice)
                    # A credit note reduces the inward supply; keep the sign the
                    # portal sent, but a C-prefixed note with positive amounts
                    # is flipped so the net effect is a reduction.
                    if doc_type == "Credit Note" and taxable > 0:
                        taxable = -taxable
                        heads = {head: -amount for head, amount in heads.items()}
                else:
                    doc_type = "Invoice"
                out.append(Document(
                    supplier=supplier,
                    supplier_name=supplier_name,
                    doc_type=doc_type,
                    number=number,
                    date=date,
                    value=dec(invoice.get("val")),
                    pos=str(invoice.get("pos") or ""),
                    rchrg=str(invoice.get("rchrg") or ""),
                    heads=heads,
                    taxable=taxable,
                    period_key=period_key,
                    source=source,
                    amended=amended,
                    row_count=int(meta.get("items") or 0),
                ))

    _group(root.get("b2b"), "inv", False, False)
    _group(root.get("b2ba"), "inv", False, True)
    for key in ("cdn", "cdnr"):
        _group(root.get(key), "nt", True, False)
    _group(root.get("cdnra"), "nt", True, True)
    return out


def fold_amendments(docs: list[Document]) -> list[Document]:
    """Merge amendments into their originals, keyed by supplier + number.

    An amendment that has no original is kept as a document of its own.
    """
    originals: dict[tuple, Document] = {}
    others: list[Document] = []
    for doc in docs:
        if doc.amended:
            continue
        key = doc.key
        if key in originals:
            base = originals[key]
            base.taxable += doc.taxable
            for head in HEADS:
                base.heads[head] += doc.heads[head]
            base.value += doc.value
        else:
            originals[key] = doc
    for doc in docs:
        if not doc.amended:
            continue
        key = doc.key
        if key in originals:
            base = originals[key]
            base.taxable = doc.taxable
            base.heads = dict(doc.heads)
            base.value = doc.value or base.value
            if doc.date:
                base.date = doc.date
            base.amended = True
        else:
            others.append(doc)
    return list(originals.values()) + others


# --------------------------------------------------------------------------
# GSTR-1 and GSTR-3B totals
# --------------------------------------------------------------------------

def gstr1_totals(payload) -> dict:
    """Outward totals from GSTR-1: taxable and heads over every supply table."""
    root = _root(payload)
    docs = documents(payload, source="GSTR1")
    taxable = sum((doc.taxable for doc in docs), Decimal("0"))
    heads = {head: sum((doc.heads[head] for doc in docs), Decimal("0"))
             for head in HEADS}
    b2cs_taxable = Decimal("0")
    b2cs_heads = {head: Decimal("0") for head in HEADS}
    for row in root.get("b2cs") or []:
        if not isinstance(row, dict):
            continue
        b2cs_taxable += dec(row.get("txval"))
        for head in HEADS:
            b2cs_heads[head] += sum(dec(row.get(key)) for key in _HEAD_KEYS[head])
    exp_taxable = Decimal("0")
    exp_heads = {head: Decimal("0") for head in HEADS}
    for row in root.get("exp") or []:
        if not isinstance(row, dict):
            continue
        exp_taxable += dec(row.get("txval"))
        for head in HEADS:
            exp_heads[head] += sum(dec(row.get(key)) for key in _HEAD_KEYS[head])
    for head in HEADS:
        heads[head] += b2cs_heads[head] + exp_heads[head]
    return {
        "taxable": taxable + b2cs_taxable + exp_taxable,
        "heads": heads,
        "documents": len(docs),
    }


def gstr3b_totals(payload) -> dict:
    """Outward and ITC totals from GSTR-3B, every head, every ITC type."""
    root = _root(payload)
    outward = root.get("osup_det") if isinstance(root.get("osup_det"), dict) else {}
    heads = {head: sum(dec(outward.get(key)) for key in _HEAD_KEYS[head])
             for head in HEADS}
    itc_heads = {head: Decimal("0") for head in HEADS}
    itc_by_type: dict[str, dict] = {}
    elg = root.get("itc_elg") if isinstance(root.get("itc_elg"), dict) else {}
    for entry in elg.get("itc_avl") or []:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("ty") or "OTHER")
        bucket = itc_by_type.setdefault(kind, {head: Decimal("0") for head in HEADS})
        for head in HEADS:
            amount = sum(dec(entry.get(key)) for key in _HEAD_KEYS[head])
            itc_heads[head] += amount
            bucket[head] += amount
    reversed_heads = {head: Decimal("0") for head in HEADS}
    rev = root.get("itc_rev") if isinstance(root.get("itc_rev"), dict) else {}
    for entry in rev.get("itc_rev_adj") or []:
        if isinstance(entry, dict):
            for head in HEADS:
                reversed_heads[head] += sum(dec(entry.get(key))
                                            for key in _HEAD_KEYS[head])
    return {
        "taxable": dec(outward.get("txval")),
        "heads": heads,
        "itc_heads": itc_heads,
        "itc_by_type": itc_by_type,
        "itc_reversed": reversed_heads,
    }


def gstr2_itc_totals(payload, *, source: str) -> dict:
    """ITC available in a GSTR-2A or GSTR-2B payload.

    The portal's own ``itcsumm.itcavl`` is used when present; otherwise the
    document amounts are summed, which keeps the report usable on a payload
    that carries invoices but no summary block.
    """
    root = _root(payload)
    summary = root.get("itcsumm") if isinstance(root.get("itcsumm"), dict) else {}
    available = summary.get("itcavl") if isinstance(summary.get("itcavl"), dict) else {}
    if available:
        return {head: sum(dec(available.get(key)) for key in _HEAD_KEYS[head])
                for head in HEADS}
    docs = fold_amendments(documents(payload, source=source))
    return {head: sum((doc.heads[head] for doc in docs), Decimal("0"))
            for head in HEADS}
