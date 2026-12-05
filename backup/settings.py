"""
backup/settings.py
==================
Backup settings for F-19 / #19 (backup and restore).

`BackupSettings` is the single description of what the user wants backed up
and how often. It is a plain dataclass, persisted as JSON next to the rest of
the app configuration, so nothing here touches the filesystem, Qt or the vault.

Three layers are kept deliberately separate:

* the dataclass itself, with the documented defaults;
* `normalised()`, which clamps and repairs a value that came from disk or a
  dialog (unknown frequency -> ``manual``, out-of-range numbers -> nearest
  allowed value, malformed timestamps -> empty);
* `validate()`, which reports blocking, user-facing problems in the values as
  supplied, and `warnings()`, which reports notes that do not block a save.

Encryption is optional and off by default. The password is never stored, so a
scheduled run of an encrypted repository needs the user present; that fact is
a warning, not a validation error (ADR-backup-restore, decision 4).

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, time, timezone
from typing import Any

FREQUENCIES = ("manual", "daily", "weekly", "every_n_days", "every_n_hours")

#: Values `last_result` may hold. "" means "no run recorded yet".
RESULT_VALUES = ("", "ok", "failed", "cancelled", "skipped")

DEFAULT_RUN_TIME = "21:00"
ALL_WEEKDAYS = (0, 1, 2, 3, 4, 5, 6)

MIB = 1024 ** 2
GIB = 1024 ** 3
MIN_MAX_SIZE_BYTES = 100 * MIB
DEFAULT_MAX_SIZE_BYTES = 10 * GIB

_ENCRYPTION_SCHEDULE_NOTE = (
    "Scheduled backups of an encrypted repository need the password entered at run time."
)

_RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


# -- tolerant converters --------------------------------------------------
# Same shape as automation/eproc_scheduler.py: a stored value of the wrong
# type must never raise, it falls back to the documented default instead.


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return default


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _as_choice(value: Any, choices: tuple[str, ...], default: str) -> str:
    if isinstance(value, str) and value.strip().lower() in choices:
        return value.strip().lower()
    return default


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _parse_hhmm(value: Any) -> time | None:
    """Parse a strict ``HH:MM`` 24-hour time, or return ``None``."""
    if isinstance(value, time):
        return value
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return time(hour, minute)
    return None


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp; malformed values are simply ``None``."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


def _iso_timestamp(value: Any) -> str:
    """Canonical stored form: UTC with offset for aware, wall clock for naive."""
    parsed = _parse_datetime(value)
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        return parsed.isoformat(timespec="seconds")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _clean_weekdays(value: Any) -> list[int] | None:
    """Valid weekdays in order, deduplicated; ``None`` when not a list at all."""
    if not isinstance(value, (list, tuple, set)):
        return None
    days: list[int] = []
    for item in value:
        if isinstance(item, bool):
            continue
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= day <= 6 and day not in days:
            days.append(day)
    return sorted(days)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _is_weekday(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        day = int(value)
    except (TypeError, ValueError):
        return False
    return 0 <= day <= 6


@dataclass
class BackupSettings:
    """User's backup preferences, including the last run and next run times."""

    destination: str = ""              # user-chosen folder; repository lives in <destination>/AayDocCapio-Backups
    enabled: bool = False
    frequency: str = "manual"
    run_time: str = "21:00"            # "HH:MM", local time
    weekdays: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])  # 0=Monday
    every_n_days: int = 1
    every_n_hours: int = 24
    full_every_n: int = 10             # incrementals between forced fulls
    full_every_days: int = 30
    max_size_bytes: int = 10 * 1024 ** 3
    keep_chains: int = 3
    max_age_days: int = 90
    include_documents: bool = True
    include_logs: bool = False
    include_deleted_clients: bool = True
    extra_includes: list[str] = field(default_factory=list)
    extra_excludes: list[str] = field(default_factory=list)
    encryption_enabled: bool = False
    notify: bool = True
    catch_up_missed: bool = True
    last_run_at: str = ""              # ISO-8601 UTC, "" = never
    last_result: str = ""              # "ok" | "failed" | "cancelled" | "skipped" | ""
    last_message: str = ""             # short user-facing text, no secrets
    next_run_at: str = ""              # ISO-8601 UTC

    # -- validation -------------------------------------------------------
    def validate(self) -> list[str]:
        """Return blocking, user-facing problems; an empty list means valid.

        Values are checked as supplied, not repaired first: a dialog should
        tell the user *why* a number it just collected is rejected instead of
        silently saving a clamped value. `normalised()` is the repair path.
        """
        problems: list[str] = []
        if self.enabled and not (isinstance(self.destination, str) and self.destination.strip()):
            problems.append("Choose a backup folder before enabling scheduled backups.")

        if _as_choice(self.frequency, FREQUENCIES, "") == "":
            problems.append("Choose how often backups run.")

        if not isinstance(self.run_time, str) or not _RUN_TIME_RE.match(self.run_time.strip()):
            problems.append("Run time must be a time of day in HH:MM (00:00-23:59).")

        if (_number(self.every_n_days) or 0) < 1:
            problems.append("Days between backups must be at least 1.")
        if (_number(self.every_n_hours) or 0) < 1:
            problems.append("Hours between backups must be at least 1.")
        if (_number(self.full_every_n) or 0) < 1:
            problems.append("A full backup must run at least every 1 backup.")
        if (_number(self.full_every_days) or 0) < 1:
            problems.append("A full backup must run at least every 1 day.")
        if (_number(self.max_size_bytes) or 0) < MIN_MAX_SIZE_BYTES:
            problems.append("Maximum repository size must be at least 100 MB.")
        if (_number(self.keep_chains) or 0) < 1:
            problems.append("Keep at least 1 backup set.")
        if (_number(self.max_age_days) or 0) < 1:
            problems.append("Delete backups older than at least 1 day.")

        if not isinstance(self.weekdays, (list, tuple, set)):
            problems.append("Choose at least one weekday for weekly backups.")
        else:
            invalid = [day for day in self.weekdays if not _is_weekday(day)]
            if invalid:
                problems.append("One or more selected weekdays are invalid.")
            elif self.frequency == "weekly" and not self.weekdays:
                problems.append("Choose at least one weekday for weekly backups.")
        return problems

    def warnings(self) -> list[str]:
        """Non-blocking notes to show next to the settings, not to block a save."""
        notes: list[str] = []
        if self.encryption_enabled and self.frequency != "manual":
            notes.append(_ENCRYPTION_SCHEDULE_NOTE)
        return notes

    # -- repair -----------------------------------------------------------
    def normalised(self) -> "BackupSettings":
        """Return a repaired copy: clamped numbers, canonical values, safe types.

        Unknown frequencies fall back to ``manual`` and malformed timestamps to
        an empty string ("never"). Weekdays given as a non-list fall back to the
        default week; an explicit empty list is kept empty so `validate()` can
        explain it instead of the scheduler silently picking days for the user.
        """
        destination = self.destination.strip() if isinstance(self.destination, str) else ""
        frequency = _as_choice(self.frequency, FREQUENCIES, "manual")
        run_at = _parse_hhmm(self.run_time) or time(21, 0)
        weekdays = _clean_weekdays(self.weekdays)
        if weekdays is None:
            weekdays = list(ALL_WEEKDAYS)

        values = {
            "destination": destination,
            "enabled": _as_bool(self.enabled, False),
            "frequency": frequency,
            "run_time": run_at.strftime("%H:%M"),
            "weekdays": weekdays,
            "every_n_days": _as_int(self.every_n_days, 1, 1, 3650),
            "every_n_hours": _as_int(self.every_n_hours, 24, 1, 87_600),
            "full_every_n": _as_int(self.full_every_n, 10, 1, 1000),
            "full_every_days": _as_int(self.full_every_days, 30, 1, 3650),
            "max_size_bytes": _as_int(
                self.max_size_bytes, DEFAULT_MAX_SIZE_BYTES,
                MIN_MAX_SIZE_BYTES, 100 * 1024 ** 4),
            "keep_chains": _as_int(self.keep_chains, 3, 1, 1000),
            "max_age_days": _as_int(self.max_age_days, 90, 1, 36_500),
            "include_documents": _as_bool(self.include_documents, True),
            "include_logs": _as_bool(self.include_logs, False),
            "include_deleted_clients": _as_bool(self.include_deleted_clients, True),
            "extra_includes": _as_str_list(self.extra_includes),
            "extra_excludes": _as_str_list(self.extra_excludes),
            "encryption_enabled": _as_bool(self.encryption_enabled, False),
            "notify": _as_bool(self.notify, True),
            "catch_up_missed": _as_bool(self.catch_up_missed, True),
            "last_run_at": _iso_timestamp(self.last_run_at),
            "last_result": _as_choice(self.last_result, RESULT_VALUES, ""),
            "last_message": str(self.last_message or "").strip(),
            "next_run_at": _iso_timestamp(self.next_run_at),
        }
        return type(self)(**values)

    # -- serialisation ----------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "BackupSettings":
        """Build settings from stored JSON, tolerating unknown keys and bad types.

        Unknown keys are ignored. Wrong or out-of-range values are repaired by
        `normalised()`, so loading a damaged settings file still yields usable
        defaults rather than an exception.
        """
        source = raw if isinstance(raw, dict) else {}
        known = {item.name for item in fields(cls)}
        values = {key: value for key, value in source.items() if key in known}
        return cls(**values).normalised()
