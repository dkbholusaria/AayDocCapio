"""Generation-flow tests for the GST offline downloader (synthetic only)."""

from __future__ import annotations

import asyncio
import os
import zipfile

import pytest

import automation.gst.returns as returns
from automation.gst.returns import _fetch_offline_report, _generation_state
from core.gst_returns.model import Period, Provenance, ReturnRecord
from core.gst_returns.registry import get_report


GSTIN = "00AAAAA0000A0Z0"
GOOD = {
    "status": 200,
    "body": {"status": 1, "data": {
        "status": 0, "url": ["https://files.gst.gov.in/generated.zip"],
        "msg": "Ready", "date": "02/12/2026", "time": "10:00:00"}},
}


class StubSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.downloads = []
        self.recoveries = 0
        self.messages = []

    async def get_json(self, url, timeout_ms=0):
        self.calls.append(url)
        return self.responses.pop(0)

    async def download(self, url, target):
        self.downloads.append(url)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("returns_offline.json", '{"b2b": []}')
        return True

    async def open_returns(self):
        self.recoveries += 1
        return True

    def log(self, message):
        self.messages.append(str(message))


def _record():
    return ReturnRecord(
        report_uid="gstret:test", client_key="client", gstin=GSTIN,
        fy_key="2026-27", period_key="102026", report_code="GSTR1",
        provenance=Provenance())


def _args(tmp_path):
    client_dir = str(tmp_path / "client")
    target_dir = os.path.join(client_dir, "GST-Returns", "2026-27", "GSTR1")
    return client_dir, target_dir


def _fetch(stub, tmp_path, check_only=False):
    client_dir, target_dir = _args(tmp_path)
    os.makedirs(target_dir, exist_ok=True)
    return asyncio.run(_fetch_offline_report(
        stub, get_report("GSTR1"), Period.parse("102026"), target_dir,
        client_dir, _record(), force=False, check_only=check_only))


@pytest.mark.parametrize("payload", [GOOD, GOOD["body"]])
def test_generation_state_accepts_wrapper_and_body(payload):
    state, urls, _ = _generation_state(payload)
    assert state == "ready"
    assert urls == ["https://files.gst.gov.in/generated.zip"]


def test_ready_wrapper_downloads_the_file(tmp_path, monkeypatch):
    """Regression: the wrapper's HTTP 200 must not be read as status != 1."""
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession([GOOD])
    record = _fetch(stub, tmp_path)
    assert record.status == "ok"
    assert stub.downloads == ["https://files.gst.gov.in/generated.zip"]
    assert not any("flag=1" in url for url in stub.calls)
    assert record.files and record.files[0].format == "json"


def test_transport_error_recovers_without_generating(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    stub = StubSession([
        {"status": 0, "body": None, "text": "Failed to fetch"},
        {"status": 0, "body": None, "text": "Failed to fetch"},
        GOOD,
    ])
    record = _fetch(stub, tmp_path)
    assert record.status == "ok"
    assert stub.recoveries == 1
    assert not any("flag=1" in url for url in stub.calls)


def test_pending_polls_the_read_only_check(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(returns, "GENERATE_POLL_ATTEMPTS", 2)
    pending = {"status": 200, "body": {
        "status": 1, "data": {"status": 1, "msg": "Generating"}}}
    stub = StubSession([pending, pending, GOOD])
    record = _fetch(stub, tmp_path)
    assert record.status == "ok"
    assert any("flag=0" in url for url in stub.calls[2:3])
    assert not any("flag=1" in url for url in stub.calls[2:])


def test_waf_html_is_a_failure_not_a_generation_request(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    blocked = {"status": 200, "body": None, "text": "<html>Request Rejected</html>"}
    stub = StubSession([blocked, blocked, blocked, blocked])
    record = _fetch(stub, tmp_path)
    assert record.status == "failed"
    assert "not reachable" in record.error_message.lower()
    assert not any("flag=1" in url for url in stub.calls)


def test_pending_after_poll_budget_is_pending_not_failed(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(returns.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(returns, "GENERATE_POLL_ATTEMPTS", 1)
    pending = {"status": 200, "body": {
        "status": 1, "data": {"status": 1, "msg": "Generating"}}}
    stub = StubSession([pending, pending, pending])
    record = _fetch(stub, tmp_path)
    assert record.status == "pending"
    assert stub.downloads == []
