"""Tests for backup settings persistence and vault-derived inputs (F-19 / #19).

Uses a tiny stand-in vault so the tests never touch the real vault file. All
client data is placeholder data.

Run with:
    .venv/bin/python -m pytest tests/test_backup_store.py -q
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backup.settings import BackupSettings
from backup.store import (
    client_folders_from_history,
    known_client_folders,
    load_settings,
    resolve_documents_root,
    save_settings,
)

CLIENT = "AABCP1234F-Sample Client"


class FakeVault:
    def __init__(self, settings=None, history=None, clients=None):
        self.settings = dict(settings or {})
        self.history = dict(history or {})
        self.clients = list(clients or [])

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def update_setting(self, key, value):
        self.settings[key] = value

    def _get_raw(self):
        return {"download_history": self.history}

    def get_all_assessees(self):
        return self.clients


def test_defaults_when_nothing_is_stored():
    assert load_settings(FakeVault()) == BackupSettings()


def test_round_trip_through_the_vault():
    vault = FakeVault()
    saved = save_settings(vault, BackupSettings(destination="/backup", keep_chains=2))
    loaded = load_settings(vault)
    assert loaded.destination == "/backup" and loaded.keep_chains == 2
    assert saved.max_age_days == 90


def test_save_refreshes_the_next_run_for_an_enabled_schedule():
    vault = FakeVault()
    saved = save_settings(
        vault,
        BackupSettings(destination="/backup", enabled=True, frequency="daily"),
    )
    assert saved.next_run_at.startswith("20")


def test_damaged_stored_settings_fall_back_to_defaults():
    vault = FakeVault(settings={"backup": "not a dict"})
    assert load_settings(vault) == BackupSettings()
    vault.settings["backup"] = {"keep_chains": None, "frequency": 42}
    assert load_settings(vault).keep_chains == 3


def test_client_folders_are_extracted_from_history_paths():
    history = {
        "AABCP1234F": {
            "AY 2025-26": {
                "26AS": {"path": "/downloads/AABCP1234F-Sample Client/AY_2025-26", "status": "ok"},
            }
        }
    }
    assert client_folders_from_history(history) == [CLIENT]


def test_history_with_legacy_shape_and_windows_paths():
    history = {"AABCP1234F": {"AY 2025-26": {"path": r"C:\Users\CA\Downloads\AABCP1234F-Sample Client\AY_2025-26"}}}
    assert client_folders_from_history(history) == [CLIENT]


def test_known_folders_include_live_clients_without_history():
    vault = FakeVault(clients=[{"pan": "AABCP1234F", "name": "Sample Client"}])
    assert known_client_folders(vault) == [CLIENT]


def test_known_folders_tolerate_a_broken_vault():
    class Broken:
        def _get_raw(self):
            raise RuntimeError("corrupt")

        def get_all_assessees(self):
            raise RuntimeError("corrupt")

    assert known_client_folders(Broken()) == []


def test_documents_root_prefers_the_stored_setting(tmp_path):
    vault = FakeVault(settings={"download_root_dir": str(tmp_path / "custom")})
    assert resolve_documents_root(vault, tmp_path / "default") == tmp_path / "custom"


def test_documents_root_falls_back_to_the_default(tmp_path):
    assert resolve_documents_root(FakeVault(), tmp_path / "default") == tmp_path / "default"
    assert resolve_documents_root(FakeVault(), None) is None
