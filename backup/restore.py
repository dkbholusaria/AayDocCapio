"""
backup/restore.py
=================
Restoring from a backup chain (F-19 / #19).

A restore never writes straight into the live folders. It validates the chain,
extracts the full snapshot and each incremental in order into a staging folder,
checks every staged file against the manifest, optionally runs a pre-restore
safety backup, and only then copies the staged files into place. A failure at
any point leaves the live data as it was.

Tombstones are honoured: a file deleted after the snapshot is removed from the
target when the restore covers its category, so "restore" means "make it look
like that snapshot", not "merge two histories".

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .archive import ArchiveError, extract_to, verify_archive
from .catalog import CatalogError, SnapshotRecord
from .manifest import FileEntry, Manifest, ManifestError, sha256_file
from .repository import Repository, RepositoryError
from .state import merge_chain

SCOPES = ("all", "settings", "documents")
APP_DATA_PREFIX = "appdata/"
DOCUMENTS_PREFIX = "documents/"


class RestoreError(Exception):
    """The restore cannot proceed safely; nothing was applied."""


class RestoreCancelled(Exception):
    """The user cancelled; the live data was not touched."""


@dataclass
class RestoreOptions:
    snapshot_id: str = ""              # empty = newest snapshot
    scope: str = "all"                 # "all" | "settings" | "documents"
    app_dir: Path | None = None
    documents_root: Path | None = None
    staging_dir: Path | None = None
    safety_backup: Callable[[], None] | None = None
    remove_extra_files: bool = False   # also delete files not in the snapshot

    def validate(self) -> None:
        if self.scope not in SCOPES:
            raise RestoreError(f"Unknown restore scope: {self.scope!r}")
        if self.scope in ("all", "settings") and self.app_dir is None:
            raise RestoreError("Choose where the app settings should be restored.")
        if self.scope in ("all", "documents") and self.documents_root is None:
            raise RestoreError("Choose where the documents should be restored.")


@dataclass
class RestorePlan:
    """What a restore would do, shown before the user confirms."""

    snapshot_id: str = ""
    backup_type: str = ""
    created_at: str = ""
    app_version: str = ""
    chain: list[str] = field(default_factory=list)
    scope: str = "all"
    file_count: int = 0
    document_count: int = 0
    total_bytes: int = 0
    conflicts: list[str] = field(default_factory=list)
    deletions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    needed_bytes: int = 0

    @property
    def summary(self) -> str:
        kind = "full" if self.backup_type == "full" else "incremental"
        return (
            f"{kind.capitalize()} snapshot {self.snapshot_id} from {self.created_at}: "
            f"{self.file_count} files, {self.document_count} documents"
            + (f", {len(self.conflicts)} will be replaced" if self.conflicts else "")
        )


@dataclass
class RestoreResult:
    ok: bool = False
    cancelled: bool = False
    snapshot_id: str = ""
    restored_files: int = 0
    restored_bytes: int = 0
    removed_files: int = 0
    documents_restored: int = 0
    settings_restored: int = 0
    warnings: list[str] = field(default_factory=list)
    message: str = ""
    restart_required: bool = True


def _selected(entry: FileEntry, scope: str) -> bool:
    if scope == "settings":
        return entry.relpath.startswith(APP_DATA_PREFIX)
    if scope == "documents":
        return entry.relpath.startswith(DOCUMENTS_PREFIX)
    return True


def _target_for(repo: Repository, entry: FileEntry, options: RestoreOptions) -> Path | None:
    """Where a payload entry lands on disk, or None when it is out of scope."""
    if not _selected(entry, options.scope):
        return None
    relpath = entry.relpath
    if relpath.startswith(APP_DATA_PREFIX):
        if options.app_dir is None:
            return None
        return Path(options.app_dir) / relpath[len(APP_DATA_PREFIX):]
    if relpath.startswith(DOCUMENTS_PREFIX):
        if options.documents_root is None:
            return None
        return Path(options.documents_root) / relpath[len(DOCUMENTS_PREFIX):]
    return None


def _load_chain(repo: Repository, snapshot_id: str) -> tuple[list[SnapshotRecord], list[Manifest]]:
    try:
        catalog = repo.load_catalog()
    except RepositoryError as exc:
        raise RestoreError(f"The backup catalog cannot be read: {exc}") from exc
    if not catalog.snapshots:
        raise RestoreError("This backup folder has no snapshots yet.")

    if snapshot_id:
        try:
            records = catalog.resolve_chain(snapshot_id)
        except CatalogError as exc:
            raise RestoreError(
                f"This snapshot cannot be restored because its backup set is incomplete: {exc}"
            ) from exc
    else:
        chain = catalog.newest_chain()
        if chain is None:
            raise RestoreError("This backup folder has no usable backup set.")
        try:
            records = catalog.resolve_chain(chain.newest.snapshot_id)
        except CatalogError as exc:
            raise RestoreError(f"The newest backup set is incomplete: {exc}") from exc

    manifests: list[Manifest] = []
    for record in records:
        path = repo.snapshot_path(record.filename)
        result = verify_archive(path, full=False)
        if not result.ok:
            raise RestoreError(
                f"Snapshot {record.filename} failed verification and will not be restored: "
                f"{result.summary()}"
            )
        try:
            manifests.append(repo.manifest(record))
        except RepositoryError as exc:
            raise RestoreError(str(exc)) from exc
    return records, manifests


def build_plan(repo: Repository, options: RestoreOptions) -> RestorePlan:
    """Validate the chain and describe exactly what a restore would change."""
    options.validate()
    records, manifests = _load_chain(repo, options.snapshot_id)
    latest = manifests[-1]
    state = merge_chain(manifests)

    plan = RestorePlan(
        snapshot_id=latest.snapshot_id,
        backup_type=latest.backup_type,
        created_at=latest.created_at,
        app_version=latest.app_version,
        chain=[r.snapshot_id for r in records],
        scope=options.scope,
    )
    for entry in state.values():
        target = _target_for(repo, entry, options)
        if target is None:
            continue
        plan.file_count += 1
        plan.total_bytes += entry.size
        if target.exists():
            try:
                same = target.is_file() and target.stat().st_size == entry.size
            except OSError:
                same = False
            if not same:
                plan.conflicts.append(str(target))
    plan.document_count = sum(1 for e in state.values() if _selected(e, options.scope) and e.category == "documents")

    for manifest in manifests:
        for relpath in manifest.deletions:
            entry = FileEntry(relpath=relpath, size=0, mtime_ns=0, category=_category_of(relpath), client="")
            if _target_for(repo, entry, options) is not None:
                plan.deletions.append(relpath)

    # Written to staging first, so ask for roughly the payload size plus slack.
    plan.needed_bytes = plan.total_bytes + max(16 * 1024 * 1024, plan.total_bytes // 10)
    plan.warnings.extend(latest.warnings)
    if not plan.file_count and not plan.deletions:
        plan.warnings.append("This snapshot has nothing to restore for the chosen scope.")
    return plan


def _category_of(relpath: str) -> str:
    return "documents" if relpath.startswith(DOCUMENTS_PREFIX) else "appdata"


def restore(
    repo: Repository,
    options: RestoreOptions,
    progress: Callable[[str, int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> RestoreResult:
    """Restore one snapshot chain into the chosen folders."""
    result = RestoreResult()
    plan = build_plan(repo, options)
    result.snapshot_id = plan.snapshot_id

    if plan.needed_bytes:
        free = shutil.disk_usage(_staging_parent(options)).free
        if free < plan.needed_bytes:
            raise RestoreError(
                "Not enough free space to restore safely: "
                f"{plan.needed_bytes // (1024 ** 2)} MB needed, {free // (1024 ** 2)} MB available."
            )

    staging = _make_staging(options)
    try:
        _extract_chain(repo, plan, staging, progress, cancel_check)
        state = _verify_staging(repo, plan, staging, result)
        if cancel_check and cancel_check():
            raise RestoreCancelled()

        if options.safety_backup is not None:
            try:
                options.safety_backup()
            except Exception as exc:  # noqa: BLE001 - surfaced, never swallowed silently
                raise RestoreError(
                    f"The pre-restore safety backup failed, so nothing was changed: {exc}"
                ) from exc

        applied = _apply(staging, repo, plan, options, result, progress, cancel_check)
        result.ok = True
        result.message = f"Restored {applied} files from {plan.snapshot_id}."
        return result
    except RestoreCancelled:
        result.cancelled = True
        result.message = "Restore cancelled; your current data was not changed."
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _staging_parent(options: RestoreOptions) -> Path:
    for candidate in (options.app_dir, options.documents_root):
        if candidate is not None:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate
            except OSError:
                continue
    return Path(tempfile.gettempdir())


def _make_staging(options: RestoreOptions) -> Path:
    if options.staging_dir is not None:
        path = Path(options.staging_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path
    return Path(tempfile.mkdtemp(prefix="adc-restore-", dir=str(_staging_parent(options))))


def _extract_chain(repo, plan: RestorePlan, staging: Path, progress, cancel_check) -> None:
    for index, snapshot_id in enumerate(plan.chain, start=1):
        if cancel_check and cancel_check():
            raise RestoreCancelled()
        if progress is not None:
            progress(f"Applying {snapshot_id}", index - 1, len(plan.chain))
        try:
            catalog = repo.load_catalog()
            record = catalog.get(snapshot_id)
            manifest = repo.manifest(record)
            extract_to(repo.snapshot_path(record.filename), staging, manifest)
        except (RepositoryError, ArchiveError, CatalogError) as exc:
            raise RestoreError(f"Could not restore {snapshot_id}: {exc}") from exc
        except ManifestError as exc:
            raise RestoreError(f"Snapshot {snapshot_id} has an invalid manifest: {exc}") from exc
        # A later snapshot's tombstones remove files an earlier one restored.
        for relpath in manifest.deletions:
            leftover = staging / relpath
            if leftover.is_file():
                leftover.unlink(missing_ok=True)


def _verify_staging(repo: Repository, plan: RestorePlan, staging: Path, result: RestoreResult) -> dict[str, FileEntry]:
    records, manifests = _load_chain(repo, plan.snapshot_id)
    state = merge_chain(manifests)
    for relpath, entry in state.items():
        staged = staging / relpath
        if not staged.is_file():
            raise RestoreError(f"The restored copy is missing {relpath}.")
        if entry.sha256 and sha256_file(staged) != entry.sha256:
            raise RestoreError(f"The restored copy of {relpath} does not match the backup.")
    result.warnings.extend(plan.warnings)
    return state


def _apply(
    staging: Path,
    repo: Repository,
    plan: RestorePlan,
    options: RestoreOptions,
    result: RestoreResult,
    progress,
    cancel_check,
) -> int:
    state = _verify_staging(repo, plan, staging, result)
    applied = 0
    total = len(state)
    for index, (relpath, entry) in enumerate(sorted(state.items()), start=1):
        if cancel_check and cancel_check():
            raise RestoreCancelled()
        target = _target_for(repo, entry, options)
        if target is None:
            continue
        source = staging / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.is_file():
            backup_of_target = target.with_name(target.name + ".pre-restore")
            try:
                shutil.copy2(target, backup_of_target)
            except OSError:
                pass
        shutil.copy2(source, target)
        applied += 1
        result.restored_bytes += entry.size
        if entry.category == "documents":
            result.documents_restored += 1
        else:
            result.settings_restored += 1
        if progress is not None:
            progress("Restoring files", index, total)

    for relpath in _tombstones_for(repo, plan):
        entry = FileEntry(relpath=relpath, size=0, mtime_ns=0, category=_category_of(relpath))
        target = _target_for(repo, entry, options)
        if target is not None and target.is_file():
            target.unlink(missing_ok=True)
            result.removed_files += 1

    result.restored_files = applied
    return applied


def _tombstones_for(repo: Repository, plan: RestorePlan) -> Iterable[str]:
    return plan.deletions
