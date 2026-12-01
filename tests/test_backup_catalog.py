"""Tests for the backup catalog and chain rules (F-19 / #19).

Covers the repository index: atomic save/load, duplicate protection, chain
grouping, full-first chain resolution, gap and broken-parent detection, and the
portable path helpers. All values are synthetic placeholders.

Run with:
    .venv/bin/python -m pytest tests/test_backup_catalog.py -q
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.catalog import (
    Catalog,
    CatalogError,
    ChainError,
    SnapshotRecord,
    repository_paths,
)


def make_record(
    snapshot_id,
    *,
    backup_type="full",
    chain_id="chain-1",
    sequence=1,
    created_at="2026-11-21T21:00:00+00:00",
    size_bytes=1024,
    base_full_id="",
    parent_snapshot_id="",
    filename=None,
):
    return SnapshotRecord(
        snapshot_id=snapshot_id,
        filename=filename or f"{snapshot_id}.adcbak",
        backup_type=backup_type,
        chain_id=chain_id,
        sequence=sequence,
        created_at=created_at,
        size_bytes=size_bytes,
        base_full_id=base_full_id,
        parent_snapshot_id=parent_snapshot_id,
    )


def full(sid="s1", chain="chain-1", created="2026-11-21T21:00:00+00:00", size=100):
    return make_record(sid, chain_id=chain, created_at=created, size_bytes=size)


def inc(sid, chain="chain-1", seq=2, base="s1", parent="s1", created="2026-11-22T21:00:00+00:00", size=50):
    return make_record(
        sid,
        backup_type="incremental",
        chain_id=chain,
        sequence=seq,
        created_at=created,
        size_bytes=size,
        base_full_id=base,
        parent_snapshot_id=parent,
    )


# -- record validation ----------------------------------------------------


def test_full_record_needs_no_parent():
    full().validate()


def test_incremental_record_requires_base_and_parent():
    with pytest.raises(CatalogError):
        make_record("s2", backup_type="incremental", sequence=2).validate()
    rec = inc("s2")
    rec.base_full_id = ""
    with pytest.raises(CatalogError):
        rec.validate()


def test_unknown_backup_type_is_rejected():
    with pytest.raises(CatalogError):
        make_record("s9", backup_type="differential").validate()


def test_timestamp_without_offset_is_rejected():
    with pytest.raises(CatalogError):
        make_record("s9", created_at="2026-11-21T21:00:00").validate()


def test_snapshot_id_may_not_contain_separators():
    with pytest.raises(CatalogError):
        make_record("../evil").validate()


def test_unknown_fields_in_json_are_ignored():
    raw = json.loads(json.dumps(full().__dict__))
    raw["future_field"] = "ignored"
    assert SnapshotRecord.from_dict(raw).snapshot_id == "s1"


# -- catalog mutation -----------------------------------------------------


def test_add_rejects_duplicate_id_and_filename():
    catalog = Catalog()
    catalog.add(full("s1"))
    with pytest.raises(CatalogError):
        catalog.add(full("s1", chain="chain-2"))
    with pytest.raises(CatalogError):
        catalog.add(make_record("s9", filename="s1.adcbak"))


def test_remove_requires_known_ids():
    catalog = Catalog()
    catalog.add(full("s1"))
    with pytest.raises(CatalogError):
        catalog.remove(["missing"])
    assert catalog.remove(["s1"])[0].snapshot_id == "s1"
    assert catalog.snapshots == []


# -- chains ---------------------------------------------------------------


def test_chains_group_full_with_incrementals():
    catalog = Catalog()
    catalog.add(full("s1"))
    catalog.add(inc("s2"))
    catalog.add(inc("s3", seq=3, parent="s2"))
    chains = catalog.chains()
    assert len(chains) == 1
    assert chains[0].snapshot_ids == ["s1", "s2", "s3"]
    assert chains[0].size_bytes == 200
    assert catalog.newest_chain().newest.snapshot_id == "s3"


def test_chains_are_ordered_by_full_timestamp():
    catalog = Catalog()
    catalog.add(full("b1", chain="chain-b", created="2026-11-25T21:00:00+00:00"))
    catalog.add(full("a1", chain="chain-a", created="2026-11-20T21:00:00+00:00"))
    assert [c.chain_id for c in catalog.chains()] == ["chain-a", "chain-b"]
    assert catalog.newest_chain().chain_id == "chain-b"


def test_orphan_incremental_reports_broken_chain():
    catalog = Catalog()
    catalog.add(inc("s2", chain="chain-x", base="missing"))
    with pytest.raises(ChainError):
        catalog.chains()


def test_resolve_full_chain_returns_full_plus_incrementals():
    catalog = Catalog()
    catalog.add(full("s1"))
    catalog.add(inc("s2"))
    catalog.add(inc("s3", seq=3, parent="s2"))
    assert [s.snapshot_id for s in catalog.resolve_chain("s3")] == ["s1", "s2", "s3"]
    assert [s.snapshot_id for s in catalog.resolve_chain("s2")] == ["s1", "s2"]


def test_resolve_full_backup_alone_works():
    catalog = Catalog()
    catalog.add(full("s1"))
    catalog.add(inc("s2"))
    assert [s.snapshot_id for s in catalog.resolve_chain("s1")] == ["s1"]


def test_resolve_detects_sequence_gap():
    catalog = Catalog()
    catalog.add(full("s1"))
    catalog.add(inc("s3", seq=3, parent="s1"))
    with pytest.raises(ChainError):
        catalog.resolve_chain("s3")


def test_resolve_detects_wrong_parent():
    catalog = Catalog()
    catalog.add(full("s1"))
    catalog.add(inc("s2"))
    catalog.add(inc("s3", seq=3, parent="s2"))
    # Rewrite s3 to point at the full instead of s2 — a rewritten chain is invalid.
    for record in catalog.snapshots:
        if record.snapshot_id == "s3":
            record.parent_snapshot_id = "s1"
    with pytest.raises(ChainError):
        catalog.resolve_chain("s3")


def test_resolve_unknown_snapshot():
    with pytest.raises(CatalogError):
        Catalog().resolve_chain("nope")


# -- persistence ----------------------------------------------------------


def test_save_and_load_round_trip(tmp_path):
    catalog = Catalog(repository_id="repo-1")
    catalog.add(full("s1"))
    catalog.add(inc("s2"))
    path = tmp_path / "catalog.json"
    catalog.save(path)

    loaded = Catalog.load(path)
    assert loaded.repository_id == "repo-1"
    assert [s.snapshot_id for s in loaded.sorted_snapshots()] == ["s1", "s2"]
    assert loaded.total_bytes() == catalog.total_bytes()


def test_save_is_atomic_and_leaves_no_temp_files(tmp_path):
    catalog = Catalog()
    catalog.add(full("s1"))
    path = tmp_path / "catalog.json"
    catalog.save(path)
    assert [p.name for p in tmp_path.iterdir()] == ["catalog.json"]
    assert json.loads(path.read_text())["schema_version"] == 1


def test_save_does_not_leave_temp_file_when_serialisation_fails(tmp_path, monkeypatch):
    catalog = Catalog()
    catalog.add(full("s1"))
    path = tmp_path / "catalog.json"

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("backup.catalog.os.replace", boom)
    with pytest.raises(RuntimeError):
        catalog.save(path)
    assert list(tmp_path.iterdir()) == []


def test_load_rejects_future_schema(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"schema_version": 99, "snapshots": []}))
    with pytest.raises(CatalogError):
        Catalog.load(path)


def test_load_rejects_missing_and_corrupt_catalog(tmp_path):
    with pytest.raises(CatalogError):
        Catalog.load(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(CatalogError):
        Catalog.load(bad)


def test_repository_paths_layout(tmp_path):
    repo, catalog_path = repository_paths(tmp_path)
    assert repo == tmp_path / "AayDocCapio-Backups"
    assert catalog_path == repo / "catalog.json"
