"""Ledger fetch-flow tests with a fake portal session (synthetic only)."""

from __future__ import annotations

import asyncio
import os
from datetime import date

import pytest

import automation.gst.returns as returns
from automation.gst.returns import download_ledger
from core.gst_returns.store import find_returns


GSTIN = "00AAAAA0000A0Z0"
CLIENT = {"gstin": GSTIN, "name": "Sample Client"}


class StubSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.messages = []

    async def get_json(self, url, timeout_ms=0):
        self.calls.append(url)
        return {"status": 200, "body": self.payload}

    async def open_cash_ledger(self):
        return True

    async def open_negative_liability(self):
        return True

    async def open_returns(self):
        return True

    def log(self, message):
        self.messages.append(str(message))


CASH = {"data": {"tr": [
    {"dpt_dt": "01/04/2026", "desc": "Payment", "ref_no": "REF1",
     "tr_typ": "Cr", "igstTaxAmt": "50"},
    {"dpt_dt": "30/04/2026", "desc": "Closing Balance",
     "igstbal": {"tot": "50"}},
]}}


def _run(stub, tmp_path, code="CASH"):
    return asyncio.run(download_ledger(
        stub, str(tmp_path), CLIENT, code, date(2026, 4, 1), date(2026, 4, 30)))


def test_cash_ledger_saves_json_workbook_and_record(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession(CASH)
    outcomes = _run(stub, tmp_path)
    assert outcomes[0]["status"] == "ok"
    assert outcomes[0]["rows"] == 2
    assert any("cashdetls" in url and "fdate=01/04/2026" in url
               for url in stub.calls)
    records = find_returns(str(tmp_path), report_code="CASH")
    assert len(records) == 1
    formats = {item.format for item in records[0].files}
    assert formats == {"json", "xlsx"}
    for item in records[0].files:
        assert os.path.isfile(os.path.join(str(tmp_path), item.rel_path))


def test_empty_ledger_window_is_not_a_failure(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession({"data": {"tr": []}})
    outcomes = _run(stub, tmp_path, code="CREDIT")
    assert outcomes[0]["status"] == "not_applicable"
    assert find_returns(str(tmp_path), report_code="CREDIT") == []


def test_negative_liability_uses_the_statement_host(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession({"data": {"tr": [
        {"dt": "01/04/2026", "desc": "Carried forward", "ref_no": "R1",
         "tr_typ": "Dr", "igstTaxAmt": "10"}]}})
    outcomes = _run(stub, tmp_path, code="NEGATIVE_LIABILITY")
    assert outcomes[0]["status"] == "ok"
    assert any("statement.gst.gov.in" in url for url in stub.calls)
    assert any("getnegliabdet" in url for url in stub.calls)


def test_liability_i_uses_period_parameters(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession({"tr": []})
    _run(stub, tmp_path, code="LIABILITY_I")
    assert any("retdtl" in url and "fdate=042026" in url
               and "to_dt=042026" in url for url in stub.calls)
