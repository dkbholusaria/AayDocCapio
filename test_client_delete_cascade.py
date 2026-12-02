"""Tests for B-40 WS-3 — cascade cleanup when a client is deleted.

Covers the pure key rules, discovery, in-memory purge (schema 1 and 2),
disk quarantine / delete, the end-to-end ``delete_clients`` batch and the
shared confirmation dialog. Everything runs against a real ``VaultManager``
on a temporary vault file and ``tempfile`` folders — never a real vault.
"""

import json
import os
import sys
import tempfile
from datetime import date, datetime

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.client_delete import (
    ClientKeys,
    MODE_DELETE,
    MODE_QUARANTINE,
    delete_clients,
    folder_keys,
    folder_matches,
    handle_client_folders,
    inventory_client,
    is_keyed_by,
    purge_client_data,
    result_message,
)
from vault import VaultManager


PAN = "AABCP1234F"
PAN_B = "AABCP1235G"
PAN_C = "AABCP1236H"
GST_USER = "GSTLOGIN01"
GST_UID = f"gst:{GST_USER}:01"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _seed(vault):
    """Three clients: A (PAN + GST), B and C (PAN only)."""
    a = vault.add_update_assessee(
        "Sample Client", PAN, "01-01-1990", "testpass",
        gst_username=GST_USER, gst_password="testpass",
        enable_income_tax=True, enable_gst=True, enable_tds=False)
    b = vault.add_update_assessee("Second Client", PAN_B, "01-01-1990", "testpass")
    c = vault.add_update_assessee("Third Client", PAN_C, "01-01-1990", "testpass")
    return {"a": a, "b": b, "c": c}


@pytest.fixture()
def env():
    tmp = tempfile.TemporaryDirectory()
    root = os.path.join(tmp.name, "downloads")
    os.makedirs(root)
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    ids = _seed(vault)
    try:
        yield tmp.name, root, vault, ids
    finally:
        tmp.cleanup()


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _keys(vault, assessee_id):
    for record in vault._get_raw()["assessees"]:
        if record["id"] == assessee_id:
            return ClientKeys(
                assessee_id=record["id"], name=record["name"],
                pan=(record.get("pan") or "").upper(),
                gst_username=(record.get("gst_username") or "").upper())
    raise AssertionError("client not in vault")


def _write_meta(root, client_folder, notices, module="gst"):
    base = os.path.join(root, client_folder, "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, "_meta.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "module": module,
                   "downloaded_at": "02-Feb-2026 10:00:00",
                   "notices": notices}, handle)
    return path


def _seed_litigation(vault):
    """Schema-1 litigation document for A and B."""
    vault.update_setting("litigation", {
        "schema": 1,
        "cases": {
            f"it:{PAN}:01:AY_2024_25": {"closed": True, "matter_id": "m_a"},
            f"it:{PAN_B}:01:AY_2024_25": {"closed": True, "matter_id": "m_b"},
        },
        "docs": {
            f"it:{PAN}:01:AY_2024_25#n1": {"replied": True},
            f"it:{PAN_B}:01:AY_2024_25#n1": {"ignored": True},
        },
        "hearings": {
            f"it:{PAN}:01:AY_2024_25": ["15-Dec-2026"],
            f"it:{PAN_B}:01:AY_2024_25": ["16-Dec-2026"],
        },
        "matters": [
            {"id": "m_a", "client_pan": PAN, "client_name": "Sample Client",
             "title": "A matter"},
            {"id": "m_b", "client_pan": PAN_B, "client_name": "Second Client",
             "title": "B matter"},
        ],
        "fee": [
            {"id": "f_a1", "matter_id": "m_a", "kind": "fee", "amount": 1000.0,
             "status": "outstanding"},
            {"id": "f_a2", "matter_id": "m_a", "kind": "billing", "amount": 500.0,
             "status": "paid"},
            {"id": "f_b1", "matter_id": "m_b", "kind": "fee", "amount": 700.0,
             "status": "outstanding"},
        ],
    })


# ---------------------------------------------------------------------------
# Step 1 — key helpers
# ---------------------------------------------------------------------------

def test_folder_matches_rejects_prefix_collisions():
    assert folder_matches(f"{PAN}-Sample Client", PAN) is True
    assert folder_matches(f"{PAN}2-Sample Client", PAN) is False
    assert folder_matches(f"{PAN}GH-Sample Client", PAN) is False
    assert folder_matches(f"{PAN}X", PAN) is False


def test_folder_matches_is_case_insensitive():
    assert folder_matches(f"{PAN.lower()}-sample client", PAN) is True
    assert folder_matches(f"{PAN}-Sample Client", PAN.lower()) is True
    assert folder_matches("_Deleted Clients", PAN) is False
    assert folder_matches(f"{GST_USER}-Sample", GST_USER) is True


