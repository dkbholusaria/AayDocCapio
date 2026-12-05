"""Tests for the CESTAT litigation adapter and store (F-59, SP1)."""

import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.model import MODULE_LABELS
from core.litigation.store import LitigationStore
from core.litigation.adapters import adapter_for, collect_all
from core.litigation.adapters.cestat import CESTATAdapter
from vault import VaultManager


SAMPLE = {
    "id": "cestat_sample_1",
    "bench": "mumbai",
    "search_by": "dno",
    "case_type": "Customs",
    "number": "123452021",
    "year": "2021",
    "diary_no": "123452021",
    "case_no": "",
    "case_year": "",
    "name": "Sample Client",
    "respondent": "Sample Pvt Ltd",
    "court": "Sample Bench Room",
    "bench_type": "Regional Bench",
    "case_status": "Pending",
    "filed_on": "10-Nov-2021",
    "next_hearing": "14-Dec-2022",
    "proceedings": [],
    "details_url": "",
    "closed": False,
}


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault)


def test_cestat_case_crud_round_trip():
    tmp, store = _store()
    try:
        assert store.cestat_cases() == []
        store.add_cestat_case(dict(SAMPLE))
        rows = store.cestat_cases()
        assert len(rows) == 1
        assert rows[0]["search_by"] == SAMPLE["search_by"]
        assert store.update_cestat_case(SAMPLE["id"], next_hearing="15-Dec-2026") is True
        assert store.cestat_cases()[0]["next_hearing"] == "15-Dec-2026"
        assert store.delete_cestat_case(SAMPLE["id"]) is True
        assert store.cestat_cases() == []
    finally:
        tmp.cleanup()


def test_cestat_case_and_hearing_event():
    tmp, store = _store()
    try:
        store.add_cestat_case(dict(SAMPLE))
        cases, events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        cestat_cases = [c for c in cases if c.module == "cestat"]
        assert len(cestat_cases) == 1
        assert cestat_cases[0].status == "Pending"
        cestat_events = [
            e for e in events
            if e.module == "cestat" and e.kind == "hearing"
        ]
        assert len(cestat_events) == 1
        assert cestat_events[0].date == date(2022, 12, 14)
    finally:
        tmp.cleanup()


def test_cestat_blank_hearing_has_no_event():
    tmp, store = _store()
    try:
        row = dict(SAMPLE)
        row["id"] = "cestat_sample_2"
        row["next_hearing"] = ""
        store.add_cestat_case(row)
        _cases, events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        assert not [
            e for e in events
            if e.module == "cestat" and e.kind == "hearing"
        ]
    finally:
        tmp.cleanup()


def test_cestat_disposed_status_closes_case():
    tmp, store = _store()
    try:
        row = dict(SAMPLE)
        row["id"] = "cestat_sample_3"
        row["case_status"] = "Disposed"
        store.add_cestat_case(row)
        cases, _events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        cestat_cases = [c for c in cases if c.module == "cestat"]
        assert len(cestat_cases) == 1
        assert cestat_cases[0].closed is True
    finally:
        tmp.cleanup()


def test_cestat_manual_close_override_wins():
    tmp, store = _store()
    try:
        store.add_cestat_case(dict(SAMPLE))
        store.set_case_closed("cestat:cestat_sample_1", True)
        cases, _events = collect_all(tmp.name, [], store, today=date(2026, 11, 30))
        cestat_cases = [c for c in cases if c.module == "cestat"]
        assert len(cestat_cases) == 1
        assert cestat_cases[0].status == "Pending"
        assert cestat_cases[0].closed is True
    finally:
        tmp.cleanup()


def test_cestat_registered_in_adapter_registry_and_labels():
    assert isinstance(adapter_for("cestat"), CESTATAdapter)
    assert adapter_for("cestat").key == "cestat"
    assert adapter_for("cestat").label == "CESTAT"
    assert MODULE_LABELS["cestat"] == "CESTAT"
