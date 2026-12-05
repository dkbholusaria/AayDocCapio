"""Synthetic GST return payloads for reconciliation tests (F-137).

Every identifier is a placeholder. The payloads follow the portal shapes the
app already reads (``b2b`` → ``inv`` → ``itms[].itm_det`` for statements,
``osup_det``/``itc_elg`` for GSTR-3B, ``itcsumm.itcavl`` for GSTR-2B).
"""

from __future__ import annotations

import json
import os

from core.gst_returns.store import attach_file, report_path, upsert_return
from core.gst_returns.model import Provenance, ReturnRecord, report_uid

FY = "2025-26"
MONTHS = ("042025", "052025", "062025", "072025", "082025", "092025",
          "102025", "112025", "122025", "012026", "022026", "032026")
GSTIN = "00AAAAA0000A0Z0"
SUPPLIER_A = "11BBBBB1111B1Z1"
SUPPLIER_B = "22CCCCC2222C2Z2"


def b2b_group(ctin: str, invoices) -> dict:
    return {"ctin": ctin, "inv": invoices}


def invoice(number: str, date: str, *, taxable="1000", igst="180",
            cgst="0", sgst="0", cess="0", value=None, pos="11") -> dict:
    value = value or str(float(taxable) + float(igst) + float(cgst) +
                         float(sgst) + float(cess))
    return {
        "inum": number, "idt": date, "val": value, "pos": pos, "rchrg": "N",
        "itms": [{"num": 1, "itm_det": {
            "rt": 18, "txval": taxable, "iamt": igst, "camt": cgst,
            "samt": sgst, "csamt": cess}}],
    }


def gstr1_payload(*, taxable="1000", igst="180", b2cs="0") -> dict:
    payload = {"b2b": [b2b_group(SUPPLIER_A, [invoice("INV-1", "01-04-2025",
                                                       taxable=taxable, igst=igst)])]}
    if b2cs and b2cs != "0":
        payload["b2cs"] = [{"typ": "OE", "pos": "11", "rt": 18,
                            "txval": b2cs, "camt": "0", "samt": "0"}]
    return payload


def gstr3b_payload(*, taxable="1000", igst="180",
                   itc_igst="90", itc_cgst="0", itc_sgst="0") -> dict:
    return {"data": {
        "osup_det": {"txval": taxable, "iamt": igst, "camt": "0",
                     "samt": "0", "csamt": "0"},
        "itc_elg": {"itc_avl": [{"ty": "OTH", "iamt": itc_igst,
                                 "camt": itc_cgst, "samt": itc_sgst,
                                 "csamt": "0"}]},
        "taxpayble": {"pdcash": [{"iamt": igst, "tot": igst}]},
    }}


def gstr2b_payload(*, itc_igst="90", invoices=None) -> dict:
    return {"data": {
        "fc": 1,
        "itcsumm": {"itcavl": {"iamt": itc_igst, "camt": "0",
                               "samt": "0", "csamt": "0"}},
        "b2b": invoices or [],
    }}


def gstr2a_payload(*, itc_igst="90", invoices=None) -> dict:
    payload = {"b2b": invoices or []}
    if itc_igst is not None:
        payload["itcsumm"] = {"itcavl": {"iamt": itc_igst, "camt": "0",
                                         "samt": "0", "csamt": "0"}}
    return payload


def write_record(client_dir: str, code: str, period: str, payload: dict,
                 *, fy: str = FY, gstin: str = GSTIN, status: str = "ok") -> ReturnRecord:
    path = report_path(client_dir, fy, code, gstin, period, ext="json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    record = ReturnRecord(
        report_uid=report_uid(os.path.basename(client_dir), gstin, code, period),
        client_key=os.path.basename(client_dir), gstin=gstin, fy_key=fy,
        period_key=period, report_code=code, status=status,
        provenance=Provenance(host="return.gst.gov.in"),
    )
    # A no-data / not-filed answer carries no file, exactly as the fetcher
    # stores it: a resolved month with nothing to read.
    if status == "ok":
        attach_file(client_dir, record.files, path, format="json")
    else:
        os.unlink(path)
    upsert_return(client_dir, record)
    return record


def write_month(client_dir: str, period: str, *, code: str, payload: dict,
                status: str = "ok", **kwargs) -> ReturnRecord:
    return write_record(client_dir, code, period, payload, status=status, **kwargs)


def seed_complete_year(client_dir: str, *, skip: tuple[str, ...] = ()) -> None:
    """A full year where everything agrees, minus the months in ``skip``."""
    for period in MONTHS:
        if period in skip:
            continue
        write_record(client_dir, "GSTR1", period, gstr1_payload())
        write_record(client_dir, "GSTR3B", period, gstr3b_payload())
        write_record(client_dir, "GSTR2B", period, gstr2b_payload())
        write_record(client_dir, "GSTR2A", period, gstr2a_payload())
