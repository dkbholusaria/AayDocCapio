"""Scheduler coverage for ITAT/GSTAT/CESTAT next-hearing refresh (F-44, F-59)."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vault import VaultManager
from core.litigation.store import LitigationStore
from automation.eproc_scheduler import (
    apply_litigation_fetch,
    litigation_cases,
    litigation_fetch_enabled,
    normalise_config,
)


ITAT = {
    "id": "itat_sample_1",
    "bench": "209",
    "appeal_type": "ITA",
    "appeal_number_raw": "100",
    "appeal_number": "ITA 100/ASM/2026",
    "year": "2026",
    "next_hearing": "",
}
GSTAT = {
    "id": "gstat_sample_1",
    "bench": "7",
    "case_type": "1",
    "year": "2026",
    "search_type": "1",
    "search_value": "2026000000000000",
    "next_hearing": "",
}
CESTAT = {
    "id": "cestat_sample_1",
    "bench": "delhi",
    "search_by": "cno",
    "case_type": "3",
    "number": "12345",
    "year": "2025",
    "case_no": "SERVICE TAX/12345/2025",
    "next_hearing": "",
}


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault)


def test_tribunal_flags_default_on_and_normalise():
    cfg = normalise_config({})
    assert cfg["fetch_itat"] is True
    assert cfg["fetch_gstat"] is True
    assert cfg["fetch_cestat"] is True
    assert litigation_fetch_enabled(cfg) is True
    off = normalise_config({"fetch_itat": False, "fetch_gstat": "no",
                            "fetch_cestat": "off"})
    assert off["fetch_itat"] is False
    assert off["fetch_gstat"] is False
    assert off["fetch_cestat"] is False
    assert litigation_fetch_enabled(off) is False
    assert litigation_fetch_enabled({"fetch_itat": False, "fetch_gstat": False,
                                     "fetch_cestat": True}) is True


def test_litigation_cases_follow_flags():
    tmp, store = _store()
    try:
        store.add_itat_case(dict(ITAT))
        store.add_gstat_case(dict(GSTAT))
        store.add_cestat_case(dict(CESTAT))
        cases = litigation_cases(store, normalise_config({}))
        assert {c["module"] for c in cases} == {"itat", "gstat", "cestat"}
        only_gstat = litigation_cases(store, normalise_config({"fetch_itat": False,
                                                               "fetch_cestat": False}))
        assert [c["module"] for c in only_gstat] == ["gstat"]
        assert only_gstat[0]["params"]["search_value"] == GSTAT["search_value"]
        itat = next(c for c in cases if c["module"] == "itat")
        assert itat["params"]["appeal_number"] == "100"
        assert itat["params"]["max_attempts"] == 6
        assert itat["params"]["pace_ms"] >= 3000
        cestat = next(c for c in cases if c["module"] == "cestat")
        assert cestat["params"]["bench"] == "delhi"
        assert cestat["params"]["search_by"] == "cno"
        assert cestat["params"]["number"] == "12345"
        assert cestat["params"]["year"] == "2025"
        assert cestat["params"]["case_type"] == "3"
        assert cestat["params"]["max_attempts"] == 6
        assert cestat["params"]["pace_ms"] >= 3000
        assert cestat["params"]["wall_limit_s"] >= 120
    finally:
        tmp.cleanup()


def test_litigation_cases_skip_incomplete_cestat_rows_and_respect_flag():
    tmp, store = _store()
    try:
        no_number = dict(CESTAT, id="cestat_no_number", number="")
        no_year = dict(CESTAT, id="cestat_no_year", year="")
        store.add_cestat_case(no_number)
        store.add_cestat_case(no_year)
        assert litigation_cases(store, normalise_config({})) == []

        store.add_cestat_case(dict(CESTAT))
        off = litigation_cases(store, normalise_config({"fetch_cestat": False}))
        assert [c for c in off if c["module"] == "cestat"] == []
        on = litigation_cases(store, normalise_config({"fetch_cestat": True}))
        assert [c["id"] for c in on if c["module"] == "cestat"] == [CESTAT["id"]]
    finally:
        tmp.cleanup()


def test_apply_litigation_fetch_updates_store():
    tmp, store = _store()
    try:
        store.add_itat_case(dict(ITAT))
        store.add_gstat_case(dict(GSTAT))
        itat_result = {"ok": True, "reason": "result", "rows": [{
            "appeal_number": "ITA 100/ASM/2026",
            "parties": "Sample Party vs Sample Opponent",
            "case_status": "Pending",
            "next_hearing": "14-Dec-2026",
            "bench": "Sample Bench",
            "details_url": "",
        }]}
        assert apply_litigation_fetch(store, "itat", ITAT["id"], itat_result) is True
        assert store.itat_cases()[0]["next_hearing"] == "14-Dec-2026"
        assert store.itat_cases()[0]["parties_raw"] == "Sample Party vs Sample Opponent"

        gstat_result = {"ok": True, "reason": "result", "rows": [{
            "name": "Sample Appellant vs Sample Respondent",
            "court": "Sample Court",
            "status": "Pending",
            "filing_no": "2026000000000000",
            "next_hearing": "15-Dec-2026",
        }]}
        assert apply_litigation_fetch(store, "gstat", GSTAT["id"], gstat_result) is True
        row = store.gstat_cases()[0]
        assert row["next_hearing"] == "15-Dec-2026"
        assert row["court"] == "Sample Court"
        assert row["name"] == "Sample Appellant vs Sample Respondent"

        store.add_cestat_case(dict(CESTAT))
        cestat_result = {"ok": True, "reason": "result", "rows": [{
            "name": "Sample Client",
            "respondent": "Sample Pvt Ltd",
            "bench": "Sample Bench",
            "bench_type": "Regional Bench",
            "status": "Pending",
            "case_status": "",
            "diary_no": "12345",
            "case_no": "SERVICE TAX/12345/2025",
            "impugned_no": "SAMPLE/1/2025",
            "impugned_date": "01-Jan-2025",
            "next_hearing": "16-Dec-2026",
            "details_url": "https://example.invalid/case",
        }]}
        assert apply_litigation_fetch(
            store, "cestat", CESTAT["id"], cestat_result) is True
        row = store.cestat_cases()[0]
        assert row["next_hearing"] == "16-Dec-2026"
        assert row["case_status"] == "Pending"
        assert row["name"] == "Sample Client"
        assert row["respondent"] == "Sample Pvt Ltd"
        assert row["bench"] == "Sample Bench"
        assert row["bench_type"] == "Regional Bench"
        assert row["diary_no"] == "12345"
        assert row["case_no"] == "SERVICE TAX/12345/2025"
        assert row["impugned_no"] == "SAMPLE/1/2025"
        assert row["impugned_date"] == "01-Jan-2025"
        assert row["details_url"] == "https://example.invalid/case"
    finally:
        tmp.cleanup()
