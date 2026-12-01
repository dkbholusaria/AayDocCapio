"""
backup/catalog.py
=================
Backup repository catalog for F-19 / #19 (backup and restore).

`catalog.json` is the repository's index: one record per committed snapshot,
with everything needed to list snapshots, resolve a full + incremental chain
and account for repository size. The catalog is the only file the restore flow
trusts to answer "what can I restore from?", so it is replaced atomically and
only after an archive has been written and verified.

This module is dependency-free (stdlib only, no Qt, no app imports) so the
catalog and chain rules can be unit tested in isolation.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

SCHEMA_VERSION = 1
REPO_DIRNAME = "AayDocCapio-Backups"
CATALOG_NAME = "catalog.json"
BACKUP_TYPES = ("full", "incremental")


class CatalogError(Exception):
    """The catalog is unreadable, invalid, or refers to unknown snapshots."""


class ChainError(CatalogError):
    """A snapshot's chain is missing a member or has a broken parent link."""


def _parse_iso(value: str, field_name: str) -> datetime:
    """Parse an ISO-8601 timestamp, requiring an explicit UTC offset."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"{field_name} is not a valid timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise CatalogError(f"{field_name} must carry a UTC offset: {value!r}")
    return parsed


@dataclass
class SnapshotRecord:
    """One committed snapshot in the repository."""

    snapshot_id: str
    filename: str
    backup_type: str
    chain_id: str
    sequence: int
    created_at: str
    size_bytes: int
    archive_sha256: str = ""
    app_version: str = ""
    base_full_id: str = ""
    parent_snapshot_id: str = ""
    client_count: int = 0
    document_count: int = 0
    file_count: int = 0
    encryption: str = "none"
    manifest_schema: int = 1

    def validate(self) -> None:
        if not self.snapshot_id or "/" in self.snapshot_id or "\\" in self.snapshot_id:
            raise CatalogError(f"invalid snapshot id: {self.snapshot_id!r}")
        if not self.filename or "/" in self.filename or "\\" in self.filename:
            raise CatalogError(f"invalid snapshot filename: {self.filename!r}")
        if self.backup_type not in BACKUP_TYPES:
            raise CatalogError(f"unknown backup type: {self.backup_type!r}")
        if not isinstance(self.sequence, int) or self.sequence < 1:
            raise CatalogError(f"invalid sequence for {self.snapshot_id}: {self.sequence!r}")
        if not self.chain_id:
            raise CatalogError(f"missing chain id for {self.snapshot_id}")
        if self.size_bytes < 0:
            raise CatalogError(f"negative size for {self.snapshot_id}")
        _parse_iso(self.created_at, f"{self.snapshot_id}.created_at")
        if self.backup_type == "incremental":
            if not self.base_full_id:
                raise CatalogError(f"incremental {self.snapshot_id} has no base full")
            if not self.parent_snapshot_id:
                raise CatalogError(f"incremental {self.snapshot_id} has no parent snapshot")

    @property
    def is_full(self) -> bool:
        return self.backup_type == "full"

    @classmethod
    def from_dict(cls, raw: dict) -> "SnapshotRecord":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        record = cls(**{k: v for k, v in raw.items() if k in known})
        record.validate()
        return record


@dataclass
class Chain:
    """A full snapshot together with the incrementals that build on it."""

    chain_id: str
    full: SnapshotRecord
    incrementals: list[SnapshotRecord] = field(default_factory=list)

    @property
    def snapshots(self) -> list[SnapshotRecord]:
        return [self.full, *self.incrementals]

    @property
    def snapshot_ids(self) -> list[str]:
        return [s.snapshot_id for s in self.snapshots]

    @property
    def size_bytes(self) -> int:
        return sum(s.size_bytes for s in self.snapshots)

    @property
    def newest(self) -> SnapshotRecord:
        return self.snapshots[-1]

    @property
    def created_at(self) -> datetime:
        return _parse_iso(self.full.created_at, "chain full created_at")

    @property
    def newest_at(self) -> datetime:
        """Timestamp of the last state this chain can restore."""
        return _parse_iso(self.newest.created_at, "chain newest created_at")


@dataclass
class Catalog:
    """The repository index: schema version, id and every snapshot record."""

    snapshots: list[SnapshotRecord] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    repository_id: str = ""

    # -- mutation ---------------------------------------------------------
    def add(self, record: SnapshotRecord) -> None:
        record.validate()
        if any(s.snapshot_id == record.snapshot_id for s in self.snapshots):
            raise CatalogError(f"duplicate snapshot id: {record.snapshot_id}")
        if any(s.filename == record.filename for s in self.snapshots):
            raise CatalogError(f"duplicate snapshot filename: {record.filename}")
        self.snapshots.append(record)

    def remove(self, snapshot_ids: Iterable[str]) -> list[SnapshotRecord]:
        wanted = set(snapshot_ids)
        removed = [s for s in self.snapshots if s.snapshot_id in wanted]
        if len(removed) != len(wanted):
            missing = wanted - {s.snapshot_id for s in removed}
            raise CatalogError(f"unknown snapshot id(s): {', '.join(sorted(missing))}")
        self.snapshots = [s for s in self.snapshots if s.snapshot_id not in wanted]
        return removed

    # -- queries ----------------------------------------------------------
    def get(self, snapshot_id: str) -> SnapshotRecord:
        for record in self.snapshots:
            if record.snapshot_id == snapshot_id:
                return record
        raise CatalogError(f"unknown snapshot id: {snapshot_id}")

    def sorted_snapshots(self) -> list[SnapshotRecord]:
        return sorted(self.snapshots, key=lambda s: _parse_iso(s.created_at, s.snapshot_id))

    def chains(self) -> list[Chain]:
        """Every chain, oldest full first."""
        grouped: dict[str, Chain] = {}
        for record in self.sorted_snapshots():
            if record.is_full:
                grouped[record.chain_id] = Chain(chain_id=record.chain_id, full=record)
        for record in self.sorted_snapshots():
            if record.is_full:
                continue
            chain = grouped.get(record.chain_id)
            if chain is None:
                # An incremental without its full is a broken chain, not a crash.
                raise ChainError(
                    f"incremental {record.snapshot_id} has no full snapshot in chain {record.chain_id}"
                )
            chain.incrementals.append(record)
        for chain in grouped.values():
            chain.incrementals.sort(key=lambda s: s.sequence)
        return sorted(grouped.values(), key=lambda c: c.created_at)

    def newest_chain(self) -> Chain | None:
        chains = self.chains()
        return chains[-1] if chains else None

    def resolve_chain(self, snapshot_id: str) -> list[SnapshotRecord]:
        """Return the snapshots needed to restore `snapshot_id`, full first.

        Contiguity and parent links are checked: a gap or a mismatched parent
        raises `ChainError` rather than producing a half-restorable chain.
        """
        record = self.get(snapshot_id)
        if record.is_full:
            return [record]

        chain = next(
            (c for c in self.chains() if c.chain_id == record.chain_id), None
        )
        if chain is None or chain.full.snapshot_id != record.base_full_id:
            raise ChainError(f"chain {record.chain_id} does not contain its base full")
        if chain.full.sequence != 1:
            raise ChainError(f"chain {record.chain_id} full snapshot is not sequence 1")

        needed: list[SnapshotRecord] = [chain.full]
        previous = chain.full
        for candidate in chain.incrementals:
            if candidate.sequence > record.sequence:
                break
            if candidate.sequence != previous.sequence + 1:
                raise ChainError(
                    f"chain {record.chain_id} has a gap before sequence {candidate.sequence}"
                )
            if candidate.parent_snapshot_id != previous.snapshot_id:
                raise ChainError(
                    f"{candidate.snapshot_id} does not follow {previous.snapshot_id}"
                )
            needed.append(candidate)
            previous = candidate

        if needed[-1].snapshot_id != record.snapshot_id:
            raise ChainError(f"snapshot {snapshot_id} is missing from chain {record.chain_id}")
        return needed

    def total_bytes(self) -> int:
        return sum(s.size_bytes for s in self.snapshots)

    # -- serialisation ----------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "repository_id": self.repository_id,
            "snapshots": [asdict(s) for s in self.sorted_snapshots()],
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "Catalog":
        if not isinstance(raw, dict):
            raise CatalogError("catalog is not a JSON object")
        schema = raw.get("schema_version")
        if schema != SCHEMA_VERSION:
            raise CatalogError(
                f"unsupported catalog schema {schema!r}; expected {SCHEMA_VERSION}"
            )
        records = [SnapshotRecord.from_dict(item) for item in raw.get("snapshots") or []]
        catalog = cls(
            snapshots=records,
            schema_version=SCHEMA_VERSION,
            repository_id=str(raw.get("repository_id") or ""),
        )
        return catalog

    @classmethod
    def load(cls, path: Path | str) -> "Catalog":
        path = Path(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise CatalogError(f"catalog not found: {path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise CatalogError(f"catalog is unreadable: {path} ({exc})") from exc
        return cls.from_dict(raw)

    def save(self, path: Path | str) -> None:
        """Write the catalog atomically (temp file on the same drive + rename)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            _restrict(tmp)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        _restrict(path)


def _restrict(path: Path) -> None:
    """Best-effort owner-only permissions (no-op where unsupported)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def repository_paths(root: Path | str) -> tuple[Path, Path]:
    """Return `(repository_dir, catalog_file)` for a user-chosen backup folder."""
    repository = Path(root) / REPO_DIRNAME
    return repository, repository / CATALOG_NAME


def snapshot_ids(records: Sequence[SnapshotRecord]) -> list[str]:
    return [r.snapshot_id for r in records]
