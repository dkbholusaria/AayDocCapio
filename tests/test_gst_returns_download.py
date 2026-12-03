"""Portal client pure-helper tests (F-51, synthetic only)."""

from __future__ import annotations

from datetime import date

from automation.gst.returns import (
    _generation_state,
    entry_status,
    filing_status,
    ledger_url,
    period_kind,
)


def test_generation_state_ready_pending_failed():
    ready = {"status": 1, "data": {"status": 0, "url": ["https://files/x.zip"]}}
    assert _generation_state(ready)[0] == "ready"
    assert _generation_state(ready)[1] == ["https://files/x.zip"]

    pending = {"status": 1, "data": {"status": 1, "msg": "Generating"}}
    state, urls, message = _generation_state(pending)
    assert state == "pending" and urls == [] and "Generating" in message

    failed = {"status": 0, "error": {"message": "Not filed"}}
    state, _, message = _generation_state(failed)
    assert state == "failed" and message == "Not filed"


def test_filing_status_reads_the_users_returns():
    payload = {"data": {"user": [
        {"returns": [{"return_ty": "GSTR1", "status": "FIL", "arn": "AA1"},
                     {"return_ty": "GSTR3B", "status": "NF"}]},
        {"returns": [{"return_ty": "GSTR1", "status": "NF"}]},
    ]}}
    assert filing_status(payload, "GSTR1") == "FIL"
    assert filing_status(payload, "GSTR3B") == "NF"
    assert filing_status(payload, "GSTR9") == ""


def test_entry_status_keeps_statements_ready():
    assert entry_status("NF", requires_filing=False) == "READY"
    assert entry_status("FIL", requires_filing=True) == "FIL"
    assert entry_status("", requires_filing=True) == "READY"


def test_period_kind_distinguishes_the_annual_march():
    # 03/2027 is the annual FY 2026-27 period while April 2027 is future.
    assert period_kind("032027", today=date(2026, 12, 2)) == "year"
    # 03/2026 is the March monthly return, already in the past.
    assert period_kind("032026", today=date(2026, 12, 2)) == "month"
    assert period_kind("102026", today=date(2026, 12, 2)) == "month"


def test_ledger_urls_use_the_portal_date_and_period_formats():
    client = {"gstin": "00AAAAA0000A0Z0"}
    start, end = date(2026, 4, 1), date(2026, 12, 2)
    assert "cashdetls" in ledger_url("CASH", start, end, client)
    assert "fdate=01/04/2026" in ledger_url("CASH", start, end, client)
    assert "tdate=02/12/2026" in ledger_url("CASH", start, end, client)
    assert "itcdtls" in ledger_url("CREDIT", start, end, client)
    assert "getRevRclmDetls" in ledger_url("REVERSAL", start, end, client)
    assert "getRcmDetls" in ledger_url("RCM", start, end, client)
    liability = ledger_url("LIABILITY_I", start, end, client)
    assert "retdtl" in liability and "fdate=042026" in liability
    assert "to_dt=122026" in liability
    assert "gstin=00AAAAA0000A0Z0" in liability