def test_is_keyed_by_segment_boundary():
    assert is_keyed_by(f"{GST_USER}:01", GST_USER) is True
    assert is_keyed_by(f"{GST_USER.lower()}:01", GST_USER) is True
    assert is_keyed_by(f"{GST_USER}0:01", GST_USER) is False
    assert is_keyed_by(GST_USER, GST_USER) is True
    assert is_keyed_by("", GST_USER) is False


def test_folder_keys_dedups_and_orders():
    keys = ClientKeys(assessee_id="x", pan=PAN, gst_username="gstlogin01")
    assert folder_keys(keys) == [PAN, "GSTLOGIN01"]
    same = ClientKeys(assessee_id="x", pan=PAN, gst_username=PAN)
    assert folder_keys(same) == [PAN]
    assert folder_keys(ClientKeys(assessee_id="x")) == []


# ---------------------------------------------------------------------------
# Step 2 — inventory
# ---------------------------------------------------------------------------

def test_inventory_lists_matters_and_fees_for_pan_only(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.matters == ["m_a"]
    assert sorted(inv.fees) == ["f_a1", "f_a2"]
    assert inv.total_records >= 5


def test_inventory_finds_overrides_and_eproc_state(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 2,
        "cases": {f"it:{PAN}:01:AY_2024_25": {"closed": True}, GST_UID: {"closed": True}},
        "docs": {f"it:{PAN}:01:AY_2024_25#n1": {"replied": True}},
        "hearings": {f"it:{PAN}:01:AY_2024_25": ["15-Dec-2026"]},
        "history": {f"it:{PAN}:01:AY_2024_25": [{"ts": "05-Nov-2026 10:00",
                                                 "action": "closed"}]},
    })
    vault.update_setting("eproc_case_state", {
        f"{PAN}:01:AY_2024_25": {"closed": True},
        f"{PAN_B}:01:AY_2024_25": {"closed": True},
    })
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.case_overrides == [f"it:{PAN}:01:AY_2024_25", GST_UID]
    assert inv.doc_overrides == [f"it:{PAN}:01:AY_2024_25#n1"]
    assert inv.hearings == [f"it:{PAN}:01:AY_2024_25"]
    assert inv.history == [f"it:{PAN}:01:AY_2024_25"]
    assert inv.eproc_case_state == [f"{PAN}:01:AY_2024_25"]


def test_inventory_gst_username_key(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 1, "cases": {GST_UID: {"closed": True},
                               "gst:GSTLOGIN010:01": {"closed": True}},
        "hearings": {GST_UID: ["15-Dec-2026"]},
    })
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.case_overrides == [GST_UID]
    assert inv.hearings == [GST_UID]


def test_inventory_empty_client(env):
    _, root, vault, ids = env
    inv = inventory_client(vault, _keys(vault, ids["c"]), root=root)
    assert inv.matters == [] and inv.fees == [] and inv.handler_keys == []
    assert inv.total_records == 0


def test_inventory_ignores_prefix_lookalike_folder(env):
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}2-Lookalike"))
    os.makedirs(os.path.join(root, f"{PAN}GH-Lookalike"))
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.handler_keys == []


def test_inventory_reports_download_history_flags(env):
    _, root, vault, ids = env
    vault.record_download(PAN, "AY_2025_26", "26as", "downloaded", "/x.pdf")
    vault.record_return_status(PAN, "AY_2025_26", "Processed")
    vault.set_audit_applicable(PAN, "AY_2025_26", True)
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.download_history and inv.return_status and inv.audit_flags
    assert inventory_client(vault, _keys(vault, ids["b"]), root=root).download_history is False


def test_inventory_folder_prefix_marks_gst_uid(env):
    """A GST uid built from the PAN-named folder is still this client's."""
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client", "GST-Proceedings"))
    vault.update_setting("litigation", {
        "schema": 1, "cases": {f"gst:{PAN}:01": {"closed": True}},
    })
    inv = inventory_client(vault, _keys(vault, ids["a"]), root=root)
    assert inv.handler_keys == [f"{PAN}-Sample Client"]
    assert inv.case_overrides == [f"gst:{PAN}:01"]


# ---------------------------------------------------------------------------
# Step 3 — pure purge
# ---------------------------------------------------------------------------

