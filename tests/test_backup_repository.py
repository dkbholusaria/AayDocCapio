"""Tests for the repository facade (F-19 / #19).

Repository creation, catalog commit/discard, orphan pruning, purge application
and the status summary. Built against small real archives so the tests exercise
the same code path a backup run takes. All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_repository.py -q
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.catalog import SnapshotRecord
from backup.manifest import FileEntry, Manifest, sha256_file
from backup.repository import Repository, RepositoryError
from backup.retention import plan_purge


def make_manifest(snapshot_id, kind="full", chain="c1", sequence=1, base="", parent="", files=()):
    manifest = Manifest(
        snapshot_id=snapshot_id,
        backup_type=kind,
        chain_id=chain,
        sequence=sequence,
        base_full_id=base,
        parent_snapshot_id=parent,
    )
    manifest.files = list(files)
    return manifest


def write_snapshot(repo, tmp_path, snapshot_id, **kwargs):
    source = tmp_path / f"{snapshot_id}.json"
    source.write_text('{"sample": true}')
    entry = FileEntry(
        relpath="appdata/tax_vault.json",
        size=source.stat().st_size,
        mtime_ns=source.stat().st_mtime_ns,
        sha256=sha256_file(source),
    )
    entry.validate()
    manifest = make_manifest(snapshot_id, files=[entry], **kwargs)
    manifest.validate()
    record = repo.write_snapshot(manifest, [(source, entry)])
    repo.commit(record)
    return record


def test_ensure_creates_layout(tmp_path):
    repo = Repository(tmp_path / "backup-drive").ensure()
    assert repo.snapshots_dir.is_dir()
    assert repo.catalog_path.name == "catalog.json"
    assert repo.exists


def test_ensure_fails_clearly_when_not_writable(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise PermissionError(13, "denied")

    monkeypatch.setattr("backup.repository.Path.mkdir", boom)
    with pytest.raises(RepositoryError) as excinfo:
        Repository(tmp_path / "x").ensure()
    assert "Cannot create the backup folder" in str(excinfo.value)


def test_missing_catalog_reads_as_empty(tmp_path):
    repo = Repository(tmp_path).ensure()
    assert repo.load_catalog().snapshots == []


def test_snapshot_ids_are_unique_and_named_for_the_type(tmp_path):
    repo = Repository(tmp_path).ensure()
    catalog = repo.load_catalog()
    sid, filename = repo.snapshot_id(catalog, "full")
    assert sid.endswith("_full_0001") and filename.endswith(".adcbak")
    sid2, _ = repo.snapshot_id(catalog, "incremental")
    assert sid2.endswith("_inc_0001")


def test_invalid_snapshot_filename_rejected(tmp_path):
    repo = Repository(tmp_path).ensure()
    with pytest.raises(RepositoryError):
        repo.snapshot_path("../escape.adcbak")
    with pytest.raises(RepositoryError):
        repo.snapshot_path("not-a-snapshot.zip")


def test_write_and_commit_round_trip(tmp_path):
    repo = Repository(tmp_path).ensure()
    record = write_snapshot(repo, tmp_path, "s1")

    assert record.size_bytes > 0
    assert record.file_count == 1
    catalog = repo.load_catalog()
    assert [s.snapshot_id for s in catalog.snapshots] == ["s1"]
    assert repo.snapshot_path(record.filename).is_file()
    assert repo.manifest(record).files[0].relpath == "appdata/tax_vault.json"


def test_discard_removes_uncommitted_archive(tmp_path):
    repo = Repository(tmp_path).ensure()
    record = write_snapshot(repo, tmp_path, "s1")
    repo.discard(record)
    assert not repo.snapshot_path(record.filename).exists()


def test_write_snapshot_twice_with_same_id_fails(tmp_path):
    repo = Repository(tmp_path).ensure()
    write_snapshot(repo, tmp_path, "s1")
    with pytest.raises(RepositoryError):
        write_snapshot(repo, tmp_path, "s1")


def test_verify_detects_catalog_hash_mismatch(tmp_path):
    repo = Repository(tmp_path).ensure()
    record = write_snapshot(repo, tmp_path, "s1")
    result = repo.verify(record, full=True)
    assert result.ok

    catalog = repo.load_catalog()
    catalog.snapshots[0].archive_sha256 = "0" * 64
    repo.save_catalog(catalog)
    result = repo.verify(catalog.snapshots[0], full=True)
    assert not result.ok
    assert any("catalog" in e for e in result.errors)


def test_verify_without_snapshots_is_a_clear_error(tmp_path):
    repo = Repository(tmp_path).ensure()
    with pytest.raises(RepositoryError):
        repo.verify()


def test_purge_deletes_old_chains_but_keeps_newest(tmp_path):
    repo = Repository(tmp_path).ensure()
    write_snapshot(repo, tmp_path, "old-full", chain="old")
    write_snapshot(repo, tmp_path, "new-full", chain="new")
    plan = plan_purge(repo.load_catalog(), keep_chains=1)

    deleted = repo.apply_purge(plan)

    assert deleted == ["old-full"]
    remaining = [s.snapshot_id for s in repo.load_catalog().snapshots]
    assert remaining == ["new-full"]
    assert not repo.snapshot_path("old-full.adcbak").exists()


def test_prune_orphans_keeps_known_archives(tmp_path):
    repo = Repository(tmp_path).ensure()
    record = write_snapshot(repo, tmp_path, "s1")
    orphan = repo.snapshots_dir / "hand-copied.adcbak"
    orphan.write_bytes(b"stale")

    removed = repo.prune_orphans()

    assert removed == ["hand-copied.adcbak"]
    assert repo.snapshot_path(record.filename).exists()


def test_info_reports_counts_and_flags_leftovers(tmp_path):
    repo = Repository(tmp_path).ensure()
    write_snapshot(repo, tmp_path, "s1")
    (repo.snapshots_dir / "leftover.adcbak").write_bytes(b"x")

    info = repo.info()

    assert info.exists and info.snapshot_count == 1 and info.chain_count == 1
    assert info.used_bytes > 0
    assert info.last_snapshot.snapshot_id == "s1"
    assert any("leftover" in p for p in info.problems)


def test_info_when_repository_missing(tmp_path):
    info = Repository(tmp_path / "nope").info()
    assert not info.exists and info.snapshot_count == 0


def test_log_line_never_breaks_and_round_trips(tmp_path):
    repo = Repository(tmp_path).ensure()
    repo.log_line("2026-11-30T21:00:00Z ok full 0001")
    assert repo.last_log_line().endswith("ok full 0001")


def test_free_space_is_reported(tmp_path):
    repo = Repository(tmp_path).ensure()
    assert repo.free_space() >= 0
