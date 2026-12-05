"""
backup/manifest.py
==================
Manifest schema for backup snapshots (F-19 / #19).

Every `.adcbak` archive carries one `manifest.json` describing what it holds:
schema and app version, the snapshot's place in its chain, the original source
roots (recorded here and nowhere else), the file and directory list with sizes,
mtimes and SHA-256 hashes, deletion tombstones and the archive hash.

Payload paths are relative and validated by `backup.paths.safe_rel_path`, so a
manifest can never point outside the restore folder. Stdlib only, no Qt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .paths import UnsafePathError, safe_rel_path

SCHEMA_VERSION = 1
BACKUP_TYPES = ("full", "incremental")
CATEGORIES = ("appdata", "documents")
HASH_CHUNK = 1024 * 1024


class ManifestError(Exception):
    """The manifest is missing fields, invalid, or of an unsupported version."""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path, chunk: int = HASH_CHUNK) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_relpath(value: str, label: str) -> str:
    try:
        return safe_rel_path(value)
    except UnsafePathError as exc:
        raise ManifestError(f"{label}: {exc}") from exc


@dataclass
class FileEntry:
    """One backed-up file inside the payload."""

    relpath: str
    size: int
    mtime_ns: int
    sha256: str = ""
    category: str = "appdata"
    client: str = ""

    def validate(self) -> None:
        self.relpath = _check_relpath(self.relpath, "file relpath")
        if self.size < 0:
            raise ManifestError(f"negative size for {self.relpath}")
        if self.category not in CATEGORIES:
            raise ManifestError(f"unknown category {self.category!r} for {self.relpath}")
        if self.sha256 and len(self.sha256) != 64:
            raise ManifestError(f"malformed sha256 for {self.relpath}")

    @classmethod
    def from_dict(cls, raw: dict) -> "FileEntry":
        entry = cls(
            relpath=str(raw.get("relpath", "")),
            size=int(raw.get("size", 0)),
            mtime_ns=int(raw.get("mtime_ns", 0)),
            sha256=str(raw.get("sha256", "")),
            category=str(raw.get("category", "appdata")),
            client=str(raw.get("client", "")),
        )
        entry.validate()
        return entry


@dataclass
class DirEntry:
    """An empty directory that would otherwise be lost in a file-only archive."""

    relpath: str

    def validate(self) -> None:
        self.relpath = _check_relpath(self.relpath, "directory relpath")

    @classmethod
    def from_dict(cls, raw: dict) -> "DirEntry":
        entry = cls(relpath=str(raw.get("relpath", "")))
        entry.validate()
        return entry


@dataclass
class Manifest:
    snapshot_id: str
    backup_type: str
    chain_id: str
    sequence: int
    created_at: str = field(default_factory=utcnow_iso)
    app_version: str = ""
    platform: str = ""
    schema_version: int = SCHEMA_VERSION
    base_full_id: str = ""
    parent_snapshot_id: str = ""
    roots: dict[str, str] = field(default_factory=dict)
    files: list[FileEntry] = field(default_factory=list)
    dirs: list[DirEntry] = field(default_factory=list)
    deletions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    archive_sha256: str = ""
    encryption: str = "none"

    # -- derived ----------------------------------------------------------
    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def is_full(self) -> bool:
        return self.backup_type == "full"

    def by_category(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.files:
            counts[entry.category] = counts.get(entry.category, 0) + 1
        return counts

    def document_clients(self) -> set[str]:
        return {f.client for f in self.files if f.category == "documents" and f.client}

    def file(self, relpath: str) -> FileEntry | None:
        for entry in self.files:
            if entry.relpath == relpath:
                return entry
        return None

    def sorted_files(self) -> list[FileEntry]:
        return sorted(self.files, key=lambda f: f.relpath)

    # -- validation -------------------------------------------------------
    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ManifestError(
                f"unsupported manifest schema {self.schema_version}; expected {SCHEMA_VERSION}"
            )
        if self.backup_type not in BACKUP_TYPES:
            raise ManifestError(f"unknown backup type {self.backup_type!r}")
        if not self.snapshot_id or not self.chain_id:
            raise ManifestError("snapshot id and chain id are required")
        if not isinstance(self.sequence, int) or self.sequence < 1:
            raise ManifestError(f"invalid sequence {self.sequence!r}")
        _parse_time(self.created_at)
        if self.backup_type == "incremental":
            if not self.base_full_id or not self.parent_snapshot_id:
                raise ManifestError("an incremental needs a base full and a parent snapshot")
        seen: set[str] = set()
        for entry in self.files:
            entry.validate()
            if entry.relpath in seen:
                raise ManifestError(f"duplicate payload entry {entry.relpath}")
            seen.add(entry.relpath)
        for directory in self.dirs:
            directory.validate()
        self.deletions = [_check_relpath(d, "deletion relpath") for d in self.deletions]
        for key, value in self.roots.items():
            if not isinstance(value, (str, Path)):
                raise ManifestError(f"root {key!r} must be a path string")

    # -- serialisation ----------------------------------------------------
    def to_dict(self) -> dict:
        data = asdict(self)
        data["files"] = [asdict(f) for f in self.sorted_files()]
        data["dirs"] = [asdict(d) for d in sorted(self.dirs, key=lambda d: d.relpath)]
        data["deletions"] = sorted(set(self.deletions))
        data["warnings"] = list(self.warnings)
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=1, sort_keys=True)

    @classmethod
    def from_dict(cls, raw: dict) -> "Manifest":
        if not isinstance(raw, dict):
            raise ManifestError("manifest is not a JSON object")
        schema = raw.get("schema_version", SCHEMA_VERSION)
        if schema != SCHEMA_VERSION:
            raise ManifestError(
                f"unsupported manifest schema {schema!r}; expected {SCHEMA_VERSION}"
            )
        manifest = cls(
            snapshot_id=str(raw.get("snapshot_id", "")),
            backup_type=str(raw.get("backup_type", "")),
            chain_id=str(raw.get("chain_id", "")),
            sequence=int(raw.get("sequence", 0) or 0),
            created_at=str(raw.get("created_at", "")),
            app_version=str(raw.get("app_version", "")),
            platform=str(raw.get("platform", "")),
            schema_version=int(schema),
            base_full_id=str(raw.get("base_full_id", "")),
            parent_snapshot_id=str(raw.get("parent_snapshot_id", "")),
            roots={str(k): str(v) for k, v in (raw.get("roots") or {}).items()},
            files=[FileEntry.from_dict(f) for f in raw.get("files") or []],
            dirs=[DirEntry.from_dict(d) for d in raw.get("dirs") or []],
            deletions=[str(d) for d in raw.get("deletions") or []],
            warnings=[str(w) for w in raw.get("warnings") or []],
            archive_sha256=str(raw.get("archive_sha256", "")),
            encryption=str(raw.get("encryption", "none")),
        )
        manifest.validate()
        return manifest

    @classmethod
    def from_json(cls, data: str | bytes) -> "Manifest":
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        try:
            raw = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
        return cls.from_dict(raw)


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"invalid created_at {value!r}") from exc
    if parsed.tzinfo is None:
        raise ManifestError(f"created_at must include a UTC offset: {value!r}")
    return parsed


def deletion_tombstones(previous: Iterable[str], current: Iterable[str]) -> list[str]:
    """Paths present in `previous` but gone from `current`, sorted."""
    return sorted(set(previous) - set(current))
