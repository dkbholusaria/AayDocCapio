"""
backup/state.py
===============
Cumulative state and incremental diffing for F-19 / #19.

An incremental snapshot only carries what changed since the previous snapshot,
so the engine must know two things before it writes anything: the file index the
chain can currently restore (full plus every incremental applied in order), and
which of today's candidate files differ from it.

`merge_chain` rebuilds that index from the manifests already on disk — the
manifests are tiny, so no extra index file is needed and the archives stay the
single source of truth. `classify` splits today's files into changed, unchanged
and deleted without reading a byte it does not have to.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Protocol, Sequence

from .manifest import FileEntry, Manifest


class InventoryLike(Protocol):
    """The shape the inventory produces; kept structural so tests stay simple."""

    source: object
    relpath: str
    category: str
    client: str
    size: int
    mtime_ns: int


@dataclass
class ChangeSet:
    """What an incremental snapshot would contain."""

    changed: list[InventoryLike] = field(default_factory=list)
    unchanged: list[InventoryLike] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.changed or self.deleted)

    @property
    def changed_bytes(self) -> int:
        return sum(item.size for item in self.changed)

    def summary(self) -> str:
        return (
            f"{len(self.changed)} changed, {len(self.unchanged)} unchanged, "
            f"{len(self.deleted)} deleted"
        )


def merge_chain(manifests: Iterable[Manifest]) -> dict[str, FileEntry]:
    """Apply manifests in order and return the restorable file index.

    Each manifest adds its files and removes its tombstones, which is exactly
    what a restore does — so the result is the state the latest snapshot
    represents.
    """
    state: dict[str, FileEntry] = {}
    for manifest in manifests:
        for entry in manifest.files:
            state[entry.relpath] = entry
        for relpath in manifest.deletions:
            state.pop(relpath, None)
    return state


def is_unchanged(previous: FileEntry | None, item: InventoryLike) -> bool:
    """Cheap check first: same size and mtime means the file was not touched."""
    if previous is None:
        return False
    return previous.size == item.size and previous.mtime_ns == item.mtime_ns


def classify(
    previous: Mapping[str, FileEntry],
    current: Sequence[InventoryLike],
) -> ChangeSet:
    """Split `current` into changed/unchanged and list deleted paths.

    A file whose size or mtime differs is *changed*; the engine hashes it once
    and compares the hash before writing, so a touched-but-identical file costs
    one read and no archive space.
    """
    changes = ChangeSet()
    seen: set[str] = set()
    for item in current:
        seen.add(item.relpath)
        if is_unchanged(previous.get(item.relpath), item):
            changes.unchanged.append(item)
        else:
            changes.changed.append(item)
    changes.deleted = sorted(set(previous) - seen)
    changes.changed.sort(key=lambda i: i.relpath)
    changes.unchanged.sort(key=lambda i: i.relpath)
    return changes


def entries_for(
    items: Iterable[InventoryLike],
    previous: Mapping[str, FileEntry],
    hasher: Callable[[object], str],
) -> list[FileEntry]:
    """Build manifest entries, reusing hashes for files that did not change.

    `hasher` receives an item's `source` path and returns its SHA-256. Only
    changed or new files are hashed, which is what keeps an incremental run from
    re-reading gigabytes of untouched documents.
    """
    entries: list[FileEntry] = []
    for item in items:
        old = previous.get(item.relpath)
        if is_unchanged(old, item) and old is not None and old.sha256:
            digest = old.sha256
        else:
            digest = hasher(item.source)
        entry = FileEntry(
            relpath=item.relpath,
            size=item.size,
            mtime_ns=item.mtime_ns,
            sha256=digest,
            category=item.category,
            client=getattr(item, "client", "") or "",
        )
        entry.validate()
        entries.append(entry)
    entries.sort(key=lambda e: e.relpath)
    return entries


def dedupe_unchanged(
    changed_items: Sequence[InventoryLike],
    previous: Mapping[str, FileEntry],
    hasher: Callable[[object], str],
) -> list[InventoryLike]:
    """Drop files whose content hash still matches the previous snapshot.

    Used after a cheap size/mtime mismatch: an archive copy or a metadata touch
    changes the timestamp without changing the bytes, and those should not
    inflate every incremental.
    """
    kept: list[InventoryLike] = []
    for item in changed_items:
        old = previous.get(item.relpath)
        if old is not None and old.sha256 and hasher(item.source) == old.sha256 and old.size == item.size:
            continue
        kept.append(item)
    return kept