def test_purge_removes_only_target_client(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    vault.update_setting("eproc_case_state", {
        f"{PAN}:01:AY_2024_25": {"closed": True},
        f"{PAN_B}:01:AY_2024_25": {"closed": True},
    })
    raw = vault._get_raw()
    doc, removed, warnings = purge_client_data(raw, _keys(vault, ids["a"]))
    assert removed["matters"] == 1 and removed["fees"] == 2
    assert removed["cases"] == 1 and removed["docs"] == 1 and removed["hearings"] == 1
    assert removed["eproc_case_state"] == 1
    assert [a["id"] for a in doc["assessees"]] == [ids["b"], ids["c"]]
    lit = doc["settings"]["litigation"]
    assert [m["id"] for m in lit["matters"]] == ["m_b"]
    assert [f["id"] for f in lit["fee"]] == ["f_b1"]
    assert list(lit["cases"]) == [f"it:{PAN_B}:01:AY_2024_25"]
    assert raw["settings"]["litigation"]["matters"]  # input untouched
    assert warnings == []


def test_purge_keeps_other_clients_overrides_and_fees(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    doc, _, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    lit = doc["settings"]["litigation"]
    assert lit["cases"][f"it:{PAN_B}:01:AY_2024_25"]["matter_id"] == "m_b"
    assert lit["docs"][f"it:{PAN_B}:01:AY_2024_25#n1"]["ignored"] is True
    assert lit["hearings"][f"it:{PAN_B}:01:AY_2024_25"] == ["16-Dec-2026"]
    for fee in lit["fee"]:
        assert any(m["id"] == fee["matter_id"] for m in lit["matters"])


def test_purge_gst_uid_keyed_by_username(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 2,
        "cases": {GST_UID: {"closed": True}, "gst:GSTLOGIN010:01": {"closed": True}},
        "history": {GST_UID: [{"ts": "05-Nov-2026 10:00", "action": "note"}],
                    "gst:GSTLOGIN010:01": [{"ts": "05-Nov-2026 10:00", "action": "note"}]},
    })
    doc, removed, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    lit = doc["settings"]["litigation"]
    assert list(lit["cases"]) == ["gst:GSTLOGIN010:01"]
    assert list(lit["history"]) == ["gst:GSTLOGIN010:01"]
    assert removed["cases"] == 1 and removed["history"] == 1


def test_purge_keeps_known_groups_and_email_templates(env):
    _, root, vault, ids = env
    vault.add_group("Family")
    vault.save_email_templates([{"name": "T", "subject": "s", "body": "b", "docs": {}}])
    raw = vault._get_raw()
    doc, _, _ = purge_client_data(raw, _keys(vault, ids["a"]))
    assert doc["known_groups"] == ["Family"]
    assert doc["settings"]["email_templates"][0]["name"] == "T"


def test_purge_is_idempotent(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    keys = _keys(vault, ids["a"])
    doc, first, _ = purge_client_data(vault._get_raw(), keys)
    assert first
    _, second, _ = purge_client_data(doc, keys)
    assert second == {}
    assert purge_client_data(doc, keys)[0] == doc


def test_purge_removes_download_history_return_status_and_audit(env):
    _, root, vault, ids = env
    for pan in (PAN, PAN_B):
        vault.record_download(pan, "AY_2025_26", "26as", "downloaded", "/x.pdf")
        vault.record_return_status(pan, "AY_2025_26", "Processed")
        vault.set_audit_applicable(pan, "AY_2025_26", True)
    doc, removed, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    assert PAN not in doc["download_history"]
    assert PAN not in doc["return_status_history"]
    assert PAN not in doc["audit_applicable"]
    assert PAN_B in doc["download_history"]
    assert PAN_B in doc["return_status_history"]
    assert PAN_B in doc["audit_applicable"]
    assert removed["download_history"] == 1
    assert removed["return_status_history"] == 1
    assert removed["audit_applicable"] == 1


def test_purge_eproc_case_state_pan_prefix_only(env):
    _, root, vault, ids = env
    vault.update_setting("eproc_case_state", {
        f"{PAN}:01:AY_2024_25": {"closed": True},
        f"{PAN_B}:01:AY_2024_25": {"closed": True},
        f"{GST_USER}:01": {"closed": True},
    })
    doc, _, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    state = doc["settings"]["eproc_case_state"]
    assert state == {f"{PAN_B}:01:AY_2024_25": {"closed": True}}


def test_purge_clears_gst_case_state_key(env):
    _, root, vault, ids = env
    vault.update_setting("gst_case_state", {
        GST_UID: {"closed": True},
        "gst:GSTLOGIN010:01": {"closed": True},
        f"it:{PAN_B}:01:AY_2024_25": {"closed": True},
    })
    doc, removed, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    assert "gst_case_state" in doc["settings"]
    assert doc["settings"]["gst_case_state"] == {
        "gst:GSTLOGIN010:01": {"closed": True},
        f"it:{PAN_B}:01:AY_2024_25": {"closed": True},
    }
    assert removed["gst_case_state"] == 1


def test_purge_clears_litigation_history_when_present(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 2,
        "history": {f"it:{PAN}:01:AY_2024_25": [{"ts": "05-Nov-2026 10:00",
                                                 "action": "closed"}],
                    f"it:{PAN_B}:01:AY_2024_25": [{"ts": "05-Nov-2026 10:00",
                                                   "action": "closed"}],
                    f"it:{PAN}:01:AY_2024_25#n1": [{"ts": "05-Nov-2026 10:00",
                                                    "action": "replied"}]},
    })
    doc, removed, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    hist = doc["settings"]["litigation"]["history"]
    assert list(hist) == [f"it:{PAN_B}:01:AY_2024_25"]
    assert removed["history"] == 2


def test_purge_works_on_schema1_store_document(env):
    """A store document exactly as ``LitigationStore._empty()`` writes it."""
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 1, "cases": {}, "docs": {}, "hearings": {},
        "matters": [{"id": "m_a", "client_pan": PAN, "client_name": "Sample Client",
                     "title": "A", "description": "", "created": ""}],
        "fee": [],
    })
    doc, removed, warnings = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    assert removed.get("matters") == 1
    assert doc["settings"]["litigation"]["matters"] == []
    assert warnings == []


