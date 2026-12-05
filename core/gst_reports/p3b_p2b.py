"""Report C — GSTR-3B vs GSTR-2B, ITC claimed vs available (F-137).

GSTR-2B says how much credit is available; GSTR-3B says how much was claimed.
Both are summary figures at month × tax-head grain, so the comparison is exact
per head and month, with a year-to-date line on top.
"""

from __future__ import annotations

from decimal import Decimal

from core.gst_returns.model import ReportTable
from core.gst_reports import common
from core.gst_reports.common import (HEADS, amt, dec, indian, signed, total,
                                      within_tolerance)
from core.gst_reports.model import Finding, Kpi, ReportResult

#: A gap above this rupee figure in a month is worth explaining.
MATERIAL_GAP = Decimal("100")

README = [
    ("2B has", "Credit the portal shows as available for the month, from GSTR-2B table 4.",
     "Rule 60(7), CGST Rules 2017"),
    ("3B claimed", "Credit taken in GSTR-3B table 4(A).", "Section 16, CGST Act 2017"),
    ("3B reversed", "Credit reversed in GSTR-3B table 4(B).", "Rule 37 and 42/43, CGST Rules 2017"),
    ("Net claimed", "3B claimed minus 3B reversed.", "—"),
    ("Excess / (Short)", "Net claimed minus 2B available. A positive figure is credit "
                         "for which input tax was taken beyond the statement.",
     "Section 50(3), CGST Act 2017 (interest)"),
    ("YTD", "Running year-to-date total of Excess / (Short).", "—"),
]


def build(context, spec) -> ReportResult:
    coverage = context.coverage(spec.needs)

    rows = []
    ytd = Decimal("0")
    for cell in coverage:
        key = cell.period_key
        two_b = context.payload("GSTR2B", key)
        three_b = context.payload("GSTR3B", key)
        has_data = two_b is not None or three_b is not None
        itc_2b = (common.gstr2_itc_totals(two_b, source="GSTR2B")
                  if two_b is not None else {head: Decimal("0") for head in HEADS})
        g3b = (common.gstr3b_totals(three_b) if three_b is not None else None)
        claimed = g3b["itc_heads"] if g3b else {head: Decimal("0") for head in HEADS}
        reversed_ = g3b["itc_reversed"] if g3b else {head: Decimal("0") for head in HEADS}
        net = {head: claimed[head] - reversed_[head] for head in HEADS}
        gap = total(net) - total(itc_2b)
        gap_heads = {head: net[head] - itc_2b[head] for head in HEADS}
        if cell.is_gap or not has_data:
            state = "Not included"
        else:
            ytd += gap
            state = "OK" if within_tolerance(gap, Decimal("0")) else (
                "Small gap" if abs(gap) <= MATERIAL_GAP else
                ("Excess" if gap > 0 else "Short"))
        row = {
            "Month": cell.label,
            "2B: IGST": amt(itc_2b["igst"]),
            "2B: CGST": amt(itc_2b["cgst"]),
            "2B: SGST": amt(itc_2b["sgst"]),
            "2B: Cess": amt(itc_2b["cess"]),
            "2B: Total": amt(total(itc_2b)),
            "3B: Claimed": amt(total(claimed)),
            "3B: Reversed": amt(total(reversed_)),
            "Net claimed": amt(total(net)),
            "Excess / (Short)": signed(gap),
            "YTD": signed(ytd),
            "State": state,
            "_itc2b": itc_2b, "_net": net, "_claimed": claimed, "_reversed": reversed_,
            "_gap": gap, "_gap_heads": gap_heads, "_has": has_data and not cell.is_gap,
        }
        rows.append(row)

    totals = {
        "Month": "Total",
        "2B: IGST": amt(sum((r["_itc2b"]["igst"] for r in rows if r["_has"]), Decimal("0"))),
        "2B: CGST": amt(sum((r["_itc2b"]["cgst"] for r in rows if r["_has"]), Decimal("0"))),
        "2B: SGST": amt(sum((r["_itc2b"]["sgst"] for r in rows if r["_has"]), Decimal("0"))),
        "2B: Cess": amt(sum((r["_itc2b"]["cess"] for r in rows if r["_has"]), Decimal("0"))),
        "2B: Total": amt(sum((total(r["_itc2b"]) for r in rows if r["_has"]), Decimal("0"))),
        "3B: Claimed": amt(sum((total(r["_claimed"]) for r in rows if r["_has"]), Decimal("0"))),
        "3B: Reversed": amt(sum((total(r["_reversed"]) for r in rows if r["_has"]), Decimal("0"))),
        "Net claimed": amt(sum((total(r["_net"]) for r in rows if r["_has"]), Decimal("0"))),
        "Excess / (Short)": signed(sum((r["_gap"] for r in rows if r["_has"]), Decimal("0"))),
        "YTD": signed(sum((r["_gap"] for r in rows if r["_has"]), Decimal("0"))),
        "State": "",
    }

    summary_rows = [{k: v for k, v in row.items() if not k.startswith("_")}
                    for row in rows] + [totals]
    heads_table = _head_table(rows)
    types_table = _itc_type_table(context, coverage)

    sections = [
        ReportTable(name="Summary",
                    headers=["Month", "2B: IGST", "2B: CGST", "2B: SGST", "2B: Cess",
                             "2B: Total", "3B: Claimed", "3B: Reversed", "Net claimed",
                             "Excess / (Short)", "YTD", "State"],
                    rows=summary_rows),
        heads_table,
        types_table,
    ]

    gaps = [cell for cell in coverage if cell.is_gap]
    findings = _findings(rows, gaps)
    included = [row for row in rows if row["_has"]]
    worst = max(included, key=lambda r: abs(r["_gap"]), default=None)
    net_year = sum((row["_gap"] for row in included), Decimal("0"))
    excess_months = [row for row in included if row["_gap"] > MATERIAL_GAP]
    kpis = [
        Kpi("ITC in 2B, year",
            "₹" + indian(sum((total(r["_itc2b"]) for r in included), Decimal("0"))),
            "available credit", "neutral"),
        Kpi("Net claimed in 3B",
            "₹" + indian(sum((total(r["_net"]) for r in included), Decimal("0"))),
            "after reversals", "neutral"),
        Kpi("Excess claim, year",
            "₹" + indian(net_year) if net_year > 0 else "₹0",
            f"{len(excess_months)} month(s) over" if excess_months else "no excess",
            "bad" if net_year > MATERIAL_GAP else "good"),
        Kpi("Largest month",
            f"{worst['Month']}: ₹{indian(abs(worst['_gap']))}" if worst and abs(worst["_gap"]) > MATERIAL_GAP
            else "Within tolerance",
            "excess or short claim", "warn" if worst and abs(worst["_gap"]) > MATERIAL_GAP else "good"),
    ]

    subtitle = (f"{len(included)} of {len(coverage)} months compared"
                + (f" · {len(gaps)} missing" if gaps else " · coverage complete"))
    return ReportResult(
        code=spec.code, title=spec.title, sections=sections, kpis=kpis,
        findings=findings, coverage=coverage, subtitle=subtitle,
        complete=not gaps, readme=README,
    )


