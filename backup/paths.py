"""
backup/paths.py
===============
Path rules shared by backup, restore and manifests (F-19 / #19).

Everything that comes out of an archive, or goes into a payload entry, passes
through `safe_rel_path`. The rest are small predicates used by the inventory and
the restore wizard. Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

#: A client document folder is `<PAN>-<client name>`; a PAN is 5 letters,
#: 4 digits, 1 letter (e.g. AABCP1234F).
CLIENT_FOLDER_RE = re.compile(r"^([A-Z]{5}[0-9]{4}[A-Z])-(.+)$")

#: Filenames that are never part of user data: partial downloads, Office lock
#: files and OS metadata.
_EXCLUDED_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
_EXCLUDED_SUFFIXES = (".tmp", ".crdownload", ".part", ".partial")

#: Browser automation state that must never end up in a backup.
_BROWSER_DIR_NAMES = {
    "ms-playwright",
    "playwright",
    "chrome-profile",
    "chrome_profile",
    "browser_data",
    "browserdata",
}


class UnsafePathError(ValueError):
    """A path is absolute, escapes its root, or cannot be stored safely."""


def parse_client_folder(name: str) -> tuple[str, str] | None:
    """Return `(PAN, client name)` for a client folder name, else None."""
    match = CLIENT_FOLDER_RE.match(name)
    if not match:
        return None
    pan, client = match.group(1), match.group(2).strip()
    if not client:
        return None
    return pan, client


def is_client_folder(name: str) -> bool:
    return parse_client_folder(name) is not None


def mask_pan(pan: str) -> str:
    """`AABCP1234F` -> `AABXXXXXXF`-style mask for anything user-visible."""
    pan = (pan or "").strip()
    if len(pan) < 5:
        return "XXXXX"
    return pan[:3] + "X" * (len(pan) - 3)


def is_excluded_temp(name: str) -> bool:
    """True for partial downloads, Office locks and OS metadata files."""
    lowered = name.lower()
    if lowered in _EXCLUDED_NAMES:
        return True
    if lowered.startswith("~$"):
        return True
    return lowered.endswith(_EXCLUDED_SUFFIXES)


def is_browser_dir(name: str) -> bool:
    return name.lower() in _BROWSER_DIR_NAMES


def safe_rel_path(value: str | PurePosixPath) -> str:
    """Normalise `value` to a safe POSIX relative path.

    Rejects absolute paths, Windows drive prefixes, UNC prefixes, `..`
    components, NUL bytes and empty paths. Backslashes are treated as
    separators so a Windows-written path is understood on every platform.
    """
    if value is None:
        raise UnsafePathError("empty path")
    raw = str(value)
    if not raw or not raw.strip():
        raise UnsafePathError("empty path")
    if "\x00" in raw:
        raise UnsafePathError("path contains a NUL byte")
    normalised = raw.replace("\\", "/")
    if normalised.startswith("//"):
        raise UnsafePathError(f"UNC or network path is not allowed: {raw!r}")
    if re.match(r"^[A-Za-z]:", normalised):
        raise UnsafePathError(f"drive-absolute path is not allowed: {raw!r}")
    if normalised.startswith("/"):
        raise UnsafePathError(f"absolute path is not allowed: {raw!r}")
    parts = [part for part in normalised.split("/") if part not in ("", ".")]
    if not parts:
        raise UnsafePathError("empty path")
    if any(part == ".." for part in parts):
        raise UnsafePathError(f"path traversal is not allowed: {raw!r}")
    return "/".join(parts)


def is_safe_rel_path(value: str) -> bool:
    try:
        safe_rel_path(value)
    except UnsafePathError:
        return False
    return True


def resolve_under(root: Path, relpath: str) -> Path:
    """Join a validated relative path under `root` and prove containment."""
    safe = safe_rel_path(relpath)
    root = Path(root).resolve()
    candidate = (root / safe).resolve()
    if candidate != root and root not in candidate.parents:
        raise UnsafePathError(f"path escapes its root: {relpath!r}")
    return candidate


def is_within(child: Path | str, parent: Path | str) -> bool:
    """True when `child` is `parent` or sits below it (after resolving links)."""
    try:
        child_resolved = Path(child).resolve()
        parent_resolved = Path(parent).resolve()
    except OSError:
        return False
    return child_resolved == parent_resolved or parent_resolved in child_resolved.parents


def is_link(path: Path) -> bool:
    """True for symlinks and Windows junctions (never followed by a backup)."""
    path = Path(path)
    try:
        if path.is_symlink():
            return True
    except OSError:
        return False
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            return bool(is_junction())
        except OSError:
            return True
    return False
