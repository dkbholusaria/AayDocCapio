"""
backup/inventory.py
===================
Which files must go into a backup (F-19 / #19).

The inventory decides the *set* of files a snapshot covers and describes each
one as a plain :class:`InventoryItem`. It reads metadata only: no zipping, no
hashing, no Qt, no Playwright, no vault import at module level. Every path it
needs arrives as a parameter, so the rules are unit-testable and the caller is
free to read ``download_root_dir`` / download history from the vault itself.

Two categories are collected:

``appdata``
    A strict allow-list rooted at ``app_dir`` (:func:`config._app_dir` in the
    running app). Only the application's own state files are backed up:

    * ``tax_vault.json``, ``assessment_years.json``, ``log_history.json``,
      ``email_log.txt`` and ``challan_draft.json`` (when present);
    * the whole ``BatchReports/`` folder;
    * with ``include_logs``: ``app.log``, ``startup_diag.log``,
      ``open_folder.log`` and the whole ``debug/`` folder.

    Anything else sitting directly in ``app_dir`` (dev notes, screenshots,
    ``__pycache__``, stray exports) is deliberately **not** backed up. An
    allow-list is used instead of "everything except a deny-list" so that a
    developer file or a new tool's scratch output never silently ends up in a
    client's archive, and so the inventory does not change shape every time an
    unrelated file is dropped in the app folder. Session/security material is
    never part of the allow-list.

``documents``
    Client folders under the documents root. The root is the app's
    ``download_root_dir`` setting (see ``app.py`` → ``vault.get_setting(
    "download_root_dir", "")``), which is ``config._default_download_dir()``
    until the user overrides it. Inside it, the app creates one folder per
    client named ``<PAN>-<client name>`` (``app.py``,
    ``f"{pan}-{name_safe}"`` where ``name_safe = "".join(c if c.isalnum() or
    c in " _-" else "" for c in name)``), with subfolders such as ``26AS``,
    ``AIS-TIS``, ``ITR Returns``, ``Filed IT Forms``, ``e-Proceedings`` and
    ``GST-Proceedings``. Every file under such a folder is included, whatever
    its extension. Folders named in ``known_client_folders`` (taken from the
    vault's download history by the caller) are included even when they do not
    match the pattern.

Relpaths are POSIX and relative to the snapshot payload root:
``appdata/<name>``, ``documents/<client folder>/<rest>`` and, for extra
include folders, ``documents/_extra/<basename>/<rest>``. They always pass
through :func:`backup.paths.safe_rel_path`; absolute paths never appear.

Symlinks and junctions are never followed. They are reported as a warning
naming the link and skipped. Temp/noise files, browser profile folders, the
backup destination itself (``excluded_paths``) and ``extra_excludes`` are
skipped and recorded as reasons — never as contents.
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from backup.paths import (
    UnsafePathError,
    is_browser_dir,
    is_client_folder,
    is_excluded_temp,
    is_link,
    is_within,
    safe_rel_path,
)

CATEGORY_APPDATA = "appdata"
CATEGORY_DOCUMENTS = "documents"

#: Application state files backed up from the top of ``app_dir``.
APPDATA_FILES: tuple[str, ...] = (
    "tax_vault.json",
    "assessment_years.json",
    "log_history.json",
    "email_log.txt",
    "challan_draft.json",
)

#: App folders backed up whole from the top of ``app_dir``.
APPDATA_DIRS: tuple[str, ...] = ("BatchReports",)

#: Log files and folders that are only backed up with ``include_logs``.
LOG_FILES: tuple[str, ...] = ("app.log", "startup_diag.log", "open_folder.log")
LOG_DIRS: tuple[str, ...] = ("debug",)

#: Prefix under ``documents/`` for folders given in ``extra_includes``.
EXTRA_PREFIX = "_extra"


@dataclass(frozen=True)
class InventoryItem:
    """One file the backup must contain."""

    source: Path
    relpath: str
    category: str
    client: str = ""
    size: int = 0
    mtime_ns: int = 0


@dataclass
class Inventory:
    """The file set for one snapshot, plus everything skipped and why."""

    items: list[InventoryItem]
    roots: dict[str, str]
    warnings: list[str]
    skipped: list[str]

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.items)

    def by_category(self) -> dict[str, int]:
        counts = {CATEGORY_APPDATA: 0, CATEGORY_DOCUMENTS: 0}
        for item in self.items:
            counts[item.category] = counts.get(item.category, 0) + 1
        return counts


@dataclass
class InventoryOptions:
    """Inputs for :func:`collect`. All paths absolute."""

    app_dir: Path
    documents_root: Path | None
    include_documents: bool = True
    include_logs: bool = False
    include_deleted_clients: bool = True
    extra_includes: list[str] = field(default_factory=list)
    extra_excludes: list[str] = field(default_factory=list)
    known_client_folders: list[str] = field(default_factory=list)
    excluded_paths: list[Path] = field(default_factory=list)


class _Collector:
    def __init__(self, options: InventoryOptions) -> None:
        self.options = options
        self.items: list[InventoryItem] = []
        self.warnings: list[str] = []
        self.skipped: list[str] = []
        self._excluded = [Path(p) for p in options.excluded_paths]
        self._extra_excluded = [Path(p) for p in options.extra_excludes]

    # -- bookkeeping ------------------------------------------------------

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def skip(self, reason: str) -> None:
        if reason not in self.skipped:
            self.skipped.append(reason)

    def _is_excluded(self, path: Path) -> bool:
        for root in self._excluded:
            if is_within(path, root):
                return True
        for root in self._extra_excluded:
            if is_within(path, root):
                return True
        return False

    def _add(self, source: Path, relpath: str, category: str, client: str = "") -> None:
        try:
            rel = safe_rel_path(relpath)
        except UnsafePathError:
            self.warn(f"unsafe relative path skipped: {PurePosixPath(str(relpath)).name}")
            return
        pure = PurePosixPath(rel)
        if pure.is_absolute() or any(part in ("..", "") for part in pure.parts):
            self.warn(f"unsafe relative path skipped: {pure.name}")
            return
        try:
            st = source.stat()
        except OSError:
            self.warn(f"could not read file: {rel}")
            return
        if not stat.S_ISREG(st.st_mode):
            return
        item = InventoryItem(
            source=Path(source),
            relpath=rel,
            category=category,
            client=client,
            size=int(st.st_size),
            mtime_ns=int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        )
        self.items.append(item)

    # -- walkers ----------------------------------------------------------

    def _walk(self, root: Path, rel_prefix: str, category: str,
              client: str = "") -> None:
        """Walk ``root`` recursively, appending files under ``rel_prefix``."""
        if is_link(root):
            self.warn(f"link not followed: {rel_prefix}")
            return
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name)
        except OSError:
            self.warn(f"could not read folder: {rel_prefix}")
            return
        for entry in entries:
            name = entry.name
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            path = Path(entry.path)
            if is_link(path):
                self.warn(f"link not followed: {rel}")
                self.skip(f"link:{rel}")
                continue
            if self._is_excluded(path):
                self.skip(f"excluded:{rel}")
                continue
            if is_browser_dir(name):
                self.skip(f"browser:{rel}")
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                self.warn(f"could not read entry: {rel}")
                continue
            if is_dir:
                self._walk(path, rel, category, client)
                continue
            if is_file:
                if is_excluded_temp(name):
                    self.skip(f"temp:{rel}")
                    continue
                self._add(path, rel, category, client)

    # -- app data ---------------------------------------------------------

    def collect_appdata(self) -> None:
        app_dir = self.options.app_dir
        if not app_dir.is_dir():
            self.warn("appdata folder missing")
            return
        files = list(APPDATA_FILES)
        dirs = list(APPDATA_DIRS)
        if self.options.include_logs:
            files.extend(LOG_FILES)
            dirs.extend(LOG_DIRS)
        seen = set()
        for name in files:
            if name in seen:
                continue
            seen.add(name)
            path = app_dir / name
            rel = f"appdata/{name}"
            if is_link(path):
                self.warn(f"link not followed: {rel}")
                continue
            if not path.is_file():
                continue
            if self._is_excluded(path):
                self.skip(f"excluded:{rel}")
                continue
            self._add(path, rel, CATEGORY_APPDATA)
        for name in dirs:
            path = app_dir / name
            rel = f"appdata/{name}"
            if is_link(path):
                self.warn(f"link not followed: {rel}")
                continue
            if not path.is_dir():
                continue
            if self._is_excluded(path):
                self.skip(f"excluded:{rel}")
                continue
            self._walk(path, rel, CATEGORY_APPDATA)

    # -- documents --------------------------------------------------------

    def collect_documents(self) -> None:
        root = self.options.documents_root
        if not self.options.include_documents:
            return
        if root is None:
            self.warn("documents root not configured")
            self.collect_extras()
            return
        if not root.is_dir():
            self.warn("documents root missing")
            self.collect_extras()
            return

        known = {name.strip() for name in self.options.known_client_folders if name and name.strip()}
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name)
        except OSError:
            self.warn("could not read documents root")
            return
        for entry in entries:
            name = entry.name
            if is_browser_dir(name):
                self.skip(f"browser:{name}")
                continue
            path = Path(entry.path)
            if is_link(path):
                self.warn(f"link not followed: {name}")
                self.skip(f"link:{name}")
                continue
            if not entry.is_dir(follow_symlinks=False):
                self.skip(f"not-a-client-folder:{name}")
                continue
            in_known = name in known
            matches = is_client_folder(name)
            if not in_known and not (matches and self.options.include_deleted_clients):
                self.skip(f"not-a-client-folder:{name}")
                continue
            if self._is_excluded(path):
                self.skip(f"excluded:{name}")
                continue
            self._walk(path, f"documents/{name}", CATEGORY_DOCUMENTS,
                       client=name)

        self.collect_extras()

    def collect_extras(self) -> None:
        seen_names: dict[str, int] = {}
        for raw in self.options.extra_includes:
            path = Path(raw)
            base = path.name or "extra"
            count = seen_names.get(base, 0)
            seen_names[base] = count + 1
            folder = base if count == 0 else f"{base}-{count + 1}"
            rel = f"documents/{EXTRA_PREFIX}/{folder}"
            if not path.is_dir():
                self.warn(f"extra include missing: {folder}")
                continue
            if self._is_excluded(path):
                self.skip(f"excluded:{rel}")
                continue
            try:
                self._walk(path, rel, CATEGORY_DOCUMENTS)
            except OSError:
                self.warn(f"extra include unreadable: {folder}")


def collect(options: InventoryOptions) -> Inventory:
    """Build the snapshot inventory for ``options``.

    Never raises for one unreadable file or folder: the problem becomes a
    warning and the walk continues. Items are sorted by ``relpath`` so manifests
    produced from two runs over unchanged data compare equal.
    """
    app_dir = Path(options.app_dir)
    root = Path(options.documents_root) if options.documents_root else None
    collector = _Collector(options)
    collector.collect_appdata()
    collector.collect_documents()

    items = sorted(collector.items, key=lambda item: item.relpath)
    return Inventory(
        items=items,
        roots={
            CATEGORY_APPDATA: str(app_dir),
            CATEGORY_DOCUMENTS: str(root or ""),
        },
        warnings=sorted(collector.warnings),
        skipped=sorted(collector.skipped),
    )