def test_purge_clears_itat_cases_and_autofetch(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 2,
        "itat_cases": [
            {"id": "42", "client_pan": PAN, "appeal_number": "ITA 42"},
            {"id": "43", "client_pan": PAN_B, "appeal_number": "ITA 43"},
        ],
    })
    vault.update_setting("eproc_autofetch", {
        "enabled": True, "scope": "pan",
        "scope_pans": [PAN, PAN_B, f"GST:{GST_USER}"],
        "queue_remaining": [PAN_B, f"GST:{GST_USER}", PAN],
    })
    doc, removed, _ = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    lit = doc["settings"]["litigation"]
    assert [r["id"] for r in lit["itat_cases"]] == ["43"]
    auto = doc["settings"]["eproc_autofetch"]
    assert auto["scope_pans"] == [PAN_B]
    assert auto["queue_remaining"] == [PAN_B]
    assert auto["enabled"] is True
    assert removed["itat_cases"] == 1
    assert removed["autofetch_scope"] == 1


def test_purge_leaves_foreign_case_linked_to_deleted_matter_with_warning(env):
    _, root, vault, ids = env
    vault.update_setting("litigation", {
        "schema": 1,
        "cases": {f"it:{PAN_B}:01:AY_2024_25": {"closed": True, "matter_id": "m_a"}},
        "matters": [{"id": "m_a", "client_pan": PAN, "title": "A"}],
        "fee": [],
    })
    doc, _, warnings = purge_client_data(vault._get_raw(), _keys(vault, ids["a"]))
    assert f"it:{PAN_B}:01:AY_2024_25" in doc["settings"]["litigation"]["cases"]
    assert warnings and "different client" in warnings[0]


def test_purge_never_raises_on_empty_document():
    doc, removed, warnings = purge_client_data(
        {}, ClientKeys(assessee_id="missing", pan=PAN))
    assert doc == {}
    assert removed == {}
    assert warnings == []


# ---------------------------------------------------------------------------
# Step 4 — disk
# ---------------------------------------------------------------------------

def test_quarantine_moves_whole_folder_under_deleted_clients(env):
    _, root, vault, ids = env
    src = os.path.join(root, f"{PAN}-Sample Client", "AY_2024_25")
    os.makedirs(src)
    open(os.path.join(src, "26AS_SampleClient_2023-24.txt"), "w").close()
    now = datetime(2026, 11, 28, 10, 30, 0)
    out = handle_client_folders(root, [f"{PAN}-Sample Client"], now=now)
    assert len(out) == 1 and out[0].ok and out[0].action == "quarantined"
    assert not os.path.exists(os.path.join(root, f"{PAN}-Sample Client"))
    dest = os.path.join(root, "_Deleted Clients", f"{PAN}-Sample Client-20261128-103000")
    assert out[0].destination == dest
    assert os.path.isfile(os.path.join(dest, "AY_2024_25", "26AS_SampleClient_2023-24.txt"))


def test_quarantine_name_collision_appends_suffix(env):
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    now = datetime(2026, 11, 28, 10, 30, 0)
    taken = os.path.join(root, "_Deleted Clients", f"{PAN}-Sample Client-20261128-103000")
    os.makedirs(taken)
    out = handle_client_folders(root, [f"{PAN}-Sample Client"], now=now)
    assert out[0].ok
    assert out[0].destination.endswith(f"{PAN}-Sample Client-20261128-103000-2")


