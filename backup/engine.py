"""
backup/engine.py
================
Runs one backup: full or incremental (F-19 / #19).

`BackupEngine.run()` is a single, self-contained operation the UI calls from a
worker thread. It takes the repository lock, decides full vs incremental,
collects the inventory, writes and verifies the archive, commits the catalog,
applies retention, and returns a plain result object. Every failure path leaves
the previous good backups and the catalog exactly as they were.

What the engine does *not* do: talk to Qt, read the vault, or decide where the
app's data lives. The caller supplies the paths and a client-folder list, which
keeps all of this testable with temporary folders.

Order of operations (and why):

1. lock                     — one writer at a time.
2. preflight                — destination exists/writable, free space known.
3. decide full/incremental  — retention interval, broken chain, encryption change.
4. collect inventory        — files to consider, warnings recorded.
5. diff against the chain   — only new/changed files and tombstones.
6. estimate + capacity      — refuse *before* writing if it will not fit.
7. write + verify archive   — atomic; a failure deletes the temp file.
8. commit catalog record    — the snapshot becomes restorable at this point.
9. apply retention          — old chains go only after the new one is safe.
10. log one line            — no secrets, ever.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import os
import platform
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .archive import BackupCancelled, ArchiveError
from .catalog import Catalog, CatalogError, Chain
from .inventory import Inventory, InventoryOptions, collect
from .lock import LockBusy
from .manifest import FileEntry, Manifest, sha256_file
from .repository import Repository, RepositoryError
from .retention import PurgePlan, format_size, free_space_warning, plan_purge
from .settings import BackupSettings
from .state import classify, dedupe_unchanged, entries_for, merge_chain


class BackupError(Exception):
    """A backup could not start or could not finish; nothing was replaced."""


class BackupSkipped(Exception):
    """Nothing needed doing (for example: already running, no changes)."""


@dataclass
class BackupResult:
    """What the UI shows after a run."""

    ok: bool = False
    cancelled: bool = False
    skipped: bool = False
    snapshot_id: str = ""
    filename: str = ""
    backup_type: str = ""
    size_bytes: int = 0
    file_count: int = 0
    changed_files: int = 0
    deleted_files: int = 0
    total_files: int = 0
    document_count: int = 0
    client_count: int = 0
    duration_s: float = 0.0
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    purge: PurgePlan | None = None
    reason: str = ""

    @property
    def label(self) -> str:
        if self.cancelled:
            return "Backup cancelled; the previous backups are untouched."
        if self.skipped:
            return self.message or "Backup skipped."
        if not self.ok:
            return f"Backup failed: {self.message}"
        kind = "Full" if self.backup_type == "full" else "Incremental"
        return (
            f"{kind} backup complete: {self.filename} "
            f"({format_size(self.size_bytes)}, {self.file_count} files"
            + (f", {self.deleted_files} deleted" if self.deleted_files else "")
            + f") in {self.duration_s:.0f}s"
        )


class ProgressReporter:
    """Adapts engine callbacks into the four numbers the UI needs."""

    def __init__(
        self,
        on_progress: Callable[[str, int, int, int, int], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ):
        self._on_progress = on_progress
        self.cancel_check = cancel_check
        self.phase = ""

    def phase_start(self, phase: str, message: str = "") -> None:
        self.phase = phase
        if self._on_progress:
            self._on_progress(phase, 0, 0, 0, 0, message or phase)

    def report(self, files_done: int, files_total: int, bytes_done: int, bytes_total: int, current: str) -> None:
        if self._on_progress:
            self._on_progress(self.phase, files_done, files_total, bytes_done, bytes_total, current)

    def cancelled(self) -> bool:
        return bool(self.cancel_check and self.cancel_check())


@dataclass
class BackupJob:
    """Everything a single run needs, gathered by the caller from app settings."""

    settings: BackupSettings
    app_dir: Path
    documents_root: Path | None
    known_client_folders: list[str] = field(default_factory=list)
    app_version: str = ""
    forced_full: bool = False
    extra_excludes: list[Path] = field(default_factory=list)


class BackupEngine:
    """Runs one backup against a repository."""

    def __init__(self, job: BackupJob, reporter: ProgressReporter | None = None):
        self.job = job
        self.settings = job.settings.normalised()
        self.reporter = reporter or ProgressReporter()

    # -- public -----------------------------------------------------------
    def run(self) -> BackupResult:
        started = time.monotonic()
        result = BackupResult()
        if not str(self.settings.destination or "").strip():
            raise BackupError("No backup folder is set. Choose a backup location first.")
        destination = Path(self.settings.destination).expanduser()
        if not str(destination).strip():
            raise BackupError("No backup folder is set. Choose a backup location first.")

        repo = Repository(destination)
        try:
            repo.ensure()
        except RepositoryError as exc:
            raise BackupError(str(exc)) from exc

        try:
            with repo.lock("backup"):
                return self._run_locked(repo, result, started)
        except LockBusy as exc:
            raise BackupError(str(exc)) from exc

    # -- internals --------------------------------------------------------
    def _run_locked(self, repo: Repository, result: BackupResult, started: float) -> BackupResult:
        self.reporter.phase_start("Checking", "Checking the backup folder and free space")
        self._preflight(repo)

        try:
            catalog = repo.load_catalog()
            chains = catalog.chains()
        except (RepositoryError, CatalogError) as exc:
            raise BackupError(f"The backup catalog cannot be read: {exc}") from exc

        kind, reason = self._decide_kind(catalog)
        result.reason = reason
        result.backup_type = "full" if kind == "full" else "incremental"

        self.reporter.phase_start("Collecting", "Collecting the files to back up")
        inventory = self._collect(repo)
        if self.reporter.cancelled():
            return self._cancelled(result, started)
        result.warnings.extend(inventory.warnings)

        current_chain = chains[-1] if chains else None
        previous_state: dict[str, FileEntry] = {}
        if kind == "incremental" and current_chain is not None:
            try:
                manifests = [repo.manifest(rec) for rec in current_chain.snapshots]
            except RepositoryError as exc:
                raise BackupError(
                    f"The current backup set is unreadable, so a full backup is needed: {exc}"
                ) from exc
            previous_state = merge_chain(manifests)

        self.reporter.phase_start("Comparing", "Looking for new and changed files")
        changes = classify(previous_state, inventory.items)
        if kind == "incremental":
            if not changes.has_changes:
                return self._nothing_to_do(repo, result, started)
            # A touched timestamp with identical bytes is not a change.
            changes.changed = dedupe_unchanged(
                changes.changed, previous_state, lambda path: _safe_hash(path, result.warnings)
            )
            if not changes.changed and not changes.deleted:
                return self._nothing_to_do(repo, result, started)

        entries = self._manifest_entries(inventory, previous_state, kind, changes, result)

        payload_bytes = sum(e.size for e in entries)
        self._check_capacity(repo, payload_bytes, result)

        snapshot_id, filename = repo.snapshot_id(catalog, kind)
        manifest = self._build_manifest(
            snapshot_id=snapshot_id,
            kind=kind,
            catalog=catalog,
            chain=current_chain,
            entries=entries,
            inventory=inventory,
            deletions=changes.deleted if kind == "incremental" else [],
        )

        sources = self._sources_for(entries, inventory)
        self.reporter.phase_start("Writing", f"Writing {filename}")
        try:
            record = repo.write_snapshot(
                manifest,
                sources,
                progress=self.reporter.report,
                cancel_check=self.reporter.cancelled,
            )
        except BackupCancelled:
            return self._cancelled(result, started)
        except OSError as exc:
            # write_archive already removed its temporary file.
            repo.log_line(f"{_stamp()} failed {kind} {reason} :: write error")
            raise BackupError(f"Could not write the backup: {exc.strerror or exc}") from exc
        except (RepositoryError, ArchiveError) as exc:
            repo.log_line(f"{_stamp()} failed {kind} {reason} :: {exc}")
            raise BackupError(str(exc)) from exc

        result.snapshot_id = record.snapshot_id
        result.filename = record.filename
        result.size_bytes = record.size_bytes
        result.file_count = len(entries)
        result.changed_files = (
            len(entries) if kind == "full" else len(changes.changed)
        )
        result.deleted_files = len(changes.deleted) if kind == "incremental" else 0
        result.total_files = len(inventory.items)
        result.document_count = record.document_count
        result.client_count = record.client_count

        try:
            repo.commit(record)
        except RepositoryError as exc:
            repo.discard(record)
            repo.log_line(f"{_stamp()} failed {kind} {reason} :: catalog not updated")
            raise BackupError(str(exc)) from exc

        self.reporter.phase_start("Finishing", "Applying the size limit and retention")
        try:
            plan = plan_purge(
                repo.load_catalog(),
                max_bytes=self.settings.max_size_bytes,
                keep_chains=self.settings.keep_chains,
                max_age_days=self.settings.max_age_days,
            )
            result.purge = plan
            result.warnings.extend(plan.warnings)
            if not plan.is_empty:
                repo.apply_purge(plan)
        except (RepositoryError, CatalogError) as exc:
            # A purge failure must not turn a good backup into a failure.
            result.warnings.append(f"Old backups could not be removed: {exc}")

        result.ok = True
        result.duration_s = time.monotonic() - started
        repo.log_line(
            f"{_stamp()} ok {kind} {record.filename} {format_size(record.size_bytes)} "
            f"files={len(entries)} deleted={result.deleted_files} {reason}".strip()
        )
        return result

    def _decide_kind(self, catalog: Catalog) -> tuple[str, str]:
        if self.job.forced_full:
            return "full", "you asked for a full backup"
        chain = catalog.newest_chain() if catalog.snapshots else None
        if chain is None:
            return "full", "first backup"

        encrypted_on_disk = chain.full.encryption not in ("none", "")
        if self.settings.encryption_enabled and not encrypted_on_disk:
            return "full", "encryption was turned on"
        if not self.settings.encryption_enabled and encrypted_on_disk:
            return "full", "encryption was turned off"

        if len(chain.incrementals) >= max(1, self.settings.full_every_n):
            return "full", "the full-backup interval was reached"
        try:
            age_days = (datetime.now(timezone.utc) - chain.created_at).days
        except (CatalogError, ValueError):
            return "full", "the previous backup set could not be read"
        if self.settings.full_every_days > 0 and age_days >= self.settings.full_every_days:
            return "full", f"the last full backup is {age_days} days old"
        return "incremental", "continuing the current backup set"

    def _preflight(self, repo: Repository) -> None:
        if not repo.destination.exists():
            raise BackupError(
                f"The backup folder {repo.destination} does not exist or is not connected."
            )
        if not repo.destination.is_dir():
            raise BackupError(f"The backup location {repo.destination} is not a folder.")
        try:
            probe = repo.destination / ".adc-write-test"
            probe.write_text("")
            probe.unlink()
        except OSError as exc:
            raise BackupError(
                f"The backup folder {repo.destination} is not writable: {exc.strerror or exc}"
            ) from exc
        baseline = max(64 * 1024 * 1024, self.settings.max_size_bytes // 20)
        warning = free_space_warning(baseline, repo.free_space())
        if warning:
            raise BackupError(warning)

    def _collect(self, repo: Repository) -> Inventory:
        excluded = [repo.path, *self.job.extra_excludes]
        options = InventoryOptions(
            app_dir=Path(self.job.app_dir),
            documents_root=Path(self.job.documents_root) if self.job.documents_root else None,
            include_documents=self.settings.include_documents,
            include_logs=self.settings.include_logs,
            include_deleted_clients=self.settings.include_deleted_clients,
            extra_includes=list(self.settings.extra_includes),
            extra_excludes=list(self.settings.extra_excludes),
            known_client_folders=list(self.job.known_client_folders),
            excluded_paths=excluded,
        )
        inventory = collect(options)
        if not inventory.items:
            raise BackupError("There is nothing to back up: the app-data folder is empty.")
        return inventory

    def _manifest_entries(self, inventory, previous_state, kind, changes, result) -> list[FileEntry]:
        candidates = inventory.items if kind == "full" else changes.changed
        return entries_for(
            candidates,
            {} if kind == "full" else previous_state,
            lambda path: _safe_hash(path, result.warnings),
        )

    def _check_capacity(self, repo: Repository, payload_bytes: int, result: BackupResult) -> None:
        free = repo.free_space()
        required = payload_bytes + max(8 * 1024 * 1024, payload_bytes // 50)
        warning = free_space_warning(required, free)
        if warning:
            raise BackupError(warning)

    def _build_manifest(
        self,
        snapshot_id: str,
        kind: str,
        catalog: Catalog,
        chain: Chain | None,
        entries: list[FileEntry],
        inventory: Inventory,
        deletions: list[str],
    ) -> Manifest:
        if kind == "full":
            manifest = Manifest(
                snapshot_id=snapshot_id,
                backup_type="full",
                chain_id=snapshot_id,
                sequence=1,
            )
        else:
            assert chain is not None
            manifest = Manifest(
                snapshot_id=snapshot_id,
                backup_type="incremental",
                chain_id=chain.chain_id,
                sequence=chain.newest.sequence + 1,
                base_full_id=chain.full.snapshot_id,
                parent_snapshot_id=chain.newest.snapshot_id,
            )
        manifest.app_version = self.job.app_version
        manifest.platform = platform.system()
        manifest.roots = dict(inventory.roots)
        manifest.files = entries
        manifest.deletions = list(deletions)
        manifest.warnings = list(inventory.warnings)
        # Archives are plain until the encryption wrapper lands; a plain archive
        # must never claim otherwise.
        manifest.encryption = "none"
        manifest.validate()
        return manifest

    def _sources_for(self, entries: list[FileEntry], inventory: Inventory) -> list[tuple[Path, FileEntry]]:
        by_relpath = {item.relpath: item.source for item in inventory.items}
        pairs: list[tuple[Path, FileEntry]] = []
        for entry in entries:
            source = by_relpath.get(entry.relpath)
            if source is not None:
                pairs.append((Path(source), entry))
        return pairs

    def _cancelled(self, result: BackupResult, started: float) -> BackupResult:
        result.cancelled = True
        result.ok = False
        result.duration_s = time.monotonic() - started
        result.message = "Backup cancelled."
        return result

    def _nothing_to_do(self, repo: Repository, result: BackupResult, started: float) -> BackupResult:
        result.skipped = True
        result.ok = True
        result.duration_s = time.monotonic() - started
        result.message = "Nothing has changed since the last backup."
        repo.log_line(f"{_stamp()} skipped incremental :: nothing changed")
        return result


def _stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _safe_hash(path, warnings: list[str]) -> str:
    try:
        return sha256_file(Path(path))
    except OSError:
        warnings.append("a file could not be read and was skipped")
        return ""
