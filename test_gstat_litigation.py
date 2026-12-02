"""Tests for the GSTAT litigation adapter and store (F-44)."""

import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.store import LitigationStore
from core.litigation.adapters import collect_all
from vault import VaultManager


SAMPLE = {
    "id": "gstat_sample_1",
    "bench": "DELHI",
    "case_type": "appeal",
    "year": "2026",
    "search_type": "filing_no",
    "search_value": "2026000000000000",
    "name": "Sample Appellant vs Sample Respondent",
    "court": "Sample Court",
    "filing_no": "2026000000000000",
    "case_status": "Pending",
    "next_hearing": "14-Dec-2026",
}


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault)


def test_gstat_case_crud_round_trip():
    tmp, store = _store()
    try:
        assert store.gstat_cases() == []
        store.add_gstat_case(dict(SAMPLE))
        rows = store.gstat_cases()
        assert len(rows) == 1
        assert rows[0]["search_value"] == SAMPLE["search_value"]
        assert store.update_gstat_case(SAMPLE["id"], next_hearing="15-Dec-2026") is True
        assert store.gstat_cases()[0]["next_hearing"] == "15-Dec-2026"
        assert store.delete_gstat_case(SAMPLE["id"]) is True
        assert store.gstat_cases() == []
    finally:
        tmp.cleanup()


def test_gstat_case_and_hearing_event():
    tmp, store = _store()
    try:
        store.add_gstat_case(dict(SAMPLE))
        cases, events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        gstat_cases = [c for c in cases if c.module == "gstat"]
        assert len(gstat_cases) == 1
        assert gstat_cases[0].status == "Pending"
        gstat_events = [
            e for e in events
            if e.module == "gstat" and e.kind == "hearing"
        ]
        assert len(gstat_events) == 1
        assert gstat_events[0].date == date(2026, 12, 14)
    finally:
        tmp.cleanup()


def test_gstat_form_options_cache_round_trip():
    tmp, store = _store()
    try:
        assert store.gstat_form_options()["bench"] == []
        saved = store.save_gstat_form_options({
            "bench": [("Delhi", "7"), ("Agra", "40")],
            "case_type": [("Appeal", "1")],
            "search_type": [("Filing No", "1")],
        })
        assert saved["bench"] == [["Delhi", "7"], ["Agra", "40"]]
        cached = store.gstat_form_options()
        assert cached["bench"] == [("Delhi", "7"), ("Agra", "40")]
        assert cached["case_type"] == [("Appeal", "1")]
        assert cached["fetched"]
        # The cache is independent of the saved cases.
        assert store.gstat_cases() == []
    finally:
        tmp.cleanup()


def test_gstat_blank_hearing_has_no_event():
    tmp, store = _store()
    try:
        row = dict(SAMPLE)
        row["id"] = "gstat_sample_2"
        row["next_hearing"] = ""
        store.add_gstat_case(row)
        _cases, events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        assert not [
            e for e in events
            if e.module == "gstat" and e.kind == "hearing"
        ]
    finally:
        tmp.cleanup()
