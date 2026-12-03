"""Turn portal return JSON into flat tables for the viewer and Excel writer."""

from __future__ import annotations

from typing import Any, Iterable

from core.gst_returns.model import ReportTable, money


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _num(value) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _row(**kwargs) -> dict:
    return {key: value for key, value in kwargs.items()}


def _table(name: str, rows: list[dict], headers: list[str] | None = None) -> ReportTable:
    if headers is None:
        headers = []
        for row in rows:
            for key in row:
                if key not in headers:
                    headers.append(key)
    return ReportTable(name=name, headers=headers, rows=rows)


def _invoice_rows(groups: Iterable[dict], *, supplier_key: str = "ctin",
                  invoice_key: str = "inv", note: bool = False) -> list[dict]:
    rows: list[dict] = []
    for group in groups:
        group = _dict(group)
        supplier = group.get(supplier_key, "")
        for invoice in _list(group.get(invoice_key)):
            invoice = _dict(invoice)
            number_key = "nt_num" if note else "inum"
            date_key = "nt_dt" if note else "idt"
            kind = "Credit/Debit Note" if note else invoice.get("inv_typ", "")
            base = _row(
                **{"Supplier GSTIN": supplier,
                   "Document No": invoice.get(number_key, ""),
                   "Document Date": invoice.get(date_key, ""),
                   "Document Value": money(invoice.get("val")),
                   "Document Type": kind,
                   "Place of Supply": invoice.get("pos", ""),
                   "Reverse Charge": invoice.get("rchrg", ""),
                   "IRN": invoice.get("irn", "")}
            )
            items = _list(invoice.get("itms"))
            if not items:
                rows.append(base)
                continue
            for item in items:
                item = _dict(item)
                detail = _dict(item.get("itm_det"))
                row = dict(base)
                row.update({
                    "Item No": item.get("num", ""),
                    "Rate": detail.get("rt", ""),
                    "Taxable Value": money(detail.get("txval")),
                    "IGST": money(detail.get("iamt")),
                    "CGST": money(detail.get("camt")),
                    "SGST": money(detail.get("samt")),
                    "Cess": money(detail.get("csamt")),
                })
                rows.append(row)
    return rows


def _b2cs_rows(groups: Iterable[dict]) -> list[dict]:
    rows = []
    for group in groups:
        group = _dict(group)
        rows.append({
            "Type": group.get("typ", ""),
            "Place of Supply": group.get("pos", ""),
            "Supply Type": group.get("sply_ty", ""),
            "Rate": group.get("rt", ""),
            "Taxable Value": money(group.get("txval")),
            "IGST": money(group.get("iamt")),
            "CGST": money(group.get("camt")),
            "SGST": money(group.get("samt")),
            "Cess": money(group.get("csamt")),
        })
    return rows


def _hsn_rows(root: dict) -> list[dict]:
    hsn = _dict(root.get("hsn"))
    rows = []
    for key, kind in (("hsn_b2b", "B2B"), ("hsn_b2c", "B2C")):
        for item in _list(hsn.get(key)):
            item = _dict(item)
            rows.append({
                "Type": kind,
                "HSN/SAC": item.get("hsn_sc", ""),
                "Description": item.get("desc", item.get("user_desc", "")),
                "UQC": item.get("uqc", ""),
                "Quantity": item.get("qty", item.get("num", "")),
                "Rate": item.get("rt", ""),
                "Taxable Value": money(item.get("txval")),
                "IGST": money(item.get("iamt")),
                "CGST": money(item.get("camt")),
                "SGST": money(item.get("samt")),
                "Cess": money(item.get("csamt")),
                "Value": money(item.get("val")),
            })
    return rows


def _doc_rows(root: dict) -> list[dict]:
    rows = []
    for block in _list(_dict(root.get("doc_issue")).get("doc_det")):
        block = _dict(block)
        for doc in _list(block.get("docs")):
            doc = _dict(doc)
            rows.append({
                "Nature of Document": block.get("doc_num", ""),
                "Sr. No. From": doc.get("from", ""),
                "Sr. No. To": doc.get("to", ""),
                "Total Number": doc.get("totnum", ""),
                "Cancelled": doc.get("cancel", ""),
                "Net Issued": doc.get("net_issue", ""),
            })
    return rows


def _summary_table(rows: list[dict], name: str = "Summary") -> ReportTable:
    return _table(name, rows)


def _gstr1_root(payload: Any) -> dict:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return _dict(payload)


def gstr1_tables(payload: Any) -> list[ReportTable]:
    root = _gstr1_root(payload)
    b2b = _invoice_rows(_list(root.get("b2b")))
    b2cl = _invoice_rows(_list(root.get("b2cl")))
    b2cs = _b2cs_rows(_list(root.get("b2cs")))
    cdnr = _invoice_rows(_list(root.get("cdnr")), invoice_key="nt", note=True)
    hsn = _hsn_rows(root)
    docs = _doc_rows(root)
    summary = _suite_summary(b2b + b2cl + b2cs + cdnr)
    return [table for table in (
        _table("Summary", summary),
        _table("B2B", b2b),
        _table("B2CL", b2cl),
        _table("B2CS", b2cs),
        _table("CDNR", cdnr),
        _table("HSN", hsn),
        _table("Documents", docs),
    ) if table.rows]


def _suite_summary(rows: list[dict], name: str = "Summary") -> list[dict]:
    if not rows:
        return []
    return [{
        "Table": name,
        "Rows": len(rows),
        "Taxable Value": money(sum(_num(row.get("Taxable Value")) for row in rows)),
        "IGST": money(sum(_num(row.get("IGST")) for row in rows)),
        "CGST": money(sum(_num(row.get("CGST")) for row in rows)),
        "SGST": money(sum(_num(row.get("SGST")) for row in rows)),
        "Cess": money(sum(_num(row.get("Cess")) for row in rows)),
    }]


