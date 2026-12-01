"""
backup/archive.py
=================
Snapshot archives (`.adcbak`) for F-19 / #19.

A snapshot is a ZIP64 archive holding `manifest.json` plus
`payload/<relpath>` entries. Writing is deliberately boring and safe: the
archive is built in a temporary file next to its target, flushed to disk,
verified, and only then renamed into place. Anything that fails, or is
cancelled, deletes the temporary file and leaves the repository untouched.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol, Sequence

from .manifest import FileEntry, Manifest, ManifestError, sha256_bytes, sha256_file
from .paths import UnsafePathError, resolve_under, safe_rel_path

MANIFEST_NAME = "manifest.json"
PAYLOAD_PREFIX = "payload/"
COMPRESSION = zipfile.ZIP_DEFLATED
APP_DATA_PREFIX = "appdata/"


class BackupCancelled(Exception):
    """The user cancelled the run; the destination was left untouched."""


class ArchiveError(Exception):
    """A snapshot archive is missing, unreadable, or fails verification."""


class Progress(Protocol):
    def __call__(
        self,
        files_done: int,
        files_total: int,
        bytes_done: int,
        bytes_total: int,
        current: str,
    ) -> None: ...


@dataclass
class VerifyResult:
    ok: bool
    snapshot_id: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_checked: int = 0
    files_expected: int = 0
    bytes_checked: int = 0
    archive_sha256: str = ""

    def summary(self) -> str:
        if self.ok:
            return (
                f"Verified {self.files_checked} of {self.files_expected} files "
                f"({self.bytes_checked} bytes)."
            )
        return f"Verification failed: {self.errors[0] if self.errors else 'unknown error'}"


def _restrict(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _manifest_payload(manifest: Manifest) -> bytes:
    return json.dumps(manifest.to_dict(), indent=1, sort_keys=True).encode("utf-8")


def _zip_timestamp(mtime_ns: int) -> tuple[int, int, int, int, int, int]:
    """ZIP stores local time without a timezone; use the file's own local time."""
    try:
        stamp = datetime.fromtimestamp(mtime_ns / 1_000_000)
    except (OverflowError, OSError, ValueError):
        stamp = datetime.now()
    if stamp.year < 1980:
        stamp = datetime(1980, 1, 1)
    return (stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second)


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise BackupCancelled()


