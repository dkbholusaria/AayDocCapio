"""Regression tests for malformed local data files (#62)."""

import json
import types

import app as appmod
from vault import VaultManager


def _vault(tmp_path):
    return VaultManager(vault_path=str(tmp_path / "tax_vault.json"))


def test_vault_skips_bad_assessee_entries_instead_of_crashing(tmp_path):
    vault_file = tmp_path / "tax_vault.json"
    vault_file.write_text(json.dumps({
        "assessees": [
            None,
            "not-a-client",
            {"id": "1", "name": "Sample Client", "pan": "AABCP1234F",
             "dob": "01-01-1990", "password": ""},
        ],
        "settings": {},
    }), encoding="utf-8")

    vault = _vault(tmp_path)
    clients = vault.get_all_assessees()

    assert len(clients) == 1
    assert clients[0]["pan"] == "AABCP1234F"


def test_vault_preserves_an_unreadable_file_instead_of_overwriting(tmp_path):
    vault_file = tmp_path / "tax_vault.json"
    vault_file.write_text("{not valid json", encoding="utf-8")

    vault = _vault(tmp_path)

    assert vault.get_all_assessees() == []
    assert not vault_file.exists()
    kept = list(tmp_path.glob("tax_vault.json.corrupt-*"))
    assert len(kept) == 1


def test_year_list_recovers_or_skips_bad_entries(tmp_path):
    path = tmp_path / "assessment_years.json"
    path.write_text(json.dumps([
        None,
        {"enabled": True, "year": {"AY": "2025-26", "FY": "2024-25"}},
        {"label": "AY 2024-25 (FY 2023-24)", "enabled": True, "year": "not-a-dict"},
    ]), encoding="utf-8")
    fake = types.SimpleNamespace(_ay_json_path=lambda: str(path))

    entries = appmod.AayDocCapioApp._load_ay_list(fake)

    labels = [entry["label"] for entry in entries]
    assert "AY 2025-26 (FY 2024-25)" in labels
    assert "AY 2024-25 (FY 2023-24)" in labels
    assert all(isinstance(entry.get("year"), dict) for entry in entries)


def test_manage_years_dialog_skips_bad_entries(tmp_path, qapp):
    from ui.dialogs import ManageYearsDialog

    path = tmp_path / "assessment_years.json"
    path.write_text(json.dumps([
        None,
        {"label": "AY 2024-25 (FY 2023-24)", "enabled": True,
         "year": {"AY": "2024-25", "FY": "2023-24"}},
    ]), encoding="utf-8")

    dialog = ManageYearsDialog(None, str(path), lambda: None)
    try:
        assert [entry["label"] for entry, _ in dialog._checkboxes] == [
            "AY 2024-25 (FY 2023-24)"]
    finally:
        dialog.close()
