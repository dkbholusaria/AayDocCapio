"""Tests for restore (F-19 / #19).

Builds real backups with the engine, then restores them into fresh folders:
full restores, chained incrementals, scope filtering, conflict preview, corrupt
archives, tombstones and the pre-restore safety hook. All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_restore.py -q
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.engine import BackupEngine, BackupJob
from backup.repository import Repository, RepositoryError
from backup.restore import RestoreError, RestoreOptions, build_plan, restore
from backup.settings import BackupSettings

VAULT = '{"assessees": [{"pan": "AABCP1234F", "name": "Sample Client"}]}'
CLIENT = "AABCP1234F-Sample Client"


@pytest.fixture
def setup(tmp_path):
    app = tmp_path / "appdata"
    app.mkdir()
    (app / "tax_vault.json").write_text(VAULT)
    (app / "assessment_years.json").write_text("[]")
    docs = tmp_path / "downloads"
    folder = docs / CLIENT / "26AS"
    folder.mkdir(parents=True)
    (folder / "26AS_SampleClient_2023-24.txt").write_text("synthetic 26AS")
    return {"app": app, "docs": docs, "dest": tmp_path / "backup-drive"}


def backup(setup, **kwargs):
    settings = BackupSettings(destination=str(setup["dest"]), include_documents=True, **kwargs)
    job = BackupJob(settings=settings, app_dir=setup["app"], documents_root=setup["docs"])
    return BackupEngine(job).run()


def repo_of(setup):
    return Repository(setup["dest"])


def test_restore_full_into_a_clean_installation(setup, tmp_path):
    result = backup(setup)
    new_app = tmp_path / "clean-app"
    new_docs = tmp_path / "clean-docs"

    restored = restore(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, app_dir=new_app, documents_root=new_docs),
    )

    assert restored.ok and restored.restored_files == 3
    assert (new_app / "tax_vault.json").read_text() == VAULT
    assert (new_docs / CLIENT / "26AS" / "26AS_SampleClient_2023-24.txt").is_file()


def test_restore_newest_applies_the_whole_chain(setup, tmp_path):
    backup(setup)
    (setup["app"] / "log_history.json").write_text('[{"gen": 1}]')
    second = backup(setup)
    assert second.backup_type == "incremental"

    new_app = tmp_path / "clean-app"
    restored = restore(
        repo_of(setup),
        RestoreOptions(app_dir=new_app, documents_root=tmp_path / "d"),
    )

    assert restored.ok
    assert (new_app / "log_history.json").read_text() == '[{"gen": 1}]'
    assert (new_app / "tax_vault.json").read_text() == VAULT


def test_restore_honours_tombstones(setup, tmp_path):
    backup(setup)
    doomed = setup["docs"] / CLIENT / "26AS" / "26AS_SampleClient_2023-24.txt"
    doomed.unlink()
    (setup["app"] / "log_history.json").write_text("[]")
    backup(setup)

    new_docs = tmp_path / "clean-docs"
    restored = restore(
        repo_of(setup),
        RestoreOptions(app_dir=tmp_path / "a", documents_root=new_docs),
    )

    assert restored.ok
    assert not (new_docs / CLIENT / "26AS" / "26AS_SampleClient_2023-24.txt").exists()
    assert (tmp_path / "a" / "log_history.json").exists()


def test_settings_only_leaves_documents_alone(setup, tmp_path):
    result = backup(setup)
    new_app = tmp_path / "clean-app"
    new_docs = tmp_path / "clean-docs"

    restored = restore(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, scope="settings", app_dir=new_app, documents_root=new_docs),
    )

    assert restored.ok
    assert (new_app / "tax_vault.json").exists()
    assert not new_docs.exists() or not any(new_docs.rglob("*.txt"))


def test_documents_only_leaves_settings_alone(setup, tmp_path):
    result = backup(setup)
    new_app = tmp_path / "clean-app"
    new_docs = tmp_path / "clean-docs"

    restored = restore(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, scope="documents", app_dir=new_app, documents_root=new_docs),
    )

    assert restored.ok
    assert not (new_app / "tax_vault.json").exists()
    assert (new_docs / CLIENT / "26AS" / "26AS_SampleClient_2023-24.txt").exists()


def test_plan_lists_conflicts_and_counts(setup, tmp_path):
    result = backup(setup)
    target_app = tmp_path / "existing-app"
    target_app.mkdir()
    (target_app / "tax_vault.json").write_text("old contents")

    plan = build_plan(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, app_dir=target_app, documents_root=tmp_path / "d"),
    )

    assert plan.file_count == 3
    assert plan.document_count == 1
    assert any("tax_vault.json" in c for c in plan.conflicts)
    assert plan.needed_bytes > plan.total_bytes
    assert plan.chain == [result.snapshot_id]


def test_plan_for_unknown_snapshot_is_refused(setup):
    backup(setup)
    with pytest.raises(RestoreError) as excinfo:
        build_plan(repo_of(setup), RestoreOptions(snapshot_id="missing", app_dir=setup["app"], documents_root=setup["docs"]))
    assert "incomplete" in str(excinfo.value) or "unknown" in str(excinfo.value)


def test_corrupt_archive_is_refused_before_anything_is_written(setup, tmp_path):
    result = backup(setup)
    repo = repo_of(setup)
    record = repo.load_catalog().get(result.snapshot_id)
    path = repo.snapshot_path(record.filename)
    path.write_bytes(path.read_bytes()[:50])

    target_app = tmp_path / "existing-app"
    target_app.mkdir()
    (target_app / "tax_vault.json").write_text("must survive")

    with pytest.raises(RestoreError) as excinfo:
        build_plan(repo, RestoreOptions(snapshot_id=result.snapshot_id, app_dir=target_app, documents_root=tmp_path / "d"))
    assert "verification" in str(excinfo.value)
    assert (target_app / "tax_vault.json").read_text() == "must survive"


def test_safety_backup_runs_before_applying(setup, tmp_path):
    result = backup(setup)
    calls = []

    restored = restore(
        repo_of(setup),
        RestoreOptions(
            snapshot_id=result.snapshot_id,
            app_dir=tmp_path / "a",
            documents_root=tmp_path / "d",
            safety_backup=lambda: calls.append("ran"),
        ),
    )

    assert restored.ok and calls == ["ran"]


def test_failed_safety_backup_changes_nothing(setup, tmp_path):
    result = backup(setup)
    target_app = tmp_path / "existing-app"
    target_app.mkdir()
    (target_app / "tax_vault.json").write_text("must survive")

    def boom():
        raise RuntimeError("no space")

    with pytest.raises(RestoreError) as excinfo:
        restore(
            repo_of(setup),
            RestoreOptions(
                snapshot_id=result.snapshot_id,
                app_dir=target_app,
                documents_root=tmp_path / "d",
                safety_backup=boom,
            ),
        )
    assert "safety backup" in str(excinfo.value)
    assert (target_app / "tax_vault.json").read_text() == "must survive"


def test_cancel_before_apply_keeps_current_data(setup, tmp_path):
    result = backup(setup)
    target_app = tmp_path / "existing-app"
    target_app.mkdir()
    (target_app / "tax_vault.json").write_text("must survive")

    restored = restore(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, app_dir=target_app, documents_root=tmp_path / "d"),
        cancel_check=lambda: True,
    )

    assert restored.cancelled and not restored.ok
    assert (target_app / "tax_vault.json").read_text() == "must survive"


def test_missing_documents_root_is_a_clear_error(setup):
    result = backup(setup)
    with pytest.raises(RestoreError) as excinfo:
        build_plan(repo_of(setup), RestoreOptions(snapshot_id=result.snapshot_id, scope="documents"))
    assert "documents" in str(excinfo.value)


def test_unknown_scope_is_refused(setup):
    result = backup(setup)
    with pytest.raises(RestoreError):
        build_plan(repo_of(setup), RestoreOptions(snapshot_id=result.snapshot_id, scope="everything"))


def test_restore_keeps_a_copy_of_replaced_files(setup, tmp_path):
    result = backup(setup)
    target_app = tmp_path / "existing-app"
    target_app.mkdir()
    (target_app / "tax_vault.json").write_text("older copy")

    restore(
        repo_of(setup),
        RestoreOptions(snapshot_id=result.snapshot_id, app_dir=target_app, documents_root=tmp_path / "d"),
    )

    assert (target_app / "tax_vault.json").read_text() == VAULT
    assert (target_app / "tax_vault.json.pre-restore").read_text() == "older copy"


def test_restore_from_an_empty_repository_is_refused(tmp_path):
    repo = Repository(tmp_path / "empty").ensure()
    with pytest.raises(RestoreError) as excinfo:
        build_plan(repo, RestoreOptions(app_dir=tmp_path / "a", documents_root=tmp_path / "d"))
    assert "no snapshots" in str(excinfo.value)
