"""
backup/scheduler.py
===================
Next-run, due and catch-up rules for F-19 / #19 (backup and restore).

Scheduling is in-app only (ADR-backup-restore, decision 5): a timer in the
running application asks `is_due()`, and a run missed while the app was closed
is caught up on the next launch when `catch_up_missed` is set. There is no OS
task scheduler and no daemon.

**All arithmetic is in local wall-clock time.** `run_time` is the user's local
``HH:MM``, and both stored timestamps (`last_run_at`, `next_run_at`) are ISO-8601
— UTC with an offset when written by us, a plain wall clock when an older build
wrote them. Every value is converted to the machine's local time before it is
compared, and a timestamp with no offset is read as local time. Stored values
that cannot be parsed are treated as "never", never raised on.

The shape mirrors `automation/eproc_scheduler.py` (module-level pure functions,
`compute_next_run` / `is_due`): settings are normalised first, then the decision
is a comparison against an injected `now`.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Optional

from .settings import BackupSettings, _parse_datetime, _parse_hhmm

#: A run is "missed" (rather than "just about to fire") only once its scheduled
#: time is this far in the past; the slack covers a timer that fired a little late.
MISSED_GRACE = timedelta(minutes=60)

_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# -- time helpers ---------------------------------------------------------


def _local(now: datetime | None) -> datetime:
    """`now` as a naive local wall clock (aware input is converted, not shifted)."""
    if now is None:
        return datetime.now()
    if now.tzinfo is None:
        return now
    return now.astimezone().replace(tzinfo=None)


def _local_stored(value: datetime | None) -> Optional[datetime]:
    """A stored timestamp as naive local time; ``None`` when absent/malformed."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value  # naive ISO strings are local wall-clock by convention
    return value.astimezone().replace(tzinfo=None)


def _stored(moment: datetime | None) -> str:
    """Store a naive local (or aware) moment as UTC ISO-8601, "" if ``None``."""
    if moment is None:
        return ""
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _next_occurrence(now: datetime, run_at: time, days: set[int]) -> Optional[datetime]:
    """Next `run_at` strictly after `now` on one of `days` (0=Monday).

    Same search as `eproc_scheduler.compute_next_run`: today first when it is
    allowed and still ahead, then up to a week forward. Comparing whole
    datetimes means a run time exactly equal to `now` never counts.
    """
    if not days:
        return None
    candidate = datetime.combine(now.date(), run_at)
    if now.weekday() in days and candidate > now:
        return candidate
    for offset in range(1, 8):
        day = now.date() + timedelta(days=offset)
        if day.weekday() in days:
            return datetime.combine(day, run_at)
    return None


# -- next run -------------------------------------------------------------


def compute_next_run(settings: BackupSettings, now: datetime | None = None) -> Optional[datetime]:
    """When the next backup should run, as naive local time; ``None`` for manual.

    * ``manual``        — never (``None``).
    * ``daily``         — the next `run_time` strictly after now.
    * ``weekly``        — the next `run_time` strictly after now on a chosen weekday.
    * ``every_n_days``  — the next `run_time` at least N days after the last run;
      today or tomorrow when it has never run. Never in the past.
    * ``every_n_hours`` — last run + N hours, or now + N hours when it has never
      run, stepped forward by whole N-hour periods until it is not in the past.
    """
    config = settings.normalised()
    current = _local(now)
    run_at = _parse_hhmm(config.run_time) or time(21, 0)
    last_run = _local_stored(_parse_datetime(config.last_run_at))
    frequency = config.frequency

    if not config.enabled or frequency == "manual":
        return None

    if frequency == "every_n_hours":
        interval = timedelta(hours=config.every_n_hours)
        candidate = (last_run if last_run is not None else current) + interval
        while candidate < current:
            candidate += interval
        return candidate

    if frequency == "every_n_days":
        if last_run is None:
            return _first_daily_slot(current, run_at)
        # "At least N days after the last run" is a floor on the day, not a
        # grid: once the floor has passed, the next occurrence of run_time
        # (today, or tomorrow if today's time has gone) is the next slot.
        earliest = last_run.date() + timedelta(days=config.every_n_days)
        candidate = datetime.combine(max(current.date(), earliest), run_at)
        if candidate <= current:
            candidate += timedelta(days=1)
        return candidate

    # daily and weekly share the "next run_time on an allowed weekday" search.
    days = set(config.weekdays) if frequency == "weekly" else {0, 1, 2, 3, 4, 5, 6}
    return _next_occurrence(current, run_at, days)


