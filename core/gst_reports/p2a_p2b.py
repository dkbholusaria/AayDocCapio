"""Report B — GSTR-2A vs GSTR-2B, where the difference is (F-137).

Both statements are read at document grain and matched on supplier GSTIN +
document type + normalised document number. A document that does not match in
the same month is searched in every other month's 2B before it is called
"only in 2A", because a supplier filing late moves an invoice to a later
statement rather than out of it.

Buckets:

* Matched        — in both, values agree within ₹1
* Amount differs — in both, taxable value or tax differs
* Moved month    — 2A in month M, 2B in a different month
* Only in 2A     — no 2B document anywhere in the year
* Only in 2B     — no 2A document anywhere in the year
* Number differs — same supplier, date and value, different number
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from core.gst_returns.model import ReportTable
from core.gst_reports import common
from core.gst_reports.common import HEADS, Document, amt, indian, signed, total
from core.gst_reports.model import Finding, Kpi, ReportResult

BUCKETS = ("Matched", "Amount differs", "Moved month", "Number differs",
           "Only in 2A", "Only in 2B")

BUCKET_TONE = {
    "Matched": "ok",
    "Amount differs": "warn",
    "Moved month": "info",
    "Number differs": "info",
    "Only in 2A": "err",
    "Only in 2B": "info",
}

README = [
    ("Supplier GSTIN", "GSTIN of the seller on the document.", "Section 37, CGST Act 2017"),
    ("Doc type / Doc no / Doc date", "The invoice or note as recorded by the supplier.",
     "Rule 46, CGST Rules 2017"),
    ("2A taxable / 2A tax", "Amounts in the live inward statement for the month.", "Section 38, CGST Act 2017"),
    ("2B taxable / 2B tax", "Amounts in the frozen monthly inward statement.", "Rule 60(7), CGST Rules 2017"),
    ("In 2B month", "Which month's 2B carries the document, if any.", "—"),
    ("Bucket", "Matched, Amount differs, Moved month, Number differs, Only in 2A or Only in 2B.", "—"),
    ("Difference", "2B minus 2A for matched documents; the tax at stake for unmatched ones.", "—"),
]


def _index(docs: list[Document]) -> dict[tuple, Document]:
    out: dict[tuple, Document] = {}
    for doc in docs:
        out.setdefault(doc.key, doc)
    return out


def _fallback_index(docs: list[Document]) -> dict[tuple, Document]:
    out: dict[tuple, Document] = {}
    for doc in docs:
        out.setdefault(doc.fallback_key, doc)
    return out


def _months_of_b2b(context) -> list[tuple[str, Document]]:
    """Every 2B document in the year with the month it belongs to.

    The search spans the whole financial year even when the user picked a single
    month, so an invoice that arrived in a later 2B is not called missing.
    """
    out = []
    for period_key in context.fy_months:
        payload = context.payload("GSTR2B", period_key)
        if payload is None:
            continue
        docs = common.fold_amendments(common.documents(payload, source="GSTR2B",
                                                       period_key=period_key))
        for doc in docs:
            doc.period_key = period_key
            out.append((period_key, doc))
    return out


def build(context, spec) -> ReportResult:
    coverage = context.coverage(spec.needs)

    two_b = _months_of_b2b(context)
    two_b_by_key: dict[tuple, list[tuple[str, Document]]] = defaultdict(list)
    for period_key, doc in two_b:
        two_b_by_key[doc.key].append((period_key, doc))
    two_b_fallback = {}
    for period_key, doc in two_b:
        two_b_fallback.setdefault(doc.fallback_key, (period_key, doc))

    two_a_docs: list[Document] = []
    for period_key in context.fy_months:
        payload = context.payload("GSTR2A", period_key)
        if payload is None:
            continue
        for doc in common.fold_amendments(common.documents(
                payload, source="GSTR2A", period_key=period_key)):
            doc.period_key = period_key
            two_a_docs.append(doc)

    matched_2b_keys: set[tuple] = set()
    detail: list[dict] = []
    bucket_docs: dict[str, list[Document]] = defaultdict(list)

    for doc_a in two_a_docs:
        candidates = two_b_by_key.get(doc_a.key) or []
        if candidates:
            period_b, doc_b = candidates[0]
            matched_2b_keys.add(doc_b.key)
            same_amounts = (common.within_tolerance(doc_a.taxable, doc_b.taxable)
                            and all(common.within_tolerance(doc_a.heads[h], doc_b.heads[h])
                                    for h in HEADS))
            if doc_a.period_key != period_b:
                bucket = "Moved month"
            elif same_amounts:
                bucket = "Matched"
            else:
                bucket = "Amount differs"
            detail.append(_detail_row(doc_a, doc_b, bucket,
                                      in_2b_month=context.label(period_b),
                                      difference=doc_b.taxable - doc_a.taxable))
            bucket_docs[bucket].append(doc_a)
            continue

        near = two_b_fallback.get(doc_a.fallback_key)
        if near is not None and near[1].key not in matched_2b_keys:
            period_b, doc_b = near
            matched_2b_keys.add(doc_b.key)
            detail.append(_detail_row(doc_a, doc_b, "Number differs",
                                      in_2b_month=context.label(period_b),
                                      difference=Decimal("0"),
                                      note=f"2B number {doc_b.number}"))
            bucket_docs["Number differs"].append(doc_a)
            continue

        detail.append(_detail_row(doc_a, None, "Only in 2A",
                                  in_2b_month="—",
                                  difference=doc_a.taxable))
        bucket_docs["Only in 2A"].append(doc_a)

    for period_key, doc_b in two_b:
        if doc_b.key in matched_2b_keys:
            continue
        detail.append(_detail_row(None, doc_b, "Only in 2B",
                                  in_2b_month=context.label(period_key),
                                  difference=-doc_b.taxable))
        bucket_docs["Only in 2B"].append(doc_b)

    order = {name: index for index, name in enumerate(BUCKETS)}
    detail.sort(key=lambda row: (order.get(row["_bucket"], 9), row["Supplier GSTIN"],
                                 row["Doc no"]))

    overview = _overview_table(context, bucket_docs)
    detail_table = _detail_table(detail)
    supplier = _supplier_table(detail)
    month_table = _month_table(context, detail)

    sections = [overview, detail_table, supplier, month_table]
    gaps = [cell for cell in coverage if cell.is_gap]
    findings = _findings(bucket_docs, detail, gaps, context)
    kpis = [
        Kpi("Documents compared", str(len(two_a_docs)),
            f"{len(two_b)} in 2B for the year", "neutral"),
        Kpi("Only in 2A", str(len(bucket_docs["Only in 2A"])),
            "₹" + indian(sum((d.taxable for d in bucket_docs["Only in 2A"]), Decimal("0"))),
            "bad" if bucket_docs["Only in 2A"] else "good"),
        Kpi("Moved to a later 2B", str(len(bucket_docs["Moved month"])),
            "not a discrepancy", "neutral"),
        Kpi("Amount differs", str(len(bucket_docs["Amount differs"])),
            "documents to check", "warn" if bucket_docs["Amount differs"] else "good"),
    ]

    subtitle = (f"{len(two_a_docs)} documents in 2A, {len(two_b)} in 2B · "
                f"{len(detail)} rows"
                + (f" · {len(gaps)} months missing" if gaps else ""))
    return ReportResult(
        code=spec.code, title=spec.title, sections=sections, kpis=kpis,
        findings=findings, coverage=coverage, subtitle=subtitle,
        complete=not gaps, readme=README,
    )


def _detail_row(doc_a, doc_b, bucket, *, in_2b_month, difference,
                note="") -> dict:
    doc = doc_a or doc_b
    return {
        "Supplier GSTIN": doc.supplier,
        "Doc type": doc.doc_type,
        "Doc no": (doc_a or doc_b).number,
        "Doc date": doc.date,
        "2A taxable": amt(doc_a.taxable) if doc_a else "—",
        "2A tax": amt(total(doc_a.heads)) if doc_a else "—",
        "2B taxable": amt(doc_b.taxable) if doc_b else "—",
        "2B tax": amt(total(doc_b.heads)) if doc_b else "—",
        "In 2B month": in_2b_month,
        "Bucket": bucket,
        "Difference": signed(difference),
        "2A month": doc_a.period_key if doc_a else "—",
        "Note": note,
        "_bucket": bucket,
        "_amount": doc.taxable,
    }


def _overview_table(context, bucket_docs) -> ReportTable:
    rows = []
    for bucket in BUCKETS:
        docs = bucket_docs.get(bucket, [])
        rows.append({
            "Bucket": bucket,
            "Documents": str(len(docs)),
            "Taxable value": amt(sum((d.taxable for d in docs), Decimal("0"))),
            "Tax": amt(sum((total(d.heads) for d in docs), Decimal("0"))),
        })
    return ReportTable(name="Summary", headers=["Bucket", "Documents",
                                                 "Taxable value", "Tax"], rows=rows)


def _detail_table(detail) -> ReportTable:
    headers = ["Supplier GSTIN", "Doc type", "Doc no", "Doc date", "2A taxable",
               "2A tax", "2B taxable", "2B tax", "In 2B month", "Bucket",
               "Difference", "2A month", "Note"]
    rows = [{key: value for key, value in row.items() if not key.startswith("_")}
            for row in detail]
    return ReportTable(name="Difference detail", headers=headers, rows=rows)


def _supplier_table(detail) -> ReportTable:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in detail:
        if row["_bucket"] in {"Matched", "Moved month"}:
            continue
        grouped[row["Supplier GSTIN"]].append(row)
    rows = []
    for supplier, items in sorted(grouped.items(),
                                  key=lambda pair: (-len(pair[1]), pair[0])):
        rows.append({
            "Supplier GSTIN": supplier,
            "Documents": str(len(items)),
            "Taxable value": amt(sum((item["_amount"] for item in items),
                                       Decimal("0"))),
            "Buckets": ", ".join(sorted({item["Bucket"] for item in items})),
        })
    return ReportTable(name="By supplier", headers=["Supplier GSTIN", "Documents",
                                                     "Taxable value", "Buckets"],
                       rows=rows)


def _month_table(context, detail) -> ReportTable:
    grouped: dict[str, dict] = defaultdict(lambda: {bucket: 0 for bucket in BUCKETS})
    for row in detail:
        grouped[row["2A month"]][row["_bucket"]] += 1
    rows = []
    for period_key in context.months:
        counts = grouped.get(period_key)
        if not counts:
            continue
        row = {"Month": context.label(period_key)}
        row.update({bucket: str(counts.get(bucket, 0)) for bucket in BUCKETS})
        rows.append(row)
    return ReportTable(name="By month", headers=["Month", *BUCKETS], rows=rows)


def _findings(bucket_docs, detail, gaps, context) -> list[Finding]:
    out: list[Finding] = []
    if gaps:
        out.append(Finding(
            text=("Not included: " + ", ".join(cell.label for cell in gaps) +
                  ". A document can look missing when its month's 2B is not "
                  "downloaded."), tone="warning"))
    moved = bucket_docs.get("Moved month", [])
    if moved:
        sample = moved[0]
        out.append(Finding(
            text=(f"{len(moved)} document(s) appear in 2A in one month and in a "
                  f"later month's 2B, for example {sample.number} from "
                  f"{sample.supplier}. These are late filings, not errors."),
            tone="info"))
    only_2a = bucket_docs.get("Only in 2A", [])
    if only_2a:
        tax = sum((total(doc.heads) for doc in only_2a), Decimal("0"))
        out.append(Finding(
            text=(f"{len(only_2a)} document(s) are in 2A but in no month's 2B "
                  f"(tax ₹{indian(tax)}). Credit for these cannot be taken until "
                  f"the supplier files."), tone="error"))
    differs = bucket_docs.get("Amount differs", [])
    if differs:
        out.append(Finding(
            text=(f"{len(differs)} document(s) are in both statements with a "
                  f"different amount or tax."), tone="warning"))
    only_2b = bucket_docs.get("Only in 2B", [])
    if only_2b:
        out.append(Finding(
            text=(f"{len(only_2b)} document(s) are in 2B but not in 2A — usually "
                  f"a supplier who filed late or a statement refreshed after 2A "
                  f"was pulled."), tone="info"))
    if not out:
        out.append(Finding(text="2A and 2B agree on every document in the year.",
                           tone="success"))
    return out
