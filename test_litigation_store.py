"""Tests for the litigation store (F-26)."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.store import LitigationStore
from core.litigation.model import matter_totals
from vault import VaultManager


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault), vault


def test_case_close_mirrors_into_eproc_case_state():
    tmp, store, vault = _store()
    try:
        uid = "it:AABCP1234F:01:AY_2024_25"
        assert store.case_closed(uid) is False
        store.set_case_closed(uid, True)
        assert store.case_closed(uid) is True
        state = vault.get_setting("eproc_case_state", {})
        assert state["AABCP1234F:01:AY_2024_25"]["closed"] is True
        store.set_case_closed(uid, False)
        assert vault.get_setting("eproc_case_state", {})[
            "AABCP1234F:01:AY_2024_25"]["closed"] is False
    finally:
        tmp.cleanup()


def test_doc_overrides_round_trip():
    tmp, store, _ = _store()
    try:
        store.set_doc_replied("it:case#n1", True)
        store.set_doc_ignored("it:case#n2", True)
        ov = store.doc_overrides()
        assert ov["it:case#n1"]["replied"] is True
        assert ov["it:case#n2"]["ignored"] is True
    finally:
        tmp.cleanup()


def test_manual_hearings_dedup():
    tmp, store, _ = _store()
    try:
        uid = "it:AABCP1234F:01:AY_2024_25"
        store.add_hearing(uid, "15-Dec-2026")
        store.add_hearing(uid, "15-Dec-2026")
        assert store.hearings(uid) == ["15-Dec-2026"]
        store.remove_hearing(uid, "15-Dec-2026")
        assert store.hearings(uid) == []
    finally:
        tmp.cleanup()


def test_matter_crud_and_case_link():
    tmp, store, _ = _store()
    try:
        matter = store.add_matter("aabcp1234f", "Sample Client", "GST SCN 2026")
        assert matter.client_pan == "AABCP1234F"
        assert store.matter(matter.id) is not None

        uid = "it:AABCP1234F:01:AY_2024_25"
        store.link_case(uid, matter.id)
        assert store.case_matter_id(uid) == matter.id
        assert store.case_matter_map()[uid] == matter.id

        assert store.update_matter(matter.id, title="Renamed matter") is True
        assert store.matter(matter.id).title == "Renamed matter"

        store.delete_matter(matter.id)
        assert store.matter(matter.id) is None
        assert store.case_matter_id(uid) == ""
    finally:
        tmp.cleanup()


def test_fee_entries_and_totals():
    tmp, store, _ = _store()
    try:
        matter = store.add_matter("AABCP1234F", "Sample Client", "Matter")
        store.add_fee(matter.id, "fee", "Professional fee", 50000,
                      "agreed", "01-Apr-2026")
        store.add_fee(matter.id, "billing", "Invoice 1", 25000,
                      "billed", "01-May-2026")
        store.add_fee(matter.id, "reimbursement", "Portal fee", 2000,
                      "outstanding", "01-May-2026")
        fees = store.fees(matter.id)
        assert len(fees) == 3
        totals = matter_totals(fees)
        assert totals["fee"] == 50000
        assert totals["reimbursement"] == 2000
        assert totals["billed"] == 25000

        fee_id = fees[0].id
        assert store.update_fee(fee_id, amount=60000, status="received") is True
        assert store.fees(matter.id)[0].amount == 60000
        store.delete_fee(fee_id)
        assert len(store.fees(matter.id)) == 2
    finally:
        tmp.cleanup()


def test_delete_matter_removes_its_fees():
    tmp, store, _ = _store()
    try:
        matter = store.add_matter("AABCP1234F", "Sample Client", "Matter")
        store.add_fee(matter.id, "fee", "Fee", 1000, "agreed")
        store.delete_matter(matter.id)
        assert store.fees() == []
    finally:
        tmp.cleanup()


# ---------------------------------------------------------------------------
# B-40 / WS-2 — schema 2 and the per-case action history
# ---------------------------------------------------------------------------

def test_schema_two_migration_keeps_v1_data():
    from core.litigation.store import _normalise
    schema_one = {
        "schema": 1,
        "cases": {"gst:GSTLOGIN01:01": {"closed": True}},
        "docs": {"gst:GSTLOGIN01:01": {"replied": True}},
        "hearings": {"it:AABCP1234F:01": ["15-Dec-2026"]},
        "matters": [{"id": "m_x", "title": "Sample matter"}],
        "fee": [{"id": "f_x", "amount": 1000}],
    }
    data = _normalise(schema_one)
    assert data["schema"] == 2
    assert data["history"] == {}
    for key in ("cases", "docs", "hearings", "matters", "fee"):
        assert data[key] == schema_one[key]


def test_schema_one_vault_loads_without_rewrite():
    tmp, store, vault = _store()
    try:
        vault.update_setting("litigation", {"schema": 1, "cases": {}})
        assert store.history("gst:GSTLOGIN01:01") == []
        assert store.all_history() == {}
        # Reading did not rewrite the stored payload.
        assert vault.get_setting("litigation", {})["schema"] == 1
    finally:
        tmp.cleanup()


def test_close_reopen_records_history():
    tmp, store, _ = _store()
    try:
        uid = "gst:GSTLOGIN01:01"
        store.set_case_closed(uid, True)
        store.set_case_closed(uid, False)
        entries = store.history(uid)
        assert [e["action"] for e in entries] == ["reopened", "closed"]
        assert all(e["ts"] for e in entries)
    finally:
        tmp.cleanup()


def test_unchanged_value_records_no_history():
    tmp, store, _ = _store()
    try:
        uid = "gst:GSTLOGIN01:01"
        store.set_case_closed(uid, True)
        store.set_case_closed(uid, True)
        assert len(store.history(uid)) == 1
        store.set_doc_ignored("gst:GSTLOGIN01:01", True)
        store.set_doc_ignored("gst:GSTLOGIN01:01", True)
        assert [e["action"] for e in store.history(uid)] == ["ignored", "closed"]
    finally:
        tmp.cleanup()


def test_set_case_closed_mirrors_gst_key_and_keeps_it_key():
    tmp, store, vault = _store()
    try:
        store.set_case_closed("gst:GSTLOGIN01:01", True)
        assert vault.get_setting("gst_case_state", {})[
            "GSTLOGIN01:01"]["closed"] is True
        store.set_case_closed("it:AABCP1234F:01", True)
        assert vault.get_setting("eproc_case_state", {})[
            "AABCP1234F:01"]["closed"] is True
        # GST never leaks into the Income Tax key.
        assert "GSTLOGIN01:01" not in vault.get_setting("eproc_case_state", {})
    finally:
        tmp.cleanup()


def test_doc_ignored_and_replied_record_history():
    tmp, store, _ = _store()
    try:
        uid = "gst:GSTLOGIN01:01"
        store.set_doc_ignored(f"{uid}|reply_due|{uid}", True)
        store.set_doc_replied(f"{uid}", True)
        actions = [e["action"] for e in store.history(uid)]
        assert actions == ["replied", "ignored"]
        store.set_doc_ignored(f"{uid}|reply_due|{uid}", False)
        assert store.history(uid)[0]["action"] == "unignored"
    finally:
        tmp.cleanup()


def test_history_cap_and_strip_module_prefix():
    from core.litigation.store import _HISTORY_CAP, _native_from_uid
    tmp, store, _ = _store()
    try:
        uid = "gst:GSTLOGIN01:01"
        for n in range(250):
            store.add_history(uid, "note", f"note {n}")
        entries = store.history(uid)
        assert len(entries) == _HISTORY_CAP == 200
        assert entries[0]["label"] == "note 249"      # newest first
        assert all(e["label"] != "note 0" for e in entries)
        assert _native_from_uid("gst:GSTLOGIN01:01") == "GSTLOGIN01:01"
        assert _native_from_uid("bare") == "bare"
    finally:
        tmp.cleanup()


def test_unknown_action_is_ignored():
    tmp, store, _ = _store()
    try:
        store.add_history("gst:GSTLOGIN01:01", "teleported", "x")
        assert store.history("gst:GSTLOGIN01:01") == []
    finally:
        tmp.cleanup()


def test_unified_case_new_fields_default_and_format_action():
    from core.litigation.model import UnifiedCase, format_action
    case = UnifiedCase("gst:GSTLOGIN01:01", "gst", "GSTLOGIN01:01",
                       "GSTLOGIN01", "Sample Client", "DRC-01", "", "Open",
                       "Low", "notice")
    assert (case.issued, case.due, case.limitation) == ("", "", "")
    assert case.issued_date is None and case.due_date is None
    assert case.has_limitation is False
    assert format_action({"ts": "05-Nov-2026 10:00", "action": "closed"}) \
        == "05-Nov-2026 · Case closed"
    assert format_action({"ts": "05-Nov-2026 10:00", "action": "note",
                          "label": "waiting for the order"}) \
        == "05-Nov-2026 · Note — waiting for the order"


def test_link_and_hearing_record_history():
    tmp, store, _ = _store()
    try:
        uid = "gst:GSTLOGIN01:01"
        matter = store.add_matter("GSTLOGIN01", "Sample Client", "Matter")
        store.link_case(uid, matter.id)
        store.add_hearing(uid, "15-Dec-2026")
        store.remove_hearing(uid, "15-Dec-2026")
        assert [e["action"] for e in store.history(uid)] == [
            "hearing_removed", "hearing_added", "linked"]
    finally:
        tmp.cleanup()


def test_batch_close_writes_once_and_mirrors_gst_state():
    tmp, store, vault = _store()
    try:
        uids = {f"gst:GSTLOGIN01:0{i}": True for i in range(1, 4)}
        assert store.set_cases_closed(uids) == 3
        overrides = store.case_close_overrides()
        assert all(overrides[uid] for uid in uids)
        state = vault.get_setting("gst_case_state", {})
        assert all(state[f"GSTLOGIN01:0{i}"]["closed"] for i in (1, 2, 3))
        # Repeating the same values changes nothing.
        assert store.set_cases_closed(uids) == 0
        # Reopening is the same batch path.
        assert store.set_cases_closed(
            {f"gst:GSTLOGIN01:0{i}": False for i in (1, 2)}) == 2
        assert store.case_closed("gst:GSTLOGIN01:01") is False
        assert store.case_closed("gst:GSTLOGIN01:03") is True
    finally:
        tmp.cleanup()


def test_batch_close_records_one_history_entry_per_case():
    tmp, store, _ = _store()
    try:
        store.set_cases_closed({"gst:GSTLOGIN01:01": True,
                                "gst:GSTLOGIN01:02": True})
        first = store.history("gst:GSTLOGIN01:01")
        assert [entry["action"] for entry in first] == ["closed"]
        assert len(store.history("gst:GSTLOGIN01:02")) == 1
        assert store.set_cases_closed({"gst:GSTLOGIN01:01": True}) == 0
        assert len(store.history("gst:GSTLOGIN01:01")) == 1
    finally:
        tmp.cleanup()


def test_batch_replied_marks_every_document_once():
    tmp, store, _ = _store()
    try:
        docs = {f"gst:GSTLOGIN01:0{i}": True for i in (1, 2, 3)}
        assert store.set_docs_replied(docs) == 3
        overrides = store.doc_overrides()
        assert all(overrides[uid]["replied"] for uid in docs)
        assert store.set_docs_replied(docs) == 0
    finally:
        tmp.cleanup()
