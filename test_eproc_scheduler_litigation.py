"""Scheduler coverage for ITAT/GSTAT next-hearing refresh (F-44 follow-up)."""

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


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault)


def test_tribunal_flags_default_on_and_normalise():
    cfg = normalise_config({})
    assert cfg["fetch_itat"] is True
    assert cfg["fetch_gstat"] is True
    assert litigation_fetch_enabled(cfg) is True
    off = normalise_config({"fetch_itat": False, "fetch_gstat": "no", "fetch_cestat": False})
    assert off["fetch_itat"] is False
    assert off["fetch_gstat"] is False
    assert litigation_fetch_enabled(off) is False


def test_litigation_cases_follow_flags():
    tmp, store = _store()
    try:
        store.add_itat_case(dict(ITAT))
        store.add_gstat_case(dict(GSTAT))
        cases = litigation_cases(store, normalise_config({"fetch_cestat": False}))
        assert {c["module"] for c in cases} == {"itat", "gstat"}
        only_gstat = litigation_cases(store, normalise_config({"fetch_itat": False, "fetch_cestat": False}))
        assert [c["module"] for c in only_gstat] == ["gstat"]
        assert only_gstat[0]["params"]["search_value"] == GSTAT["search_value"]
        itat = next(c for c in cases if c["module"] == "itat")
        assert itat["params"]["appeal_number"] == "100"
        assert itat["params"]["max_attempts"] == 6
        assert itat["params"]["pace_ms"] >= 3000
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
    finally:
        tmp.cleanup()
