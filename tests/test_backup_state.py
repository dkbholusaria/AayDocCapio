"""Tests for incremental state and diffing (F-19 / #19).

Chain merging mirrors what a restore does, and the diff must classify by
size/mtime first, hash only when needed, and record deletions as tombstones.
All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_state.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dataclasses import dataclass

from backup.manifest import FileEntry, Manifest
from backup.state import ChangeSet, classify, dedupe_unchanged, entries_for, is_unchanged, merge_chain


@dataclass
class Item:
    """Stand-in for backup.inventory.InventoryItem."""

    source: object
    relpath: str
    category: str = "appdata"
    client: str = ""
    size: int = 10
    mtime_ns: int = 1000


def entry(relpath, size=10, mtime_ns=1000, sha="a" * 64, category="appdata", client=""):
    return FileEntry(
        relpath=relpath,
        size=size,
        mtime_ns=mtime_ns,
        sha256=sha,
        category=category,
        client=client,
    )


def manifest(sid, kind="full", seq=1, files=(), deletions=(), chain="c1", base="", parent=""):
    m = Manifest(
        snapshot_id=sid,
        backup_type=kind,
        chain_id=chain,
        sequence=seq,
        base_full_id=base,
        parent_snapshot_id=parent,
    )
    m.files = list(files)
    m.deletions = list(deletions)
    m.validate()
    return m


# -- chain merge ----------------------------------------------------------


def test_merge_full_only():
    state = merge_chain([manifest("s1", files=[entry("appdata/a.json")])])
    assert list(state) == ["appdata/a.json"]


def test_merge_applies_incrementals_in_order():
    state = merge_chain(
        [
            manifest("s1", files=[entry("a", sha="1" * 64), entry("b")]),
            manifest("s2", kind="incremental", seq=2, base="s1", parent="s1", files=[entry("a", sha="2" * 64)]),
        ]
    )
    assert state["a"].sha256 == "2" * 64
    assert "b" in state


def test_merge_removes_tombstones():
    state = merge_chain(
        [
            manifest("s1", files=[entry("a"), entry("b")]),
            manifest("s2", kind="incremental", seq=2, base="s1", parent="s1", deletions=["a"]),
        ]
    )
    assert list(state) == ["b"]


def test_merge_can_restore_a_deleted_file_later():
    state = merge_chain(
        [
            manifest("s1", files=[entry("a"), entry("b")]),
            manifest("s2", kind="incremental", seq=2, base="s1", parent="s1", deletions=["a"]),
            manifest("s3", kind="incremental", seq=3, base="s1", parent="s2", files=[entry("a")]),
        ]
    )
    assert set(state) == {"a", "b"}


# -- classification -------------------------------------------------------


def test_unchanged_detected_by_size_and_mtime():
    previous = {"a": entry("a", size=5, mtime_ns=7)}
    assert is_unchanged(previous["a"], Item("p", "a", size=5, mtime_ns=7))
    assert not is_unchanged(previous["a"], Item("p", "a", size=5, mtime_ns=8))
    assert not is_unchanged(None, Item("p", "a"))


def test_classify_splits_changed_and_unchanged():
    previous = {"appdata/a.json": entry("appdata/a.json", size=5, mtime_ns=7)}
    items = [
        Item("/x/a.json", "appdata/a.json", size=5, mtime_ns=7),
        Item("/x/b.json", "appdata/b.json"),
    ]
    changes = classify(previous, items)
    assert [i.relpath for i in changes.unchanged] == ["appdata/a.json"]
    assert [i.relpath for i in changes.changed] == ["appdata/b.json"]


def test_classify_records_deletions():
    previous = {"a": entry("a"), "gone": entry("gone")}
    changes = classify(previous, [Item("/x/a", "a")])
    assert changes.deleted == ["gone"]
    assert changes.has_changes


def test_no_changes_means_nothing_to_write():
    previous = {"a": entry("a", size=1, mtime_ns=1)}
    changes = classify(previous, [Item("/x/a", "a", size=1, mtime_ns=1)])
    assert not changes.has_changes
    assert changes.summary() == "0 changed, 1 unchanged, 0 deleted"


# -- hashing --------------------------------------------------------------


def test_entries_for_reuses_hash_when_unchanged():
    previous = {"a": entry("a", size=1, mtime_ns=1, sha="b" * 64)}
    calls = []

    def hasher(path):
        calls.append(path)
        return "c" * 64

    entries = entries_for([Item("/x/a", "a", size=1, mtime_ns=1)], previous, hasher)
    assert entries[0].sha256 == "b" * 64
    assert calls == []


def test_entries_for_hashes_new_and_changed():
    previous = {"a": entry("a", size=1, mtime_ns=1, sha="b" * 64)}
    calls = []

    def hasher(path):
        calls.append(path)
        return "c" * 64

    entries = entries_for(
        [Item("/x/a", "a", size=2, mtime_ns=2), Item("/x/b", "b")],
        previous,
        hasher,
    )
    assert {e.relpath: e.sha256 for e in entries} == {"a": "c" * 64, "b": "c" * 64}
    assert calls == ["/x/a", "/x/b"]


def test_entries_are_sorted_for_stable_manifests():
    entries = entries_for(
        [Item("/x/z", "z"), Item("/x/a", "a")],
        {},
        lambda _p: "d" * 64,
    )
    assert [e.relpath for e in entries] == ["a", "z"]


def test_dedupe_drops_touched_but_identical_files():
    previous = {"a": entry("a", size=1, mtime_ns=1, sha="b" * 64)}
    items = [
        Item("/x/a", "a", size=1, mtime_ns=99),   # touched, same bytes
        Item("/x/b", "b", size=1, mtime_ns=1),    # new
    ]
    kept = dedupe_unchanged(items, previous, lambda _p: "b" * 64)
    assert [i.relpath for i in kept] == ["b"]


def test_changeset_bytes_only_counts_writes():
    changes = ChangeSet(changed=[Item("/x/a", "a", size=40)], unchanged=[Item("/x/b", "b", size=1000)])
    assert changes.changed_bytes == 40
