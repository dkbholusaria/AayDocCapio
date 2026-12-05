"""Report A — GSTR-3B vs GSTR-1 vs GSTR-2A/2B (F-137).

One row per month: outward supplies from GSTR-1 and GSTR-3B with their tax, and
inward credit from GSTR-2B against GSTR-3B. GSTR-3B is a summary, so every
comparison is at month × tax-head grain.
"""

from __future__ import annotations

from decimal import Decimal

from core.gst_returns.model import ReportTable
from core.gst_reports import common
from core.gst_reports.common import (HEADS, amt, dec, indian, signed, total,
                                      within_tolerance)
from core.gst_reports.model import Finding, Kpi, ReportResult

#: Up to this rupee gap a month is "minor"; above it the month needs a look.
MINOR_GAP = Decimal("100")

README = [
    ("1: Taxable / 1: Tax", "Value and tax declared as outward supply in GSTR-1.", "Section 37, CGST Act 2017"),
    ("3B: Taxable / 3B: Tax", "Value and tax declared in GSTR-3B table 3.1.", "Section 39, CGST Act 2017"),
    ("2B: ITC", "Input tax credit the portal shows as available in GSTR-2B.", "Rule 60(7), CGST Rules 2017"),
    ("3B: ITC", "Input tax credit claimed in GSTR-3B table 4.", "Section 16, CGST Act 2017"),
]


def _month_row(context, cell, payloads: dict) -> dict:
    key = cell.period_key
    p1 = payloads["GSTR1"].get(key)
    p3b = payloads["GSTR3B"].get(key)
    p2b = payloads["GSTR2B"].get(key)
    g1 = common.gstr1_totals(p1) if p1 is not None else None
    g3b = common.gstr3b_totals(p3b) if p3b is not None else None
    itc2b = common.gstr2_itc_totals(p2b, source="GSTR2B") if p2b is not None else None
    lacks = cell.is_gap or g3b is None

    one_taxable = g1["taxable"] if g1 else Decimal("0")
    one_tax = total(g1["heads"]) if g1 else Decimal("0")
    three_taxable = g3b["taxable"] if g3b else Decimal("0")
    three_tax = total(g3b["heads"]) if g3b else Decimal("0")
    itc_2b = total(itc2b) if itc2b else Decimal("0")
    itc_3b = total(g3b["itc_heads"]) if g3b else Decimal("0")
    gap_tax = three_tax - one_tax
    gap_itc = itc_3b - itc_2b

    if lacks:
        state, tone = "Not included", "grey"
    elif within_tolerance(gap_tax, Decimal("0")) and within_tolerance(gap_itc, Decimal("0")):
        state, tone = "OK", "ok"
    elif abs(gap_tax) <= MINOR_GAP and abs(gap_itc) <= MINOR_GAP:
        state, tone = "Minor", "warn"
    else:
        state, tone = "Check", "err"

    def shown(value):
        return "—" if lacks else value

    return {
        "Month": cell.label,
        "1: Taxable": shown(amt(one_taxable)),
        "1: Tax": shown(amt(one_tax)),
        "3B: Taxable": shown(amt(three_taxable)),
        "3B: Tax": shown(amt(three_tax)),
        "Δ Tax": shown(signed(gap_tax)),
        "2B: ITC": shown(amt(itc_2b)),
        "3B: ITC": shown(amt(itc_3b)),
        "Δ ITC": shown(signed(gap_itc)),
        "State": state,
        "_tone": tone,
        "_gap_tax": gap_tax,
        "_gap_itc": gap_itc,
        "_key": key,
        "_g1": g1, "_g3b": g3b, "_itc2b": itc2b,
    }


def build(context, spec) -> ReportResult:
    coverage = context.coverage(spec.needs)
    payloads = {code: dict(context.payloads(code)) for code in spec.needs}
    rows = [_month_row(context, cell, payloads) for cell in coverage]
    included = [row for row in rows if row["_tone"] != "grey"]

    totals = {
        "Month": f"Total ({len(included)} months)",
        "1: Taxable": amt(sum((row["_g1"]["taxable"] for row in included if row["_g1"]), Decimal("0"))),
        "1: Tax": amt(sum((total(row["_g1"]["heads"]) for row in included if row["_g1"]), Decimal("0"))),
        "3B: Taxable": amt(sum((row["_g3b"]["taxable"] for row in included if row["_g3b"]), Decimal("0"))),
        "3B: Tax": amt(sum((total(row["_g3b"]["heads"]) for row in included if row["_g3b"]), Decimal("0"))),
        "Δ Tax": signed(sum((row["_gap_tax"] for row in included), Decimal("0"))),
        "2B: ITC": amt(sum((total(row["_itc2b"]) for row in included if row["_itc2b"]), Decimal("0"))),
        "3B: ITC": amt(sum((total(row["_g3b"]["itc_heads"]) for row in included if row["_g3b"]), Decimal("0"))),
        "Δ ITC": signed(sum((row["_gap_itc"] for row in included), Decimal("0"))),
        "State": "",
        "_tone": "",
    }

    summary_rows = [{key: value for key, value in row.items() if not key.startswith("_")}
                    for row in rows] + [totals]
    sections = [ReportTable(
        name="Summary",
        headers=["Month", "1: Taxable", "1: Tax", "3B: Taxable", "3B: Tax",
                 "Δ Tax", "2B: ITC", "3B: ITC", "Δ ITC", "State"],
        rows=summary_rows)]

    sections.append(_tax_head_table(context, spec, coverage))

    gaps = [cell for cell in coverage if cell.is_gap]
    findings = _findings(rows, gaps, context)
    kpis = _kpis(included, gaps, coverage)

    subtitle = (f"{len(included)} of {len(coverage)} months compared"
                + (f" · {len(gaps)} missing" if gaps else " · coverage complete"))
    return ReportResult(
        code=spec.code, title=spec.title, sections=sections, kpis=kpis,
        findings=findings, coverage=coverage, subtitle=subtitle,
        complete=not gaps, readme=README,
    )


