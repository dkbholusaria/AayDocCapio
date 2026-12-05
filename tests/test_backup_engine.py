"""Tests for the backup engine (F-19 / #19).

Each test builds a small synthetic app-data folder plus a client document
folder, runs the engine against a temporary destination, and inspects the
repository. Covers the first full backup, incremental runs, deletion
tombstones, no-change skips, cancellation, failing destinations, retention and
restore-ready output. All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_engine.py -q
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.archive import extract_to, read_manifest
from backup.engine import BackupEngine, BackupError, BackupJob, ProgressReporter
from backup.repository import Repository
from backup.settings import BackupSettings

VAULT = '{"assessees": [{"pan": "AABCP1234F", "name": "Sample Client"}], "settings": {}}'
CLIENT = "AABCP1234F-Sample Client"


@pytest.fixture
def workspace(tmp_path):
    app = tmp_path / "appdata"
    app.mkdir()
    (app / "tax_vault.json").write_text(VAULT)
    (app / "assessment_years.json").write_text("[]")
    docs = tmp_path / "downloads"
    for sub, name in (
        ("26AS", "26AS_SampleClient_2023-24.txt"),
        ("AIS-TIS", "AIS_SampleClient_2023-24.pdf"),
    ):
        folder = docs / CLIENT / sub
        folder.mkdir(parents=True)
        (folder / name).write_text(f"synthetic {name}")
    return {"app": app, "docs": docs, "dest": tmp_path / "backup-drive"}


def run(workspace, **settings_kwargs):
    settings = BackupSettings(
        destination=str(workspace["dest"]),
        include_documents=True,
        **settings_kwargs,
    )
    job = BackupJob(
        settings=settings,
        app_dir=workspace["app"],
        documents_root=workspace["docs"],
        app_version="9.9.9",
    )
    return BackupEngine(job).run()


def committed(workspace):
    return Repository(workspace["dest"]).load_catalog().snapshots


# -- first run ------------------------------------------------------------


def test_first_backup_is_full_and_restorable(workspace):
    result = run(workspace)

    assert result.ok and result.backup_type == "full"
    assert result.file_count == 4
    assert result.file_count == result.changed_files
    records = committed(workspace)
    assert len(records) == 1 and records[0].backup_type == "full"
    assert records[0].sequence == 1 and records[0].chain_id == records[0].snapshot_id
    assert records[0].client_count == 1 and records[0].document_count == 2

    repo = Repository(workspace["dest"])
    manifest = repo.manifest(records[0])
    assert manifest.app_version == "9.9.9"
    assert manifest.roots["appdata"].endswith("appdata")

    out = workspace["app"].parent / "restored"
    extract_to(repo.snapshot_path(records[0].filename), out)
    assert (out / "appdata" / "tax_vault.json").read_text() == VAULT
    assert (out / f"documents/{CLIENT}/26AS/26AS_SampleClient_2023-24.txt").is_file()


def test_second_run_is_incremental_and_only_carries_changes(workspace):
    run(workspace)
    (workspace["app"] / "log_history.json").write_text('[{"type": "note"}]')

    result = run(workspace)

    assert result.ok and result.backup_type == "incremental"
    assert result.changed_files == 1
    records = committed(workspace)
    assert len(records) == 2
    latest = records[-1]
    assert latest.sequence == 2
    assert latest.base_full_id == records[0].snapshot_id
    assert latest.parent_snapshot_id == records[0].snapshot_id
    manifest = Repository(workspace["dest"]).manifest(latest)
    assert [f.relpath for f in manifest.files] == ["appdata/log_history.json"]


def test_deleted_file_becomes_a_tombstone(workspace):
    run(workspace)
    target = workspace["docs"] / CLIENT / "AIS-TIS" / "AIS_SampleClient_2023-24.pdf"
    target.unlink()

    result = run(workspace)

    assert result.deleted_files == 1
    manifest = Repository(workspace["dest"]).manifest(committed(workspace)[-1])
    assert manifest.deletions == [f"documents/{CLIENT}/AIS-TIS/AIS_SampleClient_2023-24.pdf"]
    assert all("AIS_SampleClient" not in f.relpath for f in manifest.files)


def test_touched_but_identical_file_is_not_an_incremental(workspace):
    run(workspace)
    vault = workspace["app"] / "tax_vault.json"
    stat = vault.stat()
    os.utime(vault, (stat.st_atime + 50, stat.st_mtime + 50))

    result = run(workspace)

    assert result.skipped
    assert "Nothing has changed" in result.message
    assert len(committed(workspace)) == 1


def test_nothing_to_do_after_a_full_backup(workspace):
    run(workspace)
    result = run(workspace)
    assert result.skipped and result.ok
    assert len(committed(workspace)) == 1


# -- full-backup triggers -------------------------------------------------


def test_forced_full_starts_a_new_chain(workspace):
    run(workspace)
    (workspace["app"] / "log_history.json").write_text("[]")

    settings = BackupSettings(destination=str(workspace["dest"]))
    job = BackupJob(
        settings=settings,
        app_dir=workspace["app"],
        documents_root=workspace["docs"],
        forced_full=True,
    )
    result = BackupEngine(job).run()

    assert result.backup_type == "full"
    records = committed(workspace)
    assert len(records) == 2
    assert records[-1].chain_id == records[-1].snapshot_id != records[0].chain_id


def test_full_interval_forces_a_new_chain(workspace):
    run(workspace, full_every_n=2)
    for index in range(3):
        (workspace["app"] / "log_history.json").write_text(f'[{{"n": {index}}}]')
        result = run(workspace, full_every_n=2)
    assert result.backup_type == "full"
    assert "interval" in result.reason


# -- safety ---------------------------------------------------------------


def test_missing_destination_fails_without_writing(workspace):
    blocked = workspace["dest"]
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("not a folder")
    settings = BackupSettings(destination=str(blocked))
    job = BackupJob(settings=settings, app_dir=workspace["app"], documents_root=workspace["docs"])
    with pytest.raises(BackupError) as excinfo:
        BackupEngine(job).run()
    assert "backup folder" in str(excinfo.value)


def test_no_destination_is_a_clear_error(workspace):
    job = BackupJob(settings=BackupSettings(), app_dir=workspace["app"], documents_root=None)
    with pytest.raises(BackupError) as excinfo:
        BackupEngine(job).run()
    assert "Choose a backup location" in str(excinfo.value)


def test_failure_while_writing_keeps_the_previous_snapshot(workspace, monkeypatch):
    run(workspace)
    before = committed(workspace)
    (workspace["app"] / "log_history.json").write_text("[]")

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("backup.archive.os.replace", boom)
    with pytest.raises(BackupError):
        run(workspace)

    after = committed(workspace)
    assert [s.snapshot_id for s in after] == [s.snapshot_id for s in before]
    repo = Repository(workspace["dest"])
    assert not list(repo.snapshots_dir.glob("*.partial"))
    assert not list(repo.snapshots_dir.glob("*.inc.*"))


def test_cancellation_leaves_the_repository_untouched(workspace):
    run(workspace)
    (workspace["app"] / "log_history.json").write_text("[]")

    settings = BackupSettings(destination=str(workspace["dest"]))
    reporter = ProgressReporter(cancel_check=lambda: True)
    job = BackupJob(settings=settings, app_dir=workspace["app"], documents_root=workspace["docs"])
    result = BackupEngine(job, reporter).run()

    assert result.cancelled and not result.ok
    assert len(committed(workspace)) == 1


def test_second_writer_is_refused_while_locked(workspace):
    from backup.lock import RepositoryLock

    repo = Repository(workspace["dest"]).ensure()
    with RepositoryLock(repo.path, purpose="restore"):
        with pytest.raises(BackupError) as excinfo:
            run(workspace)
    assert "busy" in str(excinfo.value)


def test_progress_is_reported(workspace):
    events = []
    settings = BackupSettings(destination=str(workspace["dest"]))
    reporter = ProgressReporter(on_progress=lambda *args: events.append(args))
    job = BackupJob(settings=settings, app_dir=workspace["app"], documents_root=workspace["docs"])
    BackupEngine(job, reporter).run()

    phases = {event[0] for event in events}
    assert {"Collecting", "Comparing", "Writing", "Finishing"} <= phases


# -- retention ------------------------------------------------------------


def test_retention_keeps_only_the_newest_chains(workspace):
    def full_run(**kwargs):
        settings = BackupSettings(destination=str(workspace["dest"]), **kwargs)
        job = BackupJob(
            settings=settings,
            app_dir=workspace["app"],
            documents_root=workspace["docs"],
            forced_full=True,
        )
        return BackupEngine(job).run()

    full_run(keep_chains=1)
    for index in range(2):
        (workspace["app"] / "log_history.json").write_text(f'[{{"gen": {index}}}]')
        result = full_run(keep_chains=1)

    records = committed(workspace)
    assert len(records) == 1
    assert records[0].snapshot_id == result.snapshot_id
    assert result.purge is not None and result.purge.delete_chain_ids
    assert len(list(Repository(workspace["dest"]).snapshots_dir.glob("*.adcbak"))) == 1


def test_log_line_is_written_without_paths_or_secrets(workspace):
    run(workspace)
    line = Repository(workspace["dest"]).last_log_line()
    assert " ok full " in line
    assert str(workspace["app"]) not in line
    assert "AABCP1234F" not in line


def test_manifest_excludes_the_destination(workspace):
    # Put the repository *inside* the documents root: it must not back itself up.
    workspace["dest"] = workspace["docs"] / "backup-drive"
    run(workspace)
    (workspace["app"] / "log_history.json").write_text("[]")
    run(workspace)

    repo = Repository(workspace["dest"])
    for record in committed(workspace):
        manifest = repo.manifest(record)
        assert all("backup-drive" not in f.relpath for f in manifest.files)