def _head_table(rows) -> ReportTable:
    out = []
    for row in rows:
        if not row["_has"]:
            continue
        record = {"Month": row["Month"]}
        for head in HEADS:
            label = common.HEAD_LABELS[head]
            record[f"2B {label}"] = amt(dec(row["_itc2b"][head]))
            record[f"3B {label}"] = amt(dec(row["_net"][head]))
            record[f"Δ {label}"] = signed(row["_gap_heads"][head])
        out.append(record)
    headers = ["Month"]
    for head in HEADS:
        label = common.HEAD_LABELS[head]
        headers += [f"2B {label}", f"3B {label}", f"Δ {label}"]
    return ReportTable(name="Tax heads", headers=headers, rows=out)


def _itc_type_table(context, coverage) -> ReportTable:
    """GSTR-3B ITC by type, as a second check on the summary block."""
    grouped: dict[str, dict] = {}
    for cell in coverage:
        if cell.is_gap:
            continue
        payload = context.payload("GSTR3B", cell.period_key)
        if payload is None:
            continue
        totals = common.gstr3b_totals(payload)
        for kind, heads in totals["itc_by_type"].items():
            bucket = grouped.setdefault(kind, {head: Decimal("0") for head in HEADS})
            for head in HEADS:
                bucket[head] += heads[head]
    rows = []
    for kind, heads in sorted(grouped.items()):
        rows.append({
            "ITC type": kind,
            "IGST": amt(heads["igst"]),
            "CGST": amt(heads["cgst"]),
            "SGST": amt(heads["sgst"]),
            "Cess": amt(heads["cess"]),
            "Total": amt(total(heads)),
        })
    return ReportTable(name="ITC by type", headers=["ITC type", "IGST", "CGST",
                                                     "SGST", "Cess", "Total"], rows=rows)


def _findings(rows, gaps) -> list[Finding]:
    out: list[Finding] = []
    if gaps:
        out.append(Finding(text=("Not included: " + ", ".join(c.label for c in gaps) +
                                 ". Download the missing months to complete the year."),
                           tone="warning"))
    for row in rows:
        if not row["_has"] or abs(row["_gap"]) <= MATERIAL_GAP:
            continue
        if row["_gap"] > 0:
            out.append(Finding(
                text=(f"{row['Month']}: ITC claimed is ₹{indian(row['_gap'])} more than "
                      f"GSTR-2B allows — interest may apply on this excess."),
                tone="error"))
        else:
            out.append(Finding(
                text=(f"{row['Month']}: ITC claimed is ₹{indian(abs(row['_gap']))} less "
                      f"than GSTR-2B — credit is still available."),
                tone="warning"))
    if not out:
        out.append(Finding(text="ITC claimed matches GSTR-2B in every month included.",
                           tone="success"))
    return out