def test_handle_folders_refuses_unsafe_names(env):
    _, root, vault, ids = env
    victim = os.path.join(os.path.dirname(root), "victim")
    os.makedirs(victim)
    out = handle_client_folders(root, ["..", "/etc", "_Deleted Clients",
                                       os.path.join("..", "victim")])
    assert all(o.action == "failed" and not o.ok for o in out)
    assert os.path.isdir(victim)


def test_quarantine_ignores_symlink(env):
    _, root, vault, ids = env
    outside = os.path.join(os.path.dirname(root), "outside")
    os.makedirs(outside)
    link = os.path.join(root, f"{PAN}-Linked")
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    out = handle_client_folders(root, [f"{PAN}-Linked"])
    assert out[0].ok is False
    assert os.path.isdir(outside)


def test_quarantine_folder_is_not_matched_as_client():
    assert folder_matches("_Deleted Clients", PAN) is False
    assert folder_matches(f"{PAN}-Sample Client-20261128-103000", PAN) is True


def test_delete_mode_removes_folder(env):
    _, root, vault, ids = env
    folder = os.path.join(root, f"{PAN}-Sample Client")
    os.makedirs(os.path.join(folder, "AY_2024_25"))
    out = handle_client_folders(root, [f"{PAN}-Sample Client"], mode=MODE_DELETE)
    assert [o.action for o in out] == ["deleted"]
    assert not os.path.exists(folder)
    assert not os.path.exists(os.path.join(root, "_Deleted Clients"))


def test_missing_folder_is_skipped(env):
    _, root, vault, ids = env
    out = handle_client_folders(root, [f"{PAN}-Gone"])
    assert [o.action for o in out] == ["skipped"]


def test_handle_folders_rejects_unknown_mode(env):
    _, root, _, _ = env
    with pytest.raises(ValueError):
        handle_client_folders(root, [], mode="erase")


def test_failed_move_reports_and_leaves_folder(env, monkeypatch):
    _, root, vault, ids = env
    folder = os.path.join(root, f"{PAN}-Sample Client")
    os.makedirs(folder)

    def _boom(src, dst):
        raise PermissionError("locked by another program")

    monkeypatch.setattr("core.client_delete.shutil.move", _boom)
    out = handle_client_folders(root, [f"{PAN}-Sample Client"])
    assert out[0].ok is False and out[0].action == "failed"
    assert "locked by another program" in out[0].error
    assert os.path.isdir(folder)


# ---------------------------------------------------------------------------
# Step 5 — orchestrator
# ---------------------------------------------------------------------------