def gstr2a_tables(payload: Any) -> list[ReportTable]:
    root = _gstr1_root(payload)
    b2b = _invoice_rows(_list(root.get("b2b")))
    b2ba = _invoice_rows(_list(root.get("b2ba")))
    cdn = _invoice_rows(_list(root.get("cdn")), invoice_key="nt", note=True)
    cdnra = _invoice_rows(_list(root.get("cdnra")), invoice_key="nt", note=True)
    impg = _table_rows(root.get("impg"), "Import of Goods")
    isd = _table_rows(root.get("isd"), "ISD Credits")
    summary = _suite_summary(b2b + b2ba + cdn + cdnra)
    return [table for table in (
        _table("Summary", summary),
        _table("B2B", b2b),
        _table("B2B Amendments", b2ba),
        _table("Credit/Debit Notes", cdn),
        _table("CDN Amendments", cdnra),
        _table("Import of Goods", impg),
        _table("ISD Credits", isd),
    ) if table.rows]


def _table_rows(value, name: str) -> list[dict]:
    if isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        items = []
    rows = []
    for item in items:
        item = _dict(item)
        rows.append({_pretty(key): (money(val) if _is_amount(key) else val)
                     for key, val in item.items() if not isinstance(val, (dict, list))})
    return rows


def _pretty(key: str) -> str:
    return key.replace("_", " ").title()


def _is_amount(key: str) -> bool:
    return key.lower() in {"txval", "iamt", "camt", "samt", "csamt", "val",
                           "igst", "cgst", "sgst", "cess", "tot"}


def gstr2b_tables(payload: Any) -> list[ReportTable]:
    root = _gstr1_root(payload)
    b2b = _invoice_rows(_list(root.get("b2b")))
    cdn = _invoice_rows(_list(root.get("cdn")), invoice_key="nt", note=True)
    impg = _table_rows(root.get("impg"), "Import of Goods")
    summary = []
    itc = _dict(root.get("itcsumm"))
    available = _dict(itc.get("itcavl"))
    if available:
        summary.append({
            "Head": "ITC Available",
            "IGST": money(available.get("iamt")),
            "CGST": money(available.get("camt")),
            "SGST": money(available.get("samt")),
            "Cess": money(available.get("csamt")),
        })
    return [table for table in (
        _table("Summary", summary),
        _table("B2B", b2b),
        _table("Credit/Debit Notes", cdn),
        _table("Import of Goods", impg),
    ) if table.rows]


def gstr3b_tables(payload: Any) -> list[ReportTable]:
    root = _gstr1_root(payload)
    tables: list[ReportTable] = []

    outward = _dict(root.get("osup_det"))
    if outward:
        tables.append(_table("3.1 Outward Supplies", [{
            "Taxable Value": money(outward.get("txval")),
            "IGST": money(outward.get("iamt")),
            "CGST": money(outward.get("camt")),
            "SGST": money(outward.get("samt")),
            "Cess": money(outward.get("csamt")),
        }]))

    inter = _dict(root.get("inter_sup"))
    if inter:
        rows = []
        for entry in _list(inter.get("unreg_details")):
            entry = _dict(entry)
            rows.append({"Place of Supply": entry.get("pos", ""),
                         "Taxable Value": money(entry.get("txval")),
                         "IGST": money(entry.get("iamt"))})
        if rows:
            tables.append(_table("3.2 Inter-State Supplies", rows))

    itc = _dict(root.get("itc_elg"))
    rows = []
    for entry in _list(itc.get("itc_avl")):
        entry = _dict(entry)
        rows.append({"ITC Type": entry.get("ty", ""),
                     "IGST": money(entry.get("iamt")),
                     "CGST": money(entry.get("camt")),
                     "SGST": money(entry.get("samt")),
                     "Cess": money(entry.get("csamt"))})
    if rows:
        tables.append(_table("4 Eligible ITC", rows))

    inward = _dict(root.get("inward_sup"))
    if inward:
        tables.append(_table("5 Exempt/Nil/Non-GST", [{
            "IGST": money(inward.get("iamt")),
            "CGST": money(inward.get("camt")),
            "SGST": money(inward.get("samt")),
            "Cess": money(inward.get("csamt")),
        }]))

    payable = _dict(root.get("taxpayble"))
    if payable:
        rows = []
        for entry in _list(payable.get("pdcash")):
            entry = _dict(entry)
            rows.append({"Paid Through": "Cash", "IGST": money(entry.get("iamt")),
                         "CGST": money(entry.get("camt")),
                         "SGST": money(entry.get("samt")),
                         "Cess": money(entry.get("csamt")),
                         "Total": money(entry.get("tot"))})
        for entry in _list(payable.get("pditc")):
            entry = _dict(entry)
            rows.append({"Paid Through": "ITC", "IGST": money(entry.get("iamt")),
                         "CGST": money(entry.get("camt")),
                         "SGST": money(entry.get("samt")),
                         "Cess": money(entry.get("csamt")),
                         "Total": money(entry.get("tot"))})
        if rows:
            tables.append(_table("6 Payment of Tax", rows))
    return tables or [_table("Summary", [])]


def tables_for(report_code: str, payload: Any) -> list[ReportTable]:
    code = (report_code or "").upper()
    if code == "GSTR1":
        return gstr1_tables(payload)
    if code == "GSTR2A":
        return gstr2a_tables(payload)
    if code == "GSTR2B":
        return gstr2b_tables(payload)
    if code == "GSTR3B":
        return gstr3b_tables(payload)
    return [_table("Data", _table_rows(payload, "Data"))]
