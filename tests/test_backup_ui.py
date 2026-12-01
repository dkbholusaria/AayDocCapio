"""Offscreen smoke tests for the Backup & Restore UI (F-19 / #19).

Builds the Settings-hub widget, the settings dialog and the restore dialog
against a throwaway vault and app-data folder, checks the status wording and
that saving settings round-trips. No real client data is used.

Run with:
    .venv/bin/python -m pytest tests/test_backup_ui.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytestmark = pytest.mark.gui

from backup.settings import BackupSettings


class FakeVault:
    def __init__(self):
        self.settings = {}

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def update_setting(self, key, value):
        self.settings[key] = value

    def _get_raw(self):
        return {"download_history": {}}

    def get_all_assessees(self):
        return [{"pan": "AABCP1234F", "name": "Sample Client"}]


class FakeWindow:
    _batch_task = None
    _eproc_auto_running = False


@pytest.fixture
def service(qapp, tmp_path):
    from ui.backup import BackupService

    vault = FakeVault()
    vault.settings["backup"] = {
        "destination": str(tmp_path / "backup-drive"),
        "enabled": False,
        "frequency": "manual",
    }
    return BackupService(FakeWindow(), vault)


def test_section_shows_status_rows(service):
    from ui.backup import BackupSection

    section = BackupSection(service)
    texts = [label.text() for label in section._value_labels.values()]
    assert any("not run yet" in text or "never" in text for text in texts)
    assert any("backup-drive" in text for text in texts)


def test_status_uses_the_configured_destination(service):
    rows = dict(service.status())
    assert rows["Destination"].endswith("backup-drive")
    assert rows["Next run"] == "Not scheduled"


def test_saving_settings_round_trips(service):
    settings = BackupSettings(
        destination=service.settings.destination,
        enabled=True,
        frequency="daily",
        run_time="22:30",
        include_logs=True,
    )
    saved = service.update_settings(settings)
    assert saved.frequency == "daily" and saved.include_logs
    assert service.settings.next_run_at  # refreshed for an enabled schedule
    assert service.vault.get_setting("backup")["run_time"] == "22:30"


def test_settings_dialog_saves_and_rejects_bad_values(service, monkeypatch):
    from ui.backup import BackupSettingsDialog

    dialog = BackupSettingsDialog(service)
    dialog.enabled.setChecked(True)
    dialog.destination.setText("")
    dialog.frequency.setCurrentIndex(dialog.frequency.findData("daily"))

    warnings = []
    monkeypatch.setattr(
        "ui.backup.QMessageBox.warning",
        lambda *args, **kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    dialog._save()
    assert warnings and "backup folder" in warnings[0]

    dialog.destination.setText(str(service.settings.destination))
    dialog._save()
    assert service.settings.enabled
    assert service.settings.frequency == "daily"


def test_restore_dialog_lists_a_snapshot(service, tmp_path):
    from backup.engine import BackupEngine, BackupJob
    from ui.backup import RestoreDialog

    app_dir = tmp_path / "appdata"
    app_dir.mkdir()
    (app_dir / "tax_vault.json").write_text('{"assessees": []}')
    docs = tmp_path / "docs"
    (docs / "AABCP1234F-Sample Client" / "26AS").mkdir(parents=True)
    (docs / "AABCP1234F-Sample Client" / "26AS" / "26AS_SampleClient_2023-24.txt").write_text("x")

    engine = BackupEngine(
        BackupJob(
            settings=service.settings,
            app_dir=app_dir,
            documents_root=docs,
            app_version="9.9.9",
        )
    )
    result = engine.run()
    assert result.ok

    dialog = RestoreDialog(service)
    dialog._load()
    assert dialog.table.rowCount() == 1
    assert "snapshot" in dialog.summary.text() or "to restore" in dialog.summary.text()
    assert dialog.ok_button.isEnabled()


def test_purge_preview_and_verify_wording(service, tmp_path):
    assert "no backup repository" in service.verify_latest().lower()
    assert service.purge_preview() is None


def test_service_refuses_to_start_without_a_destination(qapp, tmp_path):
    from ui.backup import BackupService

    vault = FakeVault()
    vault.settings["backup"] = {"destination": ""}
    service = BackupService(FakeWindow(), vault)
    assert service.start_backup(interactive=False) is False
