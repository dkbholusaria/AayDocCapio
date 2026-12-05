"""
backup/repository.py
====================
The on-disk backup repository (F-19 / #19).

One object owns `<destination>/AayDocCapio-Backups/`: locating it, loading and
saving the catalog, taking the writer lock, naming and committing snapshots, and
deleting retired ones. Keeping this in one place means the engine and the
restore flow cannot disagree about where anything lives, and the delete path
has a single implementation to audit.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .archive import ArchiveError, read_manifest, verify_archive, write_archive
from .catalog import (
    CATALOG_NAME,
    REPO_DIRNAME,
    Catalog,
    CatalogError,
    Chain,
    SnapshotRecord,
)
from .lock import RepositoryLock
from .manifest import Manifest, sha256_file
from .retention import PurgePlan

SNAPSHOTS_DIRNAME = "snapshots"
LOG_NAME = "backup.log"
SNAPSHOT_SUFFIX = ".adcbak"


class RepositoryError(Exception):
    """The repository cannot be created, read or written."""


@dataclass
class RepositoryInfo:
    """A quick, read-only summary for the settings status card."""

    path: Path
    exists: bool
    snapshot_count: int = 0
    chain_count: int = 0
    used_bytes: int = 0
    last_snapshot: SnapshotRecord | None = None
    last_run_line: str = ""
    problems: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.problems is None:
            self.problems = []


def _utcstamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")


class Repository:
    """A backup repository rooted at a user-chosen destination folder."""

    def __init__(self, destination: Path | str):
        self.destination = Path(destination)
        self.path = self.destination / REPO_DIRNAME
        self.snapshots_dir = self.path / SNAPSHOTS_DIRNAME
        self.catalog_path = self.path / CATALOG_NAME

    # -- setup ------------------------------------------------------------
    def ensure(self) -> "Repository":
        """Create the repository folders, failing clearly if that is impossible."""
        try:
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RepositoryError(
                f"Cannot create the backup folder at {self.path}: {exc.strerror or exc}"
            ) from exc
        self._restrict_dir(self.path)
        self._restrict_dir(self.snapshots_dir)
        return self

    @property
    def exists(self) -> bool:
        return self.path.is_dir()

    def lock(self, purpose: str = "backup") -> RepositoryLock:
        return RepositoryLock(self.path, purpose=purpose)

    # -- catalog ----------------------------------------------------------
    def load_catalog(self) -> Catalog:
        if not self.catalog_path.exists():
            return Catalog()
        try:
            return Catalog.load(self.catalog_path)
        except CatalogError as exc:
            raise RepositoryError(str(exc)) from exc

    def save_catalog(self, catalog: Catalog) -> None:
        try:
            catalog.save(self.catalog_path)
        except OSError as exc:
            raise RepositoryError(f"Could not update the backup catalog: {exc.strerror or exc}") from exc

    # -- naming -----------------------------------------------------------
    def snapshot_id(self, catalog: Catalog, kind: str = "incremental") -> tuple[str, str]:
        """Return `(snapshot_id, filename)` unique within this catalog."""
        tag = "full" if kind == "full" else "inc"
        sequence = len(catalog.snapshots) + 1
        existing = {s.snapshot_id for s in catalog.snapshots}
        stamp = _utcstamp()
        while True:
            snapshot_id = f"{stamp}_{tag}_{sequence:04d}"
            if snapshot_id not in existing:
                return snapshot_id, f"{snapshot_id}{SNAPSHOT_SUFFIX}"
            sequence += 1

    def snapshot_path(self, filename: str) -> Path:
        if "/" in filename or "\\" in filename or not filename.endswith(SNAPSHOT_SUFFIX):
            raise RepositoryError(f"invalid snapshot filename: {filename!r}")
        return self.snapshots_dir / filename

    # -- writing ----------------------------------------------------------
    def write_snapshot(
        self,
        manifest: Manifest,
        sources,
        progress=None,
        cancel_check=None,
    ) -> SnapshotRecord:
        """Write one archive and return its catalog record (not yet committed)."""
        target = self.snapshot_path(manifest.snapshot_id + SNAPSHOT_SUFFIX)
        try:
            written = write_archive(target, manifest, sources, progress, cancel_check)
        except ArchiveError as exc:
            raise RepositoryError(str(exc)) from exc
        try:
            size = target.stat().st_size
        except OSError as exc:
            raise RepositoryError(f"The snapshot was not written: {exc.strerror or exc}") from exc
        record = SnapshotRecord(
            snapshot_id=written.snapshot_id,
            filename=target.name,
            backup_type=written.backup_type,
            chain_id=written.chain_id,
            sequence=written.sequence,
            created_at=written.created_at,
            size_bytes=size,
            archive_sha256=written.archive_sha256,
            app_version=written.app_version,
            base_full_id=written.base_full_id,
            parent_snapshot_id=written.parent_snapshot_id,
            client_count=len(written.document_clients()),
            document_count=sum(1 for f in written.files if f.category == "documents"),
            file_count=len(written.files),
            encryption=written.encryption,
            manifest_schema=written.schema_version,
        )
        record.validate()
        return record

    def commit(self, record: SnapshotRecord) -> Catalog:
        """Add a written snapshot to the catalog, atomically."""
        catalog = self.load_catalog()
        catalog.add(record)
        self.save_catalog(catalog)
        return catalog

    def discard(self, record: SnapshotRecord) -> None:
        """Remove an uncommitted archive (used when a later step fails)."""
        try:
            self.snapshot_path(record.filename).unlink(missing_ok=True)
        except (OSError, RepositoryError):
            pass

    # -- reading ----------------------------------------------------------
    def chains(self) -> list[Chain]:
        return self.load_catalog().chains()

    def manifest(self, record: SnapshotRecord) -> Manifest:
        try:
            return read_manifest(self.snapshot_path(record.filename))
        except ArchiveError as exc:
            raise RepositoryError(str(exc)) from exc

    def verify(self, record: SnapshotRecord | None = None, full: bool = False, sample: int = 5):
        if record is None:
            latest = self.load_catalog().newest_chain()
            if latest is None:
                raise RepositoryError("There is no backup to verify yet.")
            record = latest.newest
        result = verify_archive(self.snapshot_path(record.filename), full=full, sample=sample)
        if result.ok and record.archive_sha256:
            actual = sha256_file(self.snapshot_path(record.filename))
            if actual != record.archive_sha256:
                result.ok = False
                result.errors.append("the archive does not match the catalog")
        return result

    # -- purging ----------------------------------------------------------
    def apply_purge(self, plan: PurgePlan) -> list[str]:
        """Delete the chains a `PurgePlan` selected, newest-safe by construction.

        The archive is removed before its catalog record, so a crash leaves an
        entry pointing at a missing file (detectable and repairable) rather than
        an orphan the catalog does not know about.
        """
        if plan.is_empty:
            return []
        catalog = self.load_catalog()
        deleted: list[str] = []
        for snapshot_id in plan.delete_snapshot_ids:
            try:
                record = catalog.get(snapshot_id)
            except CatalogError:
                continue
            path = self.snapshot_path(record.filename)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RepositoryError(
                    f"Could not delete {record.filename}: {exc.strerror or exc}"
                ) from exc
            deleted.append(snapshot_id)
        remaining = [s for s in catalog.snapshots if s.snapshot_id not in set(deleted)]
        catalog.snapshots = remaining
        self.save_catalog(catalog)
        return deleted

    def prune_orphans(self) -> list[str]:
        """Delete archives in `snapshots/` that the catalog does not know about."""
        try:
            catalog = self.load_catalog()
        except RepositoryError:
            return []
        known = {s.filename for s in catalog.snapshots}
        removed: list[str] = []
        for path in self.snapshots_dir.glob("*" + SNAPSHOT_SUFFIX):
            if path.name in known:
                continue
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
        return removed

    # -- log and info -----------------------------------------------------
    def log_line(self, line: str) -> None:
        """Append one line to `backup.log` (caller guarantees no secrets)."""
        try:
            self.path.mkdir(parents=True, exist_ok=True)
            log = self.path / LOG_NAME
            with open(log, "a", encoding="utf-8") as handle:
                handle.write(line.rstrip("\n") + "\n")
            try:
                os.chmod(log, 0o600)
            except OSError:
                pass
        except OSError:
            # Logging must never break a backup.
            pass

    def last_log_line(self) -> str:
        try:
            with open(self.path / LOG_NAME, "r", encoding="utf-8") as handle:
                lines = handle.readlines()
        except OSError:
            return ""
        return lines[-1].strip() if lines else ""

    def info(self) -> RepositoryInfo:
        info = RepositoryInfo(path=self.path, exists=self.exists)
        if not self.exists:
            return info
        try:
            catalog = self.load_catalog()
        except RepositoryError as exc:
            info.problems.append(str(exc))
            return info
        info.snapshot_count = len(catalog.snapshots)
        try:
            info.chain_count = len(catalog.chains())
        except CatalogError as exc:
            info.problems.append(str(exc))
        info.used_bytes = catalog.total_bytes()
        if catalog.snapshots:
            info.last_snapshot = catalog.sorted_snapshots()[-1]
        info.last_run_line = self.last_log_line()
        known = {s.filename for s in catalog.snapshots}
        for path in self.snapshots_dir.glob("*" + SNAPSHOT_SUFFIX):
            if path.name not in known:
                info.problems.append(f"leftover archive not in the catalog: {path.name}")
        return info

    def free_space(self) -> int:
        """Free bytes on the destination drive (0 when it cannot be read)."""
        try:
            return shutil.disk_usage(self.destination).free
        except OSError:
            return 0

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _restrict_dir(path: Path) -> None:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
