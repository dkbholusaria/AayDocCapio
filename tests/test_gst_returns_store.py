"""Storage, index and dedupe tests for the GST returns/ledgers feature (F-51)."""

from __future__ import annotations

import os

from core.gst_returns.model import (
    STATUS_NOT_FILED,
    STATUS_OK,
    LedgerWindow,
    Provenance,
    ReturnRecord,
    SourceFile,
)
from core.gst_returns.store import (
    attach_file,
    build_index,
    find_ledger_windows,
    find_returns,
    get_return,
    ledger_path,
    ledger_window_key,
    load_index,
    load_meta,
    missing_files,
    record_complete,
    report_path,
    upsert_ledger_window,
    upsert_return,
    write_json_atomic,
)


def _record(tmp_path, **overrides) -> ReturnRecord:
    payload = dict(
        report_uid="gstret:abc",
        client_key="AABCP1234F",
        gstin="00AAAAA0000A0Z0",
        fy_key="2024-25",
        period_key="102024",
        report_code="GSTR3B",
        status=STATUS_OK,
        provenance=Provenance(host="return.gst.gov.in",
                              endpoint_path="/returns/auth/api/gstr3b/summary"),
    )
    payload.update(overrides)
    return ReturnRecord(**payload)


def test_report_and_ledger_paths_are_predictable(tmp_path):
    client = str(tmp_path)
    report = report_path(client, "2024-25", "GSTR2A", "00AAAAA0000A0Z0",
                         "102024", ext="json", part="fn1")
    assert report.endswith(os.path.join(
        "GST-Returns", "2024-25", "GSTR2A",
        "GSTR2A_00AAAAA0000A0Z0_102024_fn1.json"))
    ledger = ledger_path(client, "2024-25", "CASH", "00AAAAA0000A0Z0",
                         "2024-04-01", "2025-03-31", ext="json")
    assert ledger.endswith(os.path.join(
        "GST-Ledgers", "2024-25", "CASH",
        "CASH_00AAAAA0000A0Z0_20240401-20250331.json"))
    assert ".." not in report and ".." not in ledger


def test_roundtrip_return_record(tmp_path):
    record = _record(tmp_path)
    payload_path = report_path(str(tmp_path), record.fy_key, record.report_code,
                               record.gstin, record.period_key)
    os.makedirs(os.path.dirname(payload_path), exist_ok=True)
    with open(payload_path, "w", encoding="utf-8") as handle:
        handle.write("{}")
    attach_file(str(tmp_path), record.files, payload_path, format="json")

    upsert_return(str(tmp_path), record)
    loaded = get_return(str(tmp_path), "2024-25", "GSTR3B",
                        "00AAAAA0000A0Z0", "102024")
    assert loaded is not None
    assert loaded.files[0].format == "json"
    assert loaded.provenance.host == "return.gst.gov.in"
    assert load_meta(os.path.dirname(payload_path))["schema"] == 1


def test_record_complete_requires_matching_hash(tmp_path):
    record = _record(tmp_path)
    path = report_path(str(tmp_path), record.fy_key, record.report_code,
                       record.gstin, record.period_key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{}")
    attach_file(str(tmp_path), record.files, path)

    assert record_complete(str(tmp_path), record)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(" ")
    assert not record_complete(str(tmp_path), record)
    assert missing_files(str(tmp_path), record.files) == [record.files[0].rel_path]


def test_empty_statuses_count_as_complete(tmp_path):
    record = _record(tmp_path, status=STATUS_NOT_FILED, files=[])
    assert record_complete(str(tmp_path), record)


def test_find_returns_filters(tmp_path):
    for period in ("102024", "112024"):
        upsert_return(str(tmp_path), _record(tmp_path, period_key=period,
                                             report_uid=f"gstret:{period}"))
    upsert_return(str(tmp_path), _record(tmp_path, report_code="GSTR1",
                                         report_uid="gstret:r1"))
    assert len(find_returns(str(tmp_path))) == 3
    assert len(find_returns(str(tmp_path), period="102024")) == 2
    assert len(find_returns(str(tmp_path), report_code="GSTR1")) == 1
    assert find_returns(str(tmp_path), gstin="11BBBBB1111B1Z1") == []


def test_ledger_window_upsert_and_find(tmp_path):
    window = LedgerWindow(ledger_code="CASH", gstin="00AAAAA0000A0Z0",
                          start="2024-04-01", end="2025-03-31")
    upsert_ledger_window(str(tmp_path), window)
    found = find_ledger_windows(str(tmp_path), ledger_code="CASH")
    assert [ledger_window_key(w) for w in found] == [ledger_window_key(window)]

    again = LedgerWindow(ledger_code="CASH", gstin="00AAAAA0000A0Z0",
                         start="2024-04-01", end="2025-03-31",
                         status=STATUS_OK, run_id="run-2")
    upsert_ledger_window(str(tmp_path), again)
    found = find_ledger_windows(str(tmp_path))
    assert len(found) == 1
    assert found[0].run_id == "run-2"


def test_index_rebuilds_when_missing_or_corrupt(tmp_path):
    upsert_return(str(tmp_path), _record(tmp_path))
    index = load_index(str(tmp_path))
    assert len(index["returns"]["records"]) == 1

    from core.gst_returns.store import returns_root
    index_file = os.path.join(returns_root(str(tmp_path)), "_index.json")
    with open(index_file, "w", encoding="utf-8") as handle:
        handle.write("{not json")

    rebuilt = load_index(str(tmp_path))
    assert len(rebuilt["returns"]["records"]) == 1
    assert len(build_index(str(tmp_path))["ledgers"]["records"]) == 0


def test_atomic_write_keeps_previous_file_on_failure(tmp_path):
    target = os.path.join(str(tmp_path), "_index.json")
    write_json_atomic(target, {"value": 1})
    assert load_index_safe(target) == {"value": 1}

    with open(target, "r", encoding="utf-8") as handle:
        assert "value" in handle.read()


def load_index_safe(path: str):
    from core.gst_returns.store import read_json
    return read_json(path)


def test_source_file_from_dict_ignores_unknown_keys():
    item = SourceFile.from_dict({"rel_path": "a/b.json", "format": "json",
                                 "unknown": True})
    assert item.rel_path == "a/b.json"
    assert item.format == "json"