def test_single_delete_removes_matters_and_fees_for_that_pan_only(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    reports = delete_clients(vault, [ids["a"]], root=root)
    assert reports[0].roster_removed
    lit = vault.get_setting("litigation")
    assert [m["id"] for m in lit["matters"]] == ["m_b"]
    fee_matter_ids = {f["matter_id"] for f in lit["fee"]}
    assert fee_matter_ids <= {m["id"] for m in lit["matters"]}
    assert [a["id"] for a in vault._get_raw()["assessees"]] == [ids["b"], ids["c"]]


def test_single_delete_purges_case_doc_and_hearing_overrides(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    delete_clients(vault, [ids["a"]], root=root)
    lit = vault.get_setting("litigation")
    assert list(lit["cases"]) == [f"it:{PAN_B}:01:AY_2024_25"]
    assert list(lit["docs"]) == [f"it:{PAN_B}:01:AY_2024_25#n1"]
    assert list(lit["hearings"]) == [f"it:{PAN_B}:01:AY_2024_25"]


def test_gst_meta_folder_quarantined_and_no_longer_found(env):
    from ui.gst_proceedings_model import build_cases, iter_gst_roots
    _, root, vault, ids = env
    meta = {"index": 1, "notice_type": "DRC-01", "ref_id": "A",
            "issued_on": "01-Jan-2026", "due_date": "01-Feb-2026",
            "status": "Pending", "responded": False, "is_order": False,
            "files": ["notice-01/a.pdf"]}
    _write_meta(root, f"{GST_USER}-Sample Client", [meta])
    assert len(build_cases(root, [], today=date(2026, 1, 15))) == 1
    reports = delete_clients(vault, [ids["a"]], root=root,
                             now=datetime(2026, 11, 28, 10, 30, 0))
    assert reports[0].folders[0].action == "quarantined"
    assert build_cases(root, [], today=date(2026, 1, 15)) == []
    assert iter_gst_roots(root) == []
    dest = os.path.join(root, "_Deleted Clients",
                        f"{GST_USER}-Sample Client-20261128-103000",
                        "GST-Proceedings", "_meta.json")
    assert os.path.isfile(dest)


def test_it_eproc_folder_quarantined_and_no_longer_found(env):
    from ui.eproceedings_model import build_cases
    _, root, vault, ids = env
    proc = os.path.join(root, f"{PAN}-Sample Client", "AY_2024_25",
                        "e-Proceedings", "01_Scrutiny")
    os.makedirs(proc, exist_ok=True)
    assert len(build_cases(root, [{"pan": PAN, "name": "Sample Client"}])) == 1
    delete_clients(vault, [ids["a"]], root=root)
    assert build_cases(root, [{"pan": PAN, "name": "Sample Client"}]) == []
    assert not os.path.exists(os.path.join(root, f"{PAN}-Sample Client"))


def test_download_history_return_status_and_audit_purged(env):
    _, root, vault, ids = env
    for pan in (PAN, PAN_B):
        vault.record_download(pan, "AY_2025_26", "26as", "downloaded", "/x.pdf")
        vault.record_return_status(pan, "AY_2025_26", "Processed")
        vault.set_audit_applicable(pan, "AY_2025_26", True)
    delete_clients(vault, [ids["a"]], root=root)
    raw = vault._get_raw()
    assert PAN not in raw["download_history"]
    assert PAN not in raw["return_status_history"]
    assert PAN not in raw["audit_applicable"]
    assert PAN_B in raw["download_history"]


def test_bulk_delete_of_two_clients_leaves_third_untouched(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    vault.update_setting("litigation", {
        **vault.get_setting("litigation"),
        "matters": vault.get_setting("litigation")["matters"] + [
            {"id": "m_c", "client_pan": PAN_C, "title": "C matter"}],
        "fee": vault.get_setting("litigation")["fee"] + [
            {"id": "f_c1", "matter_id": "m_c", "amount": 1.0}],
    })
    vault.record_download(PAN_C, "AY_2025_26", "26as", "downloaded", "/c.pdf")
    os.makedirs(os.path.join(root, f"{PAN_C}-Third Client"))
    delete_clients(vault, [ids["a"], ids["b"]], root=root)
    raw = vault._get_raw()
    assert [a["id"] for a in raw["assessees"]] == [ids["c"]]
    lit = raw["settings"]["litigation"]
    assert [m["id"] for m in lit["matters"]] == ["m_c"]
    assert [f["id"] for f in lit["fee"]] == ["f_c1"]
    assert PAN_C in raw["download_history"]
    assert os.path.isdir(os.path.join(root, f"{PAN_C}-Third Client"))


def test_bulk_delete_saves_the_vault_once(env, monkeypatch):
    _, root, vault, ids = env
    _seed_litigation(vault)
    calls = []
    original = vault._save_raw

    def _counting(data):
        calls.append(1)
        original(data)

    monkeypatch.setattr(vault, "_save_raw", _counting)
    delete_clients(vault, [ids["a"], ids["b"]], root=root)
    assert len(calls) == 1


def test_permanent_delete_mode_removes_folder(env):
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    reports = delete_clients(vault, [ids["a"]], root=root, permanent=True)
    assert reports[0].folders[0].action == "deleted"
    assert not os.path.exists(os.path.join(root, f"{PAN}-Sample Client"))
    assert not os.path.exists(os.path.join(root, "_Deleted Clients"))


def test_folder_move_failure_is_reported_and_data_kept(env, monkeypatch):
    _, root, vault, ids = env
    _seed_litigation(vault)
    folder = os.path.join(root, f"{PAN}-Sample Client")
    os.makedirs(folder)

    def _boom(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr("core.client_delete.shutil.move", _boom)
    report = delete_clients(vault, [ids["a"]], root=root)[0]
    assert report.folders[0].action == "failed" and report.folders[0].ok is False
    assert report.warnings
    assert os.path.isdir(folder)
    assert ids["a"] not in [a["id"] for a in vault._get_raw()["assessees"]]


def test_noop_when_nothing_exists(env):
    _, root, vault, ids = env
    report = delete_clients(vault, [ids["c"]], root=root)[0]
    assert report.roster_removed
    assert "folders" not in report.removed
    assert report.warnings == []
    assert not os.path.exists(os.path.join(root, "_Deleted Clients"))


def test_second_run_is_noop(env):
    _, root, vault, ids = env
    _seed_litigation(vault)
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    first = delete_clients(vault, [ids["a"]], root=root)
    assert first[0].roster_removed
    before = sorted(os.listdir(os.path.join(root, "_Deleted Clients")))
    second = delete_clients(vault, [ids["a"]], root=root)
    assert second == []
    assert sorted(os.listdir(os.path.join(root, "_Deleted Clients"))) == before


def test_unknown_id_is_ignored(env):
    _, root, vault, ids = env
    assert delete_clients(vault, ["not-a-real-id"], root=root) == []


def test_delete_clients_rejects_conflicting_modes(env):
    _, root, vault, ids = env
    with pytest.raises(ValueError):
        delete_clients(vault, [ids["a"]], root=root, permanent=True, quarantine=False)


def test_gst_only_client_keyed_by_username(env):
    _, root, vault, ids = env
    # The GST-only client needs its own portal login: one login belongs to one
    # client (B-52), so it cannot reuse the login seeded on client A.
    own_user = "GSTLOGIN02"
    own_uid = f"gst:{own_user}:01"
    gst_id = vault.add_update_assessee(
        "GST Only", "", "", "", gst_username=own_user, gst_password="testpass",
        enable_income_tax=False, enable_gst=True, enable_tds=False)
    vault.update_setting("litigation", {
        "schema": 1,
        "cases": {own_uid: {"closed": True}},
        "matters": [{"id": "m_g", "client_pan": own_user, "title": "GST matter"}],
        "fee": [{"id": "f_g", "matter_id": "m_g"}],
    })
    _write_meta(root, f"{own_user}-GST Only",
                [{"index": 1, "ref_id": "A", "issued_on": "01-Jan-2026"}])
    report = delete_clients(vault, [gst_id], root=root)[0]
    assert report.roster_removed
    lit = vault.get_setting("litigation")
    assert lit["cases"] == {} and lit["matters"] == [] and lit["fee"] == []
    assert not os.path.exists(os.path.join(root, f"{own_user}-GST Only"))


def test_folder_belonging_to_child_pan_left_untouched(env):
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}2-Other Client"))
    delete_clients(vault, [ids["a"]], root=root)
    assert os.path.isdir(os.path.join(root, f"{PAN}2-Other Client"))


def test_result_message_lists_quarantine_path(env):
    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    reports = delete_clients(vault, [ids["a"]], root=root)
    title, body, warned = result_message(reports)
    assert "1 client deleted" in title
    assert "_Deleted Clients" in body
    assert warned is False


# ---------------------------------------------------------------------------
# Log store
# ---------------------------------------------------------------------------

def test_log_store_delete_pops_pan(tmp_path):
    from ui.log_history import LogStore
    store = LogStore()
    store._path = str(tmp_path / "log_history.json")
    store.record(PAN, "AY_2025_26", "downloaded")
    store.record(PAN_B, "AY_2025_26", "downloaded")
    assert store.delete(PAN) is True
    with open(store._path, encoding="utf-8") as handle:
        data = json.load(handle)
    assert PAN not in data and PAN_B in data
    assert store.delete(PAN) is False


def test_delete_clients_clears_log_history(env, tmp_path):
    from ui.log_history import LogStore
    _, root, vault, ids = env
    store = LogStore()
    store._path = str(tmp_path / "log_history.json")
    store.record(PAN, "AY_2025_26", "downloaded")
    store.record(PAN_B, "AY_2025_26", "downloaded")
    report = delete_clients(vault, [ids["a"]], root=root, log_store=store)[0]
    assert report.removed.get("log_history") == 1
    with open(store._path, encoding="utf-8") as handle:
        data = json.load(handle)
    assert PAN not in data and PAN_B in data


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------

def test_delete_clients_confirm_dialog_reports_counts_and_mode(env, qapp):
    from ui.dialogs import DeleteClientsConfirmDialog
    _, root, vault, ids = env
    _seed_litigation(vault)
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    from core.client_delete import client_inventories
    invs = client_inventories(vault, [ids["a"]], root=root)
    dlg = DeleteClientsConfirmDialog(None, invs, root=root)
    try:
        text = " ".join(
            lbl.text() for lbl in dlg.findChildren(type(dlg._warning_lbl)))
        assert "Sample Client" in text
        assert PAN in text
        assert "Matters: 1 (2 fee entries)" in text
        assert "Case updates: 1" in text
        assert "will be moved out of the way" in text
        assert dlg.mode == MODE_QUARANTINE
        assert dlg._delete_btn.isEnabled()

        dlg._permanent_cb.setChecked(True)
        assert dlg.mode == MODE_DELETE
        assert dlg._delete_btn.isEnabled() is False
        assert "cannot be undone" in text or "cannot be undone" in dlg._warning_lbl.text()
        assert dlg._confirm_cb.isVisibleTo(dlg)
        dlg._confirm_cb.setChecked(True)
        assert dlg._delete_btn.isEnabled()
        assert "erased permanently" in dlg.folder_action_text()
    finally:
        dlg.deleteLater()


def test_dialog_shows_only_first_eight_clients(env, qapp):
    from ui.dialogs import DeleteClientsConfirmDialog
    _, root, vault, ids = env
    from core.client_delete import ClientInventory, client_keys
    rows = [ClientInventory(keys=ClientKeys(assessee_id=str(n),
                                            name=f"Client {n}")) for n in range(10)]
    dlg = DeleteClientsConfirmDialog(None, rows, root=root)
    try:
        labels = [lbl.text() for lbl in dlg.findChildren(type(dlg._warning_lbl))]
        assert "Client 0" in labels and "Client 7" in labels
        assert "Client 8" not in labels
        assert any("and 2 more" in text for text in labels)
    finally:
        dlg.deleteLater()


# ---------------------------------------------------------------------------
# app.py — the three delete paths share one helper
# ---------------------------------------------------------------------------

def test_app_delete_helper_runs_shared_cascade(env, qapp, monkeypatch):
    """``AayDocCapioApp._delete_clients`` deletes through the cascade, moves
    the folder, drops the selection and refreshes the grid."""
    import types
    import app as app_mod

    _, root, vault, ids = env
    os.makedirs(os.path.join(root, f"{PAN}-Sample Client"))
    seen = {}

    class _FakeDialog:
        def __init__(self, parent, rows, dialog_root):
            seen["rows"] = len(rows)
            seen["root"] = dialog_root
            self.permanent = False

        def exec(self):
            return 1  # QDialog.Accepted

    monkeypatch.setattr(app_mod, "DeleteClientsConfirmDialog", _FakeDialog)
    monkeypatch.setattr(app_mod.QMessageBox, "information",
                        lambda *a, **k: seen.setdefault("info", a[2]))
    monkeypatch.setattr(app_mod.QMessageBox, "warning",
                        lambda *a, **k: seen.setdefault("warn", a[2]))

    inst = types.SimpleNamespace()
    inst._delete_clients = app_mod.AayDocCapioApp._delete_clients.__get__(inst)
    inst.chosen_output_root = (
        app_mod.AayDocCapioApp.chosen_output_root.__get__(inst))
    inst.vault = vault
    inst.dir_lbl = types.SimpleNamespace(text=lambda: root)
    inst.log_store = None
    inst.selected_ids = {ids["a"], ids["b"]}
    inst._checkbox_map = {ids["a"]: None, ids["b"]: None}
    inst.log = lambda *_: None
    inst.refresh_grid = lambda: seen.setdefault("grid", True)
    inst._update_count = lambda: seen.setdefault("count", True)
    inst._refresh_open_follow_views = lambda: seen.setdefault("views", True)

    inst._delete_clients([ids["a"]])

    scored = {r.get("pan") for r in vault.get_all_assessees()}
    assert PAN not in scored                # deleted
    assert {PAN_B, PAN_C} <= scored          # others untouched
    assert ids["a"] not in inst.selected_ids
    assert ids["a"] not in inst._checkbox_map
    assert seen["rows"] == 1 and seen["root"] == root
    assert not os.path.isdir(os.path.join(root, f"{PAN}-Sample Client"))
    quarantine = os.path.join(root, "_Deleted Clients")
    assert any(PAN in name for name in os.listdir(quarantine))
    assert seen.get("grid") and seen.get("views")
    assert "Sample Client" in seen.get("info", "")


def test_app_delete_helper_cancel_keeps_everything(env, qapp, monkeypatch):
    import types
    import app as app_mod

    _, root, vault, ids = env

    class _Cancel:
        def __init__(self, *a, **k):
            self.permanent = False

        def exec(self):
            return 0  # rejected

    monkeypatch.setattr(app_mod, "DeleteClientsConfirmDialog", _Cancel)
    inst = types.SimpleNamespace()
    inst._delete_clients = app_mod.AayDocCapioApp._delete_clients.__get__(inst)
    inst.chosen_output_root = (
        app_mod.AayDocCapioApp.chosen_output_root.__get__(inst))
    inst.vault = vault
    inst.dir_lbl = types.SimpleNamespace(text=lambda: root)
    inst.log_store = None
    inst.selected_ids = {ids["a"]}
    inst._checkbox_map = {}
    inst.log = lambda *_: None
    inst.refresh_grid = lambda: None
    inst._update_count = lambda: None
    inst._refresh_open_follow_views = lambda: None

    inst._delete_clients([ids["a"]])

    assert PAN in {r.get("pan") for r in vault.get_all_assessees()}
    assert ids["a"] in inst.selected_ids


def test_app_delete_helpers_are_thin_wrappers():
    import inspect
    import app as app_mod

    source = inspect.getsource(app_mod.AayDocCapioApp.delete_assessee)
    assert "_delete_clients" in source
    assert "vault.delete_assessee" not in source
    source = inspect.getsource(app_mod.AayDocCapioApp.delete_selected)
    assert "_delete_clients" in source
