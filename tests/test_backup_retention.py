"""Tests for backup retention planning and the repository lock (F-19 / #19).

Retention is a pure decision: the newest chain always survives, chains are
deleted as whole units, oldest first, and the size cap is honoured only by
removing chains. The lock must refuse a second writer and reclaim a lock left
behind by a crashed run. All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_retention.py -q
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.catalog import Catalog, SnapshotRecord
from backup.lock import LockBusy, RepositoryLock
from backup.retention import (
    format_size,
    free_space_warning,
    needs_full,
    plan_purge,
)

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _record(sid, chain, kind, seq, created, size, base="", parent=""):
    return SnapshotRecord(
        snapshot_id=sid,
        filename=f"{sid}.adcbak",
        backup_type=kind,
        chain_id=chain,
        sequence=seq,
        created_at=created.isoformat(),
        size_bytes=size,
        base_full_id=base,
        parent_snapshot_id=parent,
    )


def build_catalog(chains):
    """`chains` is a list of `(chain_id, full_days_ago, [(sid, days_ago, size)])`."""
    catalog = Catalog()
    for index, (chain_id, full_age, incrementals) in enumerate(chains, start=1):
        full_id = f"{chain_id}-full"
        catalog.add(
            _record(
                full_id,
                chain_id,
                "full",
                1,
                NOW - timedelta(days=full_age),
                incrementals[0][2] if incrementals else 0,
            )
        )
        previous = full_id
        for seq, (sid, age, size) in enumerate(incrementals, start=2):
            catalog.add(
                _record(
                    sid,
                    chain_id,
                    "incremental",
                    seq,
                    NOW - timedelta(days=age),
                    size,
                    base=full_id,
                    parent=previous,
                )
            )
            previous = sid
    return catalog


def three_chains():
    return build_catalog(
        [
            ("c1", 40, [("c1-inc1", 39, 10), ("c1-inc2", 38, 10)]),
            ("c2", 20, [("c2-inc1", 19, 10)]),
            ("c3", 2, [("c3-inc1", 1, 10)]),
        ]
    )


# -- size accounting ------------------------------------------------------


def test_total_bytes_sums_every_snapshot():
    assert three_chains().total_bytes() == 70


def test_format_size_is_human_readable():
    assert format_size(0) == "0 B"
    assert format_size(1536) == "1.5 KB"
    assert format_size(10 * 1024 ** 3) == "10.0 GB"


# -- purge rules ----------------------------------------------------------


def test_newest_chain_survives_every_rule():
    plan = plan_purge(three_chains(), max_bytes=0, keep_chains=1, max_age_days=1, now=NOW)
    assert "c3" not in plan.delete_chain_ids
    assert "c3" in plan.kept_chain_ids
    assert any("newest backup set alone" in w for w in plan.warnings)


def test_zero_size_cap_keeps_only_the_newest_chain():
    catalog = three_chains()
    total = catalog.total_bytes()
    plan = plan_purge(catalog, max_bytes=0, now=NOW)
    assert sorted(plan.delete_chain_ids) == ["c1", "c2"]
    assert plan.freed_bytes > 0
    assert plan.remaining_bytes < total


def test_chains_are_deleted_as_units():
    plan = plan_purge(three_chains(), keep_chains=1, now=NOW)
    assert sorted(plan.delete_snapshot_ids) == sorted(
        ["c1-full", "c1-inc1", "c1-inc2", "c2-full", "c2-inc1"]
    )


def test_keep_chains_keeps_newest_count():
    plan = plan_purge(three_chains(), keep_chains=2, now=NOW)
    assert plan.delete_chain_ids == ["c1"]
    assert plan.kept_chain_ids == ["c2", "c3"]


def test_age_limit_removes_only_expired_chains():
    plan = plan_purge(three_chains(), max_age_days=30, now=NOW)
    assert plan.delete_chain_ids == ["c1"]


def test_age_limit_uses_chain_newest_snapshot():
    catalog = build_catalog([("old", 200, [("old-inc", 1, 10)]), ("new", 1, [])])
    plan = plan_purge(catalog, max_age_days=30, now=NOW)
    # The chain's newest snapshot is 1 day old, so the chain is still live.
    assert plan.is_empty


def test_size_cap_deletes_oldest_first_until_it_fits():
    catalog = three_chains()  # c1=30 bytes, c2=20, c3=20
    plan = plan_purge(catalog, max_bytes=40, now=NOW)
    assert plan.delete_chain_ids == ["c1"]
    assert plan.remaining_bytes == 40


def test_no_policy_purges_nothing_and_warns():
    plan = plan_purge(three_chains(), now=NOW)
    assert plan.is_empty
    assert plan.summary() == "Nothing to purge."
    assert plan.warnings


def test_empty_catalog_is_safe():
    plan = plan_purge(Catalog(), max_bytes=10, keep_chains=2, max_age_days=5, now=NOW)
    assert plan.is_empty
    assert plan.remaining_bytes == 0


# -- full-backup interval -------------------------------------------------


def test_needs_full_when_no_snapshots():
    needed, reason = needs_full(Catalog(), full_every_n=5, now=NOW)
    assert needed and "no snapshots" in reason


def test_needs_full_after_n_incrementals():
    catalog = build_catalog([("c1", 2, [("i1", 1, 1), ("i2", 1, 1)])])
    needed, reason = needs_full(catalog, full_every_n=2, now=NOW)
    assert needed and "incrementals" in reason


def test_needs_full_after_n_days():
    catalog = build_catalog([("c1", 10, [])])
    needed, reason = needs_full(catalog, full_every_days=7, now=NOW)
    assert needed and "days old" in reason


def test_no_full_needed_when_interval_not_reached():
    catalog = build_catalog([("c1", 2, [("i1", 1, 1)])])
    needed, _ = needs_full(catalog, full_every_n=5, full_every_days=30, now=NOW)
    assert not needed


# -- free space -----------------------------------------------------------


def test_free_space_warning_only_when_short():
    assert free_space_warning(100, 200) == ""
    message = free_space_warning(2 * 1024 ** 3, 1024 ** 3)
    assert "Not enough free space" in message and "2.0 GB" in message


# -- repository lock ------------------------------------------------------


def test_lock_creates_and_removes_its_file(tmp_path):
    lock = RepositoryLock(tmp_path, purpose="backup")
    lock.acquire()
    assert (tmp_path / ".lock").exists()
    lock.release()
    assert not (tmp_path / ".lock").exists()


def test_second_writer_is_refused(tmp_path):
    first = RepositoryLock(tmp_path, purpose="backup").acquire()
    try:
        with pytest.raises(LockBusy) as excinfo:
            RepositoryLock(tmp_path, purpose="restore").acquire()
        assert excinfo.value.holder["purpose"] == "backup"
    finally:
        first.release()


def test_lock_is_reentrant_after_release(tmp_path):
    with RepositoryLock(tmp_path):
        pass
    with RepositoryLock(tmp_path):
        pass


def test_stale_lock_is_reclaimed(tmp_path):
    lock_path = tmp_path / ".lock"
    lock_path.write_text("{}")
    old = time.time() - 7 * 60 * 60
    os.utime(lock_path, (old, old))
    with RepositoryLock(tmp_path, stale_seconds=60):
        pass
    assert not lock_path.exists()


def test_release_without_acquire_is_a_no_op(tmp_path):
    RepositoryLock(tmp_path).release()
    assert not (tmp_path / ".lock").exists()


def test_holder_details_are_never_secret(tmp_path):
    with RepositoryLock(tmp_path, purpose="backup"):
        holder = RepositoryLock(tmp_path).read_holder()
    assert set(holder) == {"pid", "host", "purpose", "started_at"}
