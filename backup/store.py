"""
backup/store.py
===============
Persists backup settings in the vault and derives what the engine needs
(F-19 / #19).

Backup settings live under the vault's `settings.backup` key, next to theme and
output-folder keys, so they travel with the rest of the app configuration and
come back with a restore. Nothing secret is stored: the encryption password is
never persisted (ADR-backup-restore, decision 4).

Client folders referenced by download history are collected here so the
inventory can include them even when they no longer match the PAN pattern.

Stdlib only, no Qt.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .paths import is_client_folder
from .settings import BackupSettings

SETTING_KEY = "backup"


def load_settings(vault: Any) -> BackupSettings:
    """Read the stored backup settings, falling back to documented defaults."""
    raw = {}
    getter = getattr(vault, "get_setting", None)
    if callable(getter):
        try:
            stored = getter(SETTING_KEY, {})
        except Exception:  # noqa: BLE001 - a damaged vault must not break startup
            stored = {}
        if isinstance(stored, dict):
            raw = stored
    return BackupSettings.from_dict(raw)


def save_settings(vault: Any, settings: BackupSettings) -> BackupSettings:
    """Store normalised settings and refresh the next scheduled run."""
    clean = settings.normalised()
    if clean.enabled and clean.frequency != "manual":
        clean.next_run_at = _stored_next_run(clean)
    else:
        clean.next_run_at = ""
    updater = getattr(vault, "update_setting", None)
    if callable(updater):
        updater(SETTING_KEY, clean.to_dict())
    return clean


def _stored_next_run(settings: BackupSettings) -> str:
    from .scheduler import compute_next_run

    moment = compute_next_run(settings)
    return moment.astimezone().isoformat(timespec="seconds") if moment else ""


def client_folders_from_history(history: Any) -> list[str]:
    """Client folder names mentioned in download-history paths.

    `history` is the raw `download_history` mapping (PAN -> AY -> doc type ->
    {path}), but any nested dict/list of paths is tolerated so an older vault
    shape still yields folders instead of an exception.
    """
    found: list[str] = []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            path = node.get("path")
            if isinstance(path, str):
                _collect(path, found)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
        elif isinstance(node, str):
            _collect(node, found)

    visit(history)
    return sorted(set(found))


def _collect(path: str, found: list[str]) -> None:
    text = str(path).replace("\\", "/")
    for part in text.split("/"):
        if is_client_folder(part) and part not in found:
            found.append(part)


def known_client_folders(vault: Any) -> list[str]:
    """Client folders from the vault's download history (plus live clients)."""
    raw = {}
    reader = getattr(vault, "_get_raw", None)
    if callable(reader):
        try:
            raw = reader().get("download_history", {}) or {}
        except Exception:  # noqa: BLE001
            raw = {}
    folders = client_folders_from_history(raw)

    # Live clients whose folder may not have a history entry yet.
    for client in _clients(vault):
        pan = str(client.get("pan", "")).strip().upper()
        name = str(client.get("name", "")).strip()
        if not pan or not name:
            continue
        safe = "".join(ch for ch in name if ch.isalnum() or ch in " _-")
        folder = f"{pan}-{safe}"
        if folder not in folders:
            folders.append(folder)
    return sorted(set(folders))


def _clients(vault: Any) -> list[dict]:
    for attribute in ("get_all_assessees", "get_clients"):
        getter = getattr(vault, attribute, None)
        if callable(getter):
            try:
                value = getter()
            except Exception:  # noqa: BLE001
                return []
            if isinstance(value, list):
                return [c for c in value if isinstance(c, dict)]
    return []


def resolve_documents_root(vault: Any, default: Path | None = None) -> Path | None:
    """The download root the app actually uses, or None when unset/missing."""
    getter = getattr(vault, "get_setting", None)
    stored = ""
    if callable(getter):
        try:
            stored = str(getter("download_root_dir", "") or "").strip()
        except Exception:  # noqa: BLE001
            stored = ""
    if stored:
        return Path(stored).expanduser()
    return Path(default).expanduser() if default else None
