"""Normaliser tests for GSTR returns and ledgers (synthetic fixtures only)."""

from __future__ import annotations

import pytest

from core.gst_returns.model import STATUS_NO_RECORDS, STATUS_OK
from core.gst_returns.normalise import (
    combine_gstr3b,
    is_no_data,
    ledger_rows_from_payload,
    normalise_gstr1,
    normalise_gstr2a,
    normalise_gstr2b,
    normalise_gstr3b,
    normalise_ledger_rows,
    normalise_negative_liability_csv,
    result_status,
)

GSTIN = "00AAAAA0000A0Z0"


def test_gstr1_counts_and_totals():
    payload = {"data": {
        "b2b": [{"ctin": "11BBBBB1111B1Z1", "txval": "1000", "iamt": "180"},
                {"ctin": "11BBBBB1111B1Z1", "txval": "500", "camt": "45"}],
        "b2cl": [{"txval": "250", "samt": "12.5"}],
        "hsn": [{"hsn_sc": "9997"}],
        "doc_issue": [{"doc_num": 1}],
    }}
    result = normalise_gstr1(payload)
    assert result["counts"]["b2b"] == 2
    assert result["counts"]["b2cl"] == 1
    assert result["counts"]["hsn"] == 1
    assert result["summary"]["taxable_value"] == "1750.00"
    assert result["summary"]["igst"] == "180.00"
    assert result["summary"]["total_tax"] == "237.50"


def test_gstr1_empty_is_zero_not_error():
    result = normalise_gstr1({"data": {}})
    assert result["summary"]["total_tax"] == "0.00"
    assert all(count == 0 for count in result["counts"].values())


def test_gstr2a_counts_include_amendments():
    payload = {"b2b": [{"txval": "100", "iamt": "18"}],
               "b2ba": [{"txval": "50"}],
               "cdnra": [{"txval": "10"}]}
    result = normalise_gstr2a(payload)
    assert result["counts"]["b2b"] == 1
    assert result["counts"]["b2ba"] == 1
    assert result["counts"]["cdnra"] == 1
    assert result["summary"]["taxable_value"] == "160.00"


def test_gstr2b_itc_summary_and_file_count():
    payload = {"data": {
        "fc": 2,
        "itcsumm": {"itcavl": {"iamt": "90", "camt": "45", "samt": "45"}},
        "b2b": [{"inum": "A-1"}],
    }}
    result = normalise_gstr2b(payload)
    assert result["counts"]["doc_count"] == 2
    assert result["counts"]["b2b"] == 1
    assert result["summary"]["itc_available_igst"] == "90.00"


def test_gstr3b_pair_combines_under_taxpayble():
    summary = {"status": 1, "data": {"osup_det": {"txval": "1000", "iamt": "180"}}}
    payable = {"status": 1, "data": {"pdcash": [{"tot": "100"}]}}
    combined = combine_gstr3b(summary, payable)
    assert combined["data"]["taxpayble"]["pdcash"][0]["tot"] == "100"
    assert combined["data"]["osup_det"]["iamt"] == "180"

    normalised = normalise_gstr3b(combined)
    assert normalised["summary"]["taxable_value"] == "1000.00"
    assert normalised["summary"]["igst"] == "180.00"
    assert normalised["summary"]["cash_paid"] == "100.00"
    assert normalised["counts"]["has_payable"]


def test_gstr3b_without_payable_still_reads_summary():
    normalised = normalise_gstr3b({"data": {"osup_det": {"txval": "10"}}})
    assert normalised["summary"]["taxable_value"] == "10.00"
    assert normalised["counts"]["has_payable"] is False