def write_archive(
    target: Path | str,
    manifest: Manifest,
    sources: Sequence[tuple[Path, FileEntry]],
    progress: Progress | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Manifest:
    """Write `sources` into a verified `.adcbak` archive at `target`.

    `sources` pairs each on-disk file with the manifest entry that describes
    it. The returned manifest carries the final `archive_sha256` (the manifest
    records "" in the payload so the hash describes everything else). An
    existing `target` is never overwritten.
    """
    target = Path(target)
    if target.exists():
        raise ArchiveError(f"snapshot already exists: {target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest.validate()

    total_files = len(sources)
    total_bytes = sum(entry.size for _, entry in sources)
    done_files = 0
    done_bytes = 0

    manifest.archive_sha256 = ""
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".partial", dir=str(target.parent)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        manifest_bytes = _manifest_payload(manifest)
        with zipfile.ZipFile(tmp, "w", compression=COMPRESSION, allowZip64=True) as zf:
            for source, entry in sources:
                _check_cancel(cancel_check)
                arcname = PAYLOAD_PREFIX + safe_rel_path(entry.relpath)
                try:
                    info = zipfile.ZipInfo(arcname, date_time=_zip_timestamp(entry.mtime_ns))
                    info.compress_type = COMPRESSION
                    with open(source, "rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                except FileNotFoundError:
                    # The file vanished between inventory and writing; record a
                    # warning rather than failing the whole backup.
                    manifest.warnings.append(f"skipped missing file: {entry.relpath}")
                    continue
                except OSError as exc:
                    # A locked source file must not abort the whole backup; the
                    # archive may hold a partial entry, so verify it away below.
                    manifest.warnings.append(f"skipped unreadable file: {entry.relpath} ({exc.strerror})")
                    continue
                done_files += 1
                done_bytes += entry.size
                if progress is not None:
                    progress(done_files, total_files, done_bytes, total_bytes, entry.relpath)
            # Keep only the entries that made it in, then write the manifest last
            # so its timestamp is never older than its payload.
            written = {
                name[len(PAYLOAD_PREFIX):]
                for name in zf.namelist()
                if name.startswith(PAYLOAD_PREFIX)
            }
            manifest.files = [f for f in manifest.files if f.relpath in written]
            zf.writestr(MANIFEST_NAME, _manifest_payload(manifest))

        _check_cancel(cancel_check)
        with open(tmp, "rb+") as handle:
            os.fsync(handle.fileno())

        digest = sha256_file(tmp)
        result = verify_archive(tmp, full=True)
        if not result.ok:
            raise ArchiveError(f"the new snapshot failed verification: {result.summary()}")

        _restrict(tmp, 0o600)
        os.replace(tmp, target)
        manifest.archive_sha256 = digest
        return manifest
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_manifest(archive: Path | str) -> Manifest:
    archive = Path(archive)
    if not archive.is_file():
        raise ArchiveError(f"snapshot not found: {archive.name}")
    try:
        with zipfile.ZipFile(archive) as zf:
            data = zf.read(MANIFEST_NAME)
    except KeyError as exc:
        raise ArchiveError(f"{archive.name} has no manifest") from exc
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"{archive.name} is not a readable archive: {exc}") from exc
    try:
        return Manifest.from_json(data)
    except ManifestError as exc:
        raise ArchiveError(f"{archive.name} has an invalid manifest: {exc}") from exc


def verify_archive(
    archive: Path | str,
    full: bool = False,
    sample: int = 5,
) -> VerifyResult:
    """Check integrity, manifest, sizes and hashes of one snapshot.

    Always verifies every `appdata/` entry (the settings and vault) and, unless
    `full` is set, a deterministic sample of document entries.
    """
    archive = Path(archive)
    result = VerifyResult(ok=False)
    if not archive.is_file():
        result.errors.append(f"snapshot not found: {archive.name}")
        return result
    try:
        with zipfile.ZipFile(archive) as zf:
            bad = zf.testzip()
            if bad:
                result.errors.append(f"corrupt entry: {bad}")
                return result
            try:
                manifest = Manifest.from_json(zf.read(MANIFEST_NAME))
            except KeyError:
                result.errors.append("manifest missing")
                return result
            except ManifestError as exc:
                result.errors.append(f"invalid manifest: {exc}")
                return result

            result.snapshot_id = manifest.snapshot_id
            result.files_expected = len(manifest.files)
            names = set(zf.namelist())

            to_check = manifest.sorted_files()
            if not full:
                config = [f for f in to_check if f.relpath.startswith(APP_DATA_PREFIX)]
                docs = [f for f in to_check if not f.relpath.startswith(APP_DATA_PREFIX)]
                if sample > 0 and len(docs) > sample:
                    step = max(1, len(docs) // sample)
                    docs = docs[::step][:sample]
                to_check = config + docs

            for entry in manifest.sorted_files():
                arcname = PAYLOAD_PREFIX + entry.relpath
                if arcname not in names:
                    result.errors.append(f"missing payload entry: {entry.relpath}")
                else:
                    info = zf.getinfo(arcname)
                    if info.file_size != entry.size:
                        result.errors.append(
                            f"size mismatch for {entry.relpath} "
                            f"(archive {info.file_size}, manifest {entry.size})"
                        )

            close = full or sample < 0 or len(zf.namelist()) <= 64
            for entry in to_check:
                arcname = PAYLOAD_PREFIX + entry.relpath
                if arcname not in names:
                    continue
                try:
                    if close:
                        digest = sha256_bytes(zf.read(arcname))
                    else:
                        with zf.open(arcname) as handle:
                            digest = _hash_stream(handle)
                except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                    result.errors.append(f"unreadable entry {entry.relpath}: {exc}")
                    continue
                if entry.sha256 and digest != entry.sha256:
                    result.errors.append(f"sha256 mismatch for {entry.relpath}")
                    continue
                result.files_checked += 1
                result.bytes_checked += entry.size
    except (zipfile.BadZipFile, OSError) as exc:
        result.errors.append(f"unreadable archive: {exc}")
        return result

    result.warnings.extend(manifest.warnings)
    result.archive_sha256 = sha256_file(archive)
    result.ok = not result.errors
    return result


def _hash_stream(handle) -> str:
    import hashlib

    digest = hashlib.sha256()
    while True:
        block = handle.read(1024 * 1024)
        if not block:
            break
        digest.update(block)
    return digest.hexdigest()


def extract_to(
    archive: Path | str,
    staging: Path | str,
    manifest: Manifest | None = None,
    progress: Progress | None = None,
) -> list[str]:
    """Extract `payload/` entries into `staging`, safely.

    Every entry name is re-validated with `safe_rel_path` and resolved under
    `staging`, so a crafted archive cannot write outside it (zip slip). The
    payload prefix is stripped: `payload/appdata/x` becomes `<staging>/appdata/x`.
    """
    archive = Path(archive)
    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    try:
        with zipfile.ZipFile(archive) as zf:
            if manifest is None:
                manifest = Manifest.from_json(zf.read(MANIFEST_NAME))
            payload = [n for n in zf.namelist() if n.startswith(PAYLOAD_PREFIX) and not n.endswith("/")]
            total = len(payload)
            for index, arcname in enumerate(payload, start=1):
                relative = arcname[len(PAYLOAD_PREFIX):]
                try:
                    destination = resolve_under(staging, relative)
                except UnsafePathError as exc:
                    raise ArchiveError(f"unsafe entry in archive: {relative!r}") from exc
                destination.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(arcname) as src, open(destination, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                extracted.append(relative)
                if progress is not None:
                    progress(index, total, 0, 0, relative)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"could not extract {archive.name}: {exc}") from exc
    return extracted
