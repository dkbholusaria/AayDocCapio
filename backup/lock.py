"""
backup/lock.py
==============
Repository lock for F-19 / #19 (backup and restore).

Two backups, or a backup and a restore, must never write the same repository at
once. The lock is a file created with `O_CREAT | O_EXCL`, so the check and the
creation are one atomic step on every supported platform. The file records who
holds it, which makes a stale lock (a crashed run) visible and safe to reclaim.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

LOCK_NAME = ".lock"
DEFAULT_STALE_SECONDS = 6 * 60 * 60


class LockBusy(Exception):
    """Another backup or restore already holds the repository lock."""

    def __init__(self, holder: dict | None = None):
        self.holder = holder or {}
        who = self.holder.get("purpose") or "another backup"
        pid = self.holder.get("pid")
        detail = f" ({who}, pid {pid})" if pid else f" ({who})"
        super().__init__("The backup repository is busy" + detail)


class RepositoryLock:
    """A cross-process lock file inside the backup repository.

    Usage::

        with RepositoryLock(repository_dir, purpose="backup"):
            ...

    A lock whose file is older than `stale_seconds` is treated as abandoned and
    reclaimed, because an interrupted run must never block the user forever.
    """

    def __init__(
        self,
        repository_dir: Path | str,
        purpose: str = "backup",
        stale_seconds: float = DEFAULT_STALE_SECONDS,
    ):
        self.path = Path(repository_dir) / LOCK_NAME
        self.purpose = purpose
        self.stale_seconds = stale_seconds
        self._held = False

    # -- lifecycle --------------------------------------------------------
    def acquire(self, timeout: float = 0.0) -> "RepositoryLock":
        deadline = time.monotonic() + max(0.0, timeout)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                self._create()
                return self
            except FileExistsError:
                holder = self.read_holder()
                if self._is_stale():
                    self._reclaim()
                    continue
                if time.monotonic() >= deadline:
                    raise LockBusy(holder) from None
                time.sleep(0.2)

    def release(self) -> None:
        if not self._held:
            return
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            # A lock we cannot delete is still ours to ignore; dropping the flag
            # keeps the repository usable rather than raising from cleanup.
            pass
        finally:
            self._held = False

    def __enter__(self) -> "RepositoryLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    # -- helpers ----------------------------------------------------------
    def read_holder(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _create(self) -> None:
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "purpose": self.purpose,
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
        except BaseException:
            self.path.unlink(missing_ok=True)
            raise
        self._held = True

    def _is_stale(self) -> bool:
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return False
        return age > self.stale_seconds

    def _reclaim(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