def _cash_nested():
    return {"data": {"tr": [
        {"dpt_dt": "01/04/2024", "desc": "Opening Balance",
         "igstbal": {"tot": "0"}, "cgstbal": {"tot": "100"}},
        {"dpt_dt": "05/04/2024", "desc": "Payment", "ref_no": "REF1",
         "tr_typ": "Cr", "igstTaxAmt": "50", "tot_rng_bal": "150"},
        {"dpt_dt": "10/04/2024", "desc": "Set-off", "ref_no": "REF2",
         "tr_typ": "Dr", "igst": {"tx": "20", "intr": "1", "tot": "21"},
         "igstbal": {"tot": "129"}},
        {"dpt_dt": "31/03/2025", "desc": "Closing Balance",
         "igstbal": {"tot": "129"}, "cgstbal": {"tot": "100"}},
    ]}}


def test_cash_ledger_nested_and_flat_aliases():
    rows = ledger_rows_from_payload(_cash_nested())
    txns, balance = normalise_ledger_rows(rows, ledger_code="CASH", gstin=GSTIN)
    assert len(txns) == 2
    assert txns[0].ref_no == "REF1"
    assert txns[0].heads["igst"]["tx"] == "50.00"
    assert txns[1].heads["igst"]["tot"] == "21.00"
    assert balance.reported
    assert balance.closing["igst"] == "129.00"
    assert balance.closing["cgst"] == "100.00"
    assert balance.total_credit["igst"] == "50.00"
    assert balance.total_debit["igst"] == "21.00"


def test_cash_row_key_aliases_are_accepted():
    rows = [{"dt": "01/04/2024", "description": "Payment", "refNo": "R9",
             "type": "Cr", "cgstTaxAmt": "10"}]
    txns, _ = normalise_ledger_rows(rows, ledger_code="CASH", gstin=GSTIN)
    assert txns[0].txn_date == "01/04/2024"
    assert txns[0].ref_no == "R9"
    assert txns[0].tr_type == "Cr"


def test_transaction_ids_are_stable_and_distinct():
    rows = [{"dt": "01/04/2024", "desc": "A", "ref": "R1"},
            {"dt": "01/04/2024", "desc": "A", "ref": "R1"}]
    first, _ = normalise_ledger_rows(rows, ledger_code="CASH", gstin=GSTIN)
    second, _ = normalise_ledger_rows(rows, ledger_code="CASH", gstin=GSTIN)
    assert [t.txn_uid for t in first] == [t.txn_uid for t in second]
    assert first[0].txn_uid != first[1].txn_uid


def test_ledger_rows_from_various_payload_shapes():
    assert ledger_rows_from_payload({"data": [{"a": 1}]}) == [{"a": 1}]
    assert ledger_rows_from_payload([{"a": 1}]) == [{"a": 1}]
    assert ledger_rows_from_payload({"data": {"tr": [{"a": 1}]}}) == [{"a": 1}]
    assert ledger_rows_from_payload({"data": {"tr": []}}) == []
    assert ledger_rows_from_payload(None) == []


@pytest.mark.parametrize("payload", [
    {"error_cd": "RET11416", "error": {"message": "No records found"}},
    {"data": {"status": 0}},
    {"msg": "No data available"},
])
def test_no_data_detection(payload):
    assert is_no_data(payload)
    assert result_status(payload) == STATUS_NO_RECORDS


def test_empty_rows_are_no_records_not_success():
    txns, balance = normalise_ledger_rows([], ledger_code="CREDIT", gstin=GSTIN)
    assert txns == []
    assert balance.reported is False
    assert result_status({"data": {"tr": []}}, txns) == STATUS_NO_RECORDS
    assert result_status({"data": {"tr": [{"desc": "x"}]}}) == STATUS_OK


def test_negative_liability_csv_rows():
    text = ("dt,desc,ref_no,tr_typ,igstTaxAmt\n"
            "01/04/2024,Negative liability carried,REF1,Dr,100\n"
            "01/05/2024,Adjusted,REF2,Cr,40\n")
    txns, balance = normalise_negative_liability_csv(text, gstin=GSTIN)
    assert len(txns) == 2
    assert txns[0].heads["igst"]["tx"] == "100.00"
    assert balance.total_debit["igst"] == "100.00"
    assert balance.total_credit["igst"] == "40.00"