def _first_daily_slot(now: datetime, run_at: time) -> datetime:
    """Today's `run_time` when still ahead, else tomorrow's."""
    candidate = datetime.combine(now.date(), run_at)
    if candidate > now:
        return candidate
    return candidate + timedelta(days=1)


# -- decisions ------------------------------------------------------------


def is_due(settings: BackupSettings, now: datetime | None = None) -> bool:
    """True when a scheduled run should start now.

    Manual backups are never "due" — the user starts them. Otherwise the stored
    `next_run_at` must exist, parse, and be at or before now.
    """
    config = settings.normalised()
    if not config.enabled or config.frequency == "manual":
        return False
    next_run = _local_stored(_parse_datetime(config.next_run_at))
    if next_run is None:
        return False
    return _local(now) >= next_run


def missed_run(settings: BackupSettings, now: datetime | None = None) -> bool:
    """True when a run was missed while the app was closed and should catch up.

    Kept deliberately simple: the last known `next_run_at` is more than
    `MISSED_GRACE` (60 minutes) in the past, and no run has been recorded since
    it was scheduled (`last_run_at` is empty or older than `next_run_at`).
    A due run — even one more than an hour late — therefore counts as missed,
    which is exactly the "launch today, next run was yesterday evening" case.
    Only active with `enabled` and `catch_up_missed`; a malformed stored value
    is "never", not a missed run.
    """
    config = settings.normalised()
    if not config.enabled or not config.catch_up_missed or config.frequency == "manual":
        return False
    next_run = _local_stored(_parse_datetime(config.next_run_at))
    current = _local(now)
    if next_run is None or current - next_run <= MISSED_GRACE:
        return False
    last_run = _local_stored(_parse_datetime(config.last_run_at))
    return last_run is None or last_run < next_run


def record_result(
    settings: BackupSettings,
    result: str,
    message: str = "",
    now: datetime | None = None,
) -> BackupSettings:
    """Return a copy with the run result recorded and the next run computed.

    The returned `next_run_at` is worked out from `now`, so a run that finished
    late schedules from the real finish time. A caller that wants the run's
    timestamps persisted can simply save the returned settings.
    """
    config = settings.normalised()
    stamp = _local(now)
    config.last_run_at = _stored(stamp)
    config.last_result = result
    config.last_message = message
    config.next_run_at = _stored(compute_next_run(config, stamp))
    return config


def next_run_label(settings: BackupSettings, now: datetime | None = None) -> str:
    """Short status line for the settings panel, e.g. "Today 21:00".

    Wording order: "Not scheduled" (manual / disabled / no computable next run),
    "Due now", "In less than a minute", "In N minutes", "In N hours" (within six
    hours), then clock wording — "Today HH:MM", "Tomorrow HH:MM", "Mon HH:MM"
    within the coming week, "28 Dec 2026 10:00" beyond that.
    """
    config = settings.normalised()
    if not config.enabled or config.frequency == "manual":
        return "Not scheduled"
    current = _local(now)
    upcoming = _local_stored(_parse_datetime(config.next_run_at))
    if upcoming is None:
        upcoming = compute_next_run(config, current)
        if upcoming is None:
            return "Not scheduled"

    delta = upcoming - current
    if delta <= timedelta(0):
        return "Due now"
    if delta < timedelta(minutes=1):
        return "In less than a minute"
    if delta < timedelta(hours=1):
        minutes = max(1, int(delta.total_seconds() // 60))
        return f"In {minutes} minute{'' if minutes == 1 else 's'}"
    if delta < timedelta(hours=6):
        hours = max(1, int(delta.total_seconds() // 3600))
        return f"In {hours} hour{'' if hours == 1 else 's'}"

    clock = upcoming.strftime("%H:%M")
    days = (upcoming.date() - current.date()).days
    if days == 0:
        return f"Today {clock}"
    if days == 1:
        return f"Tomorrow {clock}"
    if 2 <= days <= 6:
        return f"{_WEEKDAY_NAMES[upcoming.weekday()]} {clock}"
    return f"{upcoming:%d %b %Y} {clock}"