def _tax_head_table(context, spec, coverage) -> ReportTable:
    rows = []
    for cell in coverage:
        if cell.is_gap:
            continue
        key = cell.period_key
        g1 = common.gstr1_totals(context.payload("GSTR1", key))
        g3b = common.gstr3b_totals(context.payload("GSTR3B", key))
        itc2b = common.gstr2_itc_totals(context.payload("GSTR2B", key), source="GSTR2B")
        row = {"Month": cell.label}
        for head in HEADS:
            label = common.HEAD_LABELS[head]
            row[f"1: {label}"] = amt(dec(g1["heads"].get(head)))
            row[f"3B: {label}"] = amt(dec(g3b["heads"].get(head)))
            row[f"Δ {label}"] = signed(dec(g3b["heads"].get(head)) - dec(g1["heads"].get(head)))
            row[f"2B ITC {label}"] = amt(dec(itc2b.get(head)))
            row[f"3B ITC {label}"] = amt(dec(g3b["itc_heads"].get(head)))
            row[f"Δ ITC {label}"] = signed(dec(g3b["itc_heads"].get(head)) - dec(itc2b.get(head)))
        rows.append(row)
    headers = ["Month"]
    for head in HEADS:
        label = common.HEAD_LABELS[head]
        headers += [f"1: {label}", f"3B: {label}", f"Δ {label}",
                    f"2B ITC {label}", f"3B ITC {label}", f"Δ ITC {label}"]
    return ReportTable(name="Tax heads", headers=headers, rows=rows)


def _findings(rows, gaps, context) -> list[Finding]:
    out: list[Finding] = []
    gaps_now = [cell.label for cell in gaps]
    if gaps_now:
        out.append(Finding(
            text=("Not included: " + ", ".join(gaps_now) +
                  ". Download the missing months to make the year complete."),
            tone="warning"))
    for row in rows:
        if row["_tone"] == "grey":
            continue
        key = row["_key"]
        if abs(row["_gap_tax"]) > MINOR_GAP:
            side = "higher" if row["_gap_tax"] > 0 else "lower"
            out.append(Finding(
                text=(f"{row['Month']}: GSTR-3B output tax is ₹{indian(abs(row['_gap_tax']))} "
                      f"{side} than GSTR-1."),
                tone="error", period_key=key))
        if abs(row["_gap_itc"]) > MINOR_GAP:
            side = "higher" if row["_gap_itc"] > 0 else "lower"
            hint = (" — credit claimed without a matching 2B invoice"
                    if row["_gap_itc"] > 0 else " — credit still available to claim")
            out.append(Finding(
                text=(f"{row['Month']}: GSTR-3B ITC is ₹{indian(abs(row['_gap_itc']))} "
                      f"{side} than GSTR-2B{hint}."),
                tone="warning", period_key=key))
    if not out:
        out.append(Finding(text="No material difference in any month included.",
                           tone="success"))
    return out




def _kpis(included, gaps, coverage) -> list[Kpi]:
    worst_tax = max(included, key=lambda row: abs(row["_gap_tax"]), default=None)
    worst_itc = max(included, key=lambda row: abs(row["_gap_itc"]), default=None)
    net_tax = sum((row["_gap_tax"] for row in included), Decimal("0"))
    net_itc = sum((row["_gap_itc"] for row in included), Decimal("0"))
    return [
        Kpi("Output tax gap, year",
            "₹" + indian(abs(net_tax)) if net_tax else "₹0",
            (f"{worst_tax['Month']} largest" if worst_tax and abs(worst_tax["_gap_tax"]) > MINOR_GAP
             else "within tolerance"),
            "bad" if abs(net_tax) > MINOR_GAP else "good"),
        Kpi("ITC gap, year",
            "₹" + indian(abs(net_itc)) if net_itc else "₹0",
            (f"{worst_itc['Month']} largest" if worst_itc and abs(worst_itc["_gap_itc"]) > MINOR_GAP
             else "within tolerance"),
            "bad" if net_itc > MINOR_GAP else "good"),
        Kpi("Months included", f"{len(included)} / {len(coverage)}",
            "coverage complete" if not gaps else f"{len(gaps)} missing", "neutral"),
        Kpi("Months with a check",
            str(sum(1 for row in included if row["_tone"] in {"err", "warn"})),
            "months needing an explanation", "warn" if any(
                row["_tone"] == "err" for row in included) else "neutral"),
    ]
