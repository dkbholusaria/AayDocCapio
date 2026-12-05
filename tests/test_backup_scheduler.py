"""Tests for backup settings and the in-app backup scheduler (F-19 / #19).

Everything here is synthetic: fixed local datetimes are injected as `now`, and
no file, vault or Qt is touched. The scheduler math is local-time based, so the
datetimes below are naive local wall clocks and must be read as such.

Run with:
    .venv/bin/python -m pytest tests/test_backup_scheduler.py -q
"""

import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.scheduler import (
    MISSED_GRACE,
    compute_next_run,
    is_due,
    missed_run,
    next_run_label,
    record_result,
)
from backup.settings import (
    FREQUENCIES,
    MIN_MAX_SIZE_BYTES,
    BackupSettings,
)

# 2026-11-30 is a Monday.
MONDAY = datetime(2026, 11, 30, 20, 0)          # before the default 21:00 run
MONDAY_NOON = datetime(2026, 11, 30, 12, 0)
TUESDAY = datetime(2026, 12, 1, 12, 0)
SATURDAY = datetime(2026, 12, 5, 12, 0)


def scheduled(**overrides):
    """An enabled, daily schedule at 21:00 local unless overridden."""
    values = {"enabled": True, "frequency": "daily", "destination": "/tmp/backups"}
    values.update(overrides)
    return BackupSettings(**values)


# -- defaults -------------------------------------------------------------


def test_defaults_match_the_confirmed_policy():
    settings = BackupSettings()
    assert settings.destination == ""
    assert settings.enabled is False
    assert settings.frequency == "manual"
    assert FREQUENCIES == ("manual", "daily", "weekly", "every_n_days", "every_n_hours")
    assert settings.run_time == "21:00"
    assert settings.weekdays == [0, 1, 2, 3, 4, 5, 6]
    assert settings.every_n_days == 1
    assert settings.every_n_hours == 24
    assert settings.full_every_n == 10
    assert settings.full_every_days == 30
    assert settings.max_size_bytes == 10 * 1024 ** 3
    assert settings.keep_chains == 3
    assert settings.max_age_days == 90
    assert settings.include_documents is True
    assert settings.include_logs is False
    assert settings.include_deleted_clients is True
    assert settings.extra_includes == []
    assert settings.extra_excludes == []
    assert settings.encryption_enabled is False
    assert settings.notify is True
    assert settings.catch_up_missed is True
    assert settings.last_run_at == ""
    assert settings.last_result == ""
    assert settings.last_message == ""
    assert settings.next_run_at == ""


def test_default_settings_are_valid_and_manual_is_never_due():
    settings = BackupSettings()
    assert settings.validate() == []
    assert settings.warnings() == []
    assert not is_due(settings, MONDAY)
    assert compute_next_run(settings, MONDAY) is None
    assert next_run_label(settings, MONDAY) == "Not scheduled"


def test_default_mutable_fields_are_not_shared():
    first = BackupSettings()
    first.weekdays.append(7)
    first.extra_excludes.append("*.tmp")
    assert BackupSettings().weekdays == [0, 1, 2, 3, 4, 5, 6]
    assert BackupSettings().extra_excludes == []


def test_to_dict_round_trips():
    settings = scheduled(frequency="weekly", weekdays=[0, 2], keep_chains=5)
    raw = settings.to_dict()
    assert raw["frequency"] == "weekly"
    assert raw["keep_chains"] == 5
    assert BackupSettings.from_dict(raw) == settings


# -- tolerant loading -----------------------------------------------------


def test_from_dict_ignores_unknown_keys():
    settings = BackupSettings.from_dict({"destination": "/tmp/x", "mystery": 42, "schema": {}})
    assert settings.destination == "/tmp/x"
    assert not hasattr(settings, "mystery")


def test_from_dict_falls_back_on_wrong_types():
    settings = BackupSettings.from_dict(
        {
            "enabled": "yes",
            "keep_chains": "not a number",
            "max_age_days": None,
            "include_logs": "false",
            "weekdays": "Monday",
            "run_time": 2100,
            "frequency": "hourly",
            "extra_includes": "C:/x",
            "last_message": None,
            "notify": 0,
        }
    )
    assert settings.enabled is True
    assert settings.keep_chains == 3
    assert settings.max_age_days == 90
    assert settings.include_logs is False
    assert settings.weekdays == [0, 1, 2, 3, 4, 5, 6]
    assert settings.run_time == "21:00"
    assert settings.frequency == "manual"
    assert settings.extra_includes == []
    assert settings.last_message == ""
    assert settings.notify is False


def test_from_dict_clamps_out_of_range_numbers():
    settings = BackupSettings.from_dict(
        {"every_n_hours": 0, "max_size_bytes": 1, "keep_chains": -4, "weekdays": [3, 1, 3, 9, -1]}
    )
    assert settings.every_n_hours == 1
    assert settings.max_size_bytes == MIN_MAX_SIZE_BYTES
    assert settings.keep_chains == 1
    assert settings.weekdays == [1, 3]


def test_from_dict_treats_garbage_timestamps_as_never():
    settings = BackupSettings.from_dict({"last_run_at": "yesterday", "next_run_at": "2026-13-45"})
    assert settings.last_run_at == ""
    assert settings.next_run_at == ""


def test_from_dict_non_dict_input_is_defaults():
    assert BackupSettings.from_dict(None) == BackupSettings()  # type: ignore[arg-type]
    assert BackupSettings.from_dict("nope") == BackupSettings()  # type: ignore[arg-type]


def test_from_dict_normalises_stored_timestamps_to_utc():
    settings = BackupSettings.from_dict(
        {"next_run_at": "2026-11-30T21:00:00+05:30", "last_result": "OK"}
    )
    assert settings.next_run_at == "2026-11-30T15:30:00+00:00"
    assert settings.last_result == "ok"


def test_normalised_repairs_without_touching_the_original():
    settings = BackupSettings(frequency="Fortnightly", run_time="9:5", every_n_days=0)
    fixed = settings.normalised()
    assert fixed.frequency == "manual"
    assert fixed.run_time == "09:05"
    assert fixed.every_n_days == 1
    assert settings.frequency == "Fortnightly"


# -- validation -----------------------------------------------------------


def test_valid_schedule_has_no_problems():
    settings = scheduled(frequency="weekly", weekdays=[0, 3], run_time="23:59")
    assert settings.validate() == []


def test_destination_required_only_when_enabled():
    assert BackupSettings(enabled=True).validate() == [
        "Choose a backup folder before enabling scheduled backups."
    ]
    assert BackupSettings(enabled=True, destination="   ").validate()
    assert BackupSettings(enabled=False, destination="").validate() == []


@pytest.mark.parametrize("run_time", ["", "24:00", "21:60", "2100", "9:5", "21:00:00", "aa:bb"])
def test_run_time_must_be_hh_mm(run_time):
    assert "Run time must be a time of day in HH:MM (00:00-23:59)." in BackupSettings(
        run_time=run_time
    ).validate()


@pytest.mark.parametrize("run_time", ["00:00", "09:05", "23:59"])
def test_run_time_accepts_every_valid_boundary(run_time):
    assert BackupSettings(run_time=run_time).validate() == []


@pytest.mark.parametrize(
    "field_name,message",
    [
        ("every_n_days", "Days between backups must be at least 1."),
        ("every_n_hours", "Hours between backups must be at least 1."),
        ("full_every_n", "A full backup must run at least every 1 backup."),
        ("full_every_days", "A full backup must run at least every 1 day."),
        ("keep_chains", "Keep at least 1 backup set."),
        ("max_age_days", "Delete backups older than at least 1 day."),
    ],
)
def test_minimum_one_rules(field_name, message):
    assert message in BackupSettings(**{field_name: 0}).validate()
    assert BackupSettings(**{field_name: 1}).validate() == []


def test_size_cap_floor_is_100_mb():
    message = "Maximum repository size must be at least 100 MB."
    assert message in BackupSettings(max_size_bytes=MIN_MAX_SIZE_BYTES - 1).validate()
    assert BackupSettings(max_size_bytes=MIN_MAX_SIZE_BYTES).validate() == []


def test_weekdays_must_be_a_non_empty_subset_of_zero_to_six():
    message = "Choose at least one weekday for weekly backups."
    assert message in BackupSettings(frequency="weekly", weekdays=[]).validate()
    assert message in BackupSettings(frequency="weekly", weekdays="Mon").validate()
    assert "One or more selected weekdays are invalid." in BackupSettings(
        frequency="weekly", weekdays=[0, 7]
    ).validate()
    assert BackupSettings(frequency="weekly", weekdays=[6]).validate() == []
    assert BackupSettings(frequency="weekly", weekdays=[0, 1, 2, 3, 4, 5, 6]).validate() == []


def test_encryption_with_a_schedule_is_a_warning_not_an_error():
    settings = scheduled(frequency="daily", encryption_enabled=True)
    assert settings.validate() == []
    assert settings.warnings() == [
        "Scheduled backups of an encrypted repository need the password entered at run time."
    ]
    manual = BackupSettings(encryption_enabled=True)
    assert manual.validate() == []
    assert manual.warnings() == []


def test_unknown_frequency_is_a_validation_problem():
    assert BackupSettings(frequency="hourly").validate() == ["Choose how often backups run."]


# -- next run -------------------------------------------------------------


def test_manual_has_no_next_run():
    assert compute_next_run(scheduled(frequency="manual"), MONDAY) is None


def test_disabled_has_no_next_run():
    assert compute_next_run(scheduled(enabled=False), MONDAY) is None


def test_daily_runs_later_today():
    assert compute_next_run(scheduled(), MONDAY) == datetime(2026, 11, 30, 21, 0)


def test_daily_at_exactly_run_time_moves_to_tomorrow():
    now = datetime(2026, 11, 30, 21, 0)
    assert compute_next_run(scheduled(), now) == datetime(2026, 12, 1, 21, 0)


def test_daily_after_run_time_moves_to_tomorrow():
    now = datetime(2026, 11, 30, 22, 0)
    assert compute_next_run(scheduled(), now) == datetime(2026, 12, 1, 21, 0)


def test_daily_crosses_month_and_year_boundary_at_midnight():
    now = datetime(2026, 12, 31, 23, 59)
    assert compute_next_run(scheduled(run_time="00:00"), now) == datetime(2027, 1, 1, 0, 0)


def test_daily_midnight_boundary_exactly_at_midnight():
    now = datetime(2026, 12, 1, 0, 0)
    assert compute_next_run(scheduled(run_time="00:00"), now) == datetime(2026, 12, 2, 0, 0)


def test_weekly_rolls_over_to_next_selected_day():
    # Monday evening, weekly on Wednesdays only.
    settings = scheduled(frequency="weekly", weekdays=[2])
    assert compute_next_run(settings, MONDAY) == datetime(2026, 12, 2, 21, 0)


def test_weekly_rolls_to_next_week_after_the_last_selected_day():
    # Saturday, weekly on Monday and Friday: next is the following Monday.
    settings = scheduled(frequency="weekly", weekdays=[0, 4])
    assert compute_next_run(settings, SATURDAY) == datetime(2026, 12, 7, 21, 0)


def test_weekly_same_day_uses_run_time():
    settings = scheduled(frequency="weekly", weekdays=[0])
    assert compute_next_run(settings, MONDAY) == datetime(2026, 11, 30, 21, 0)
    after = datetime(2026, 11, 30, 21, 30)
    assert compute_next_run(settings, after) == datetime(2026, 12, 7, 21, 0)


def test_weekly_with_no_weekdays_has_no_next_run():
    assert compute_next_run(scheduled(frequency="weekly", weekdays=[]), MONDAY) is None


def test_every_n_days_never_run_uses_today_or_tomorrow():
    settings = scheduled(frequency="every_n_days", every_n_days=4)
    assert compute_next_run(settings, MONDAY) == datetime(2026, 11, 30, 21, 0)
    late = datetime(2026, 11, 30, 21, 30)
    assert compute_next_run(settings, late) == datetime(2026, 12, 1, 21, 0)


def test_every_n_days_waits_n_days_after_the_last_run():
    settings = scheduled(frequency="every_n_days", every_n_days=3,
                         last_run_at="2026-11-30T21:00:00")
    assert compute_next_run(settings, TUESDAY) == datetime(2026, 12, 3, 21, 0)


def test_every_n_days_never_returns_the_past():
    settings = scheduled(frequency="every_n_days", every_n_days=2,
                         last_run_at="2026-11-20T21:00:00")
    result = compute_next_run(settings, TUESDAY)
    assert result > TUESDAY
    assert result == datetime(2026, 12, 1, 21, 0)


def test_every_n_days_respects_the_floor_from_a_recent_run():
    settings = scheduled(frequency="every_n_days", every_n_days=2,
                         last_run_at="2026-12-02T21:00:00")
    assert compute_next_run(settings, TUESDAY) == datetime(2026, 12, 4, 21, 0)


def test_every_n_hours_never_run_is_now_plus_n():
    settings = scheduled(frequency="every_n_hours", every_n_hours=6)
    assert compute_next_run(settings, MONDAY) == MONDAY + timedelta(hours=6)


def test_every_n_hours_uses_last_run_and_bumps_forward():
    settings = scheduled(frequency="every_n_hours", every_n_hours=4,
                         last_run_at="2026-11-30T18:00:00")
    assert compute_next_run(settings, MONDAY) == datetime(2026, 11, 30, 22, 0)
    stale = scheduled(frequency="every_n_hours", every_n_hours=3,
                      last_run_at="2026-11-29T04:00:00")
    bumped = compute_next_run(stale, MONDAY)
    base = datetime(2026, 11, 29, 4, 0)
    assert bumped > MONDAY
    assert (bumped - base) % timedelta(hours=3) == timedelta(0)
    assert bumped - timedelta(hours=3) <= MONDAY


def test_every_n_hours_at_the_exact_slot_is_due_now():
    settings = scheduled(frequency="every_n_hours", every_n_hours=4,
                         last_run_at="2026-11-30T16:00:00")
    assert compute_next_run(settings, MONDAY) == MONDAY


def test_malformed_last_run_is_treated_as_never_run():
    for frequency in ("daily", "weekly", "every_n_days", "every_n_hours"):
        settings = scheduled(frequency=frequency, last_run_at="not-a-date",
                             every_n_hours=2)
        assert compute_next_run(settings, MONDAY) is not None


def test_aware_now_is_converted_to_local_wall_clock():
    aware = MONDAY.astimezone()  # the same local 20:00, now with an offset
    assert aware.tzinfo is not None
    assert compute_next_run(scheduled(), aware) == compute_next_run(scheduled(), MONDAY)


# -- due ------------------------------------------------------------------


def test_due_when_next_run_is_reached():
    settings = scheduled(next_run_at="2026-11-30T19:30:00")
    assert is_due(settings, MONDAY)
    assert is_due(settings, datetime(2026, 11, 30, 19, 30))


def test_not_due_before_next_run():
    settings = scheduled(next_run_at="2026-11-30T21:00:00")
    assert not is_due(settings, MONDAY)


def test_disabled_schedule_is_never_due():
    settings = scheduled(enabled=False, next_run_at="2026-11-01T00:00:00")
    assert not is_due(settings, MONDAY)


def test_manual_frequency_is_never_due_even_with_a_stale_timestamp():
    settings = scheduled(frequency="manual", next_run_at="2026-11-01T00:00:00")
    assert not is_due(settings, MONDAY)


def test_missing_or_malformed_next_run_is_not_due():
    assert not is_due(scheduled(next_run_at=""), MONDAY)
    assert not is_due(scheduled(next_run_at="soon"), MONDAY)
    assert not is_due(scheduled(next_run_at="2026-02-30T21:00:00"), MONDAY)


def test_due_compares_utc_offsets_correctly():
    # 21:00+05:30 is 15:30 UTC; whatever the machine zone, the local half of
    # the comparison must land on the same instant.
    stamp = "2026-11-30T21:00:00+05:30"
    moment = datetime.fromisoformat(stamp).astimezone()
    assert is_due(scheduled(next_run_at=stamp), moment)
    assert not is_due(scheduled(next_run_at=stamp), moment - timedelta(seconds=1))


# -- missed run -----------------------------------------------------------


def test_missed_run_when_next_run_is_over_an_hour_past():
    settings = scheduled(next_run_at="2026-11-30T18:00:00")
    assert missed_run(settings, MONDAY)


def test_not_missed_within_the_grace_window():
    settings = scheduled(next_run_at=(MONDAY - MISSED_GRACE).isoformat())
    assert not missed_run(settings, MONDAY)


def test_not_missed_when_no_next_run_is_stored():
    assert not missed_run(scheduled(next_run_at=""), MONDAY)
    assert not missed_run(scheduled(next_run_at="garbage"), MONDAY)


def test_not_missed_when_catch_up_is_off_or_disabled():
    assert not missed_run(scheduled(catch_up_missed=False,
                                    next_run_at="2026-11-20T21:00:00"), MONDAY)
    assert not missed_run(scheduled(enabled=False, next_run_at="2026-11-20T21:00:00"), MONDAY)


def test_not_missed_when_a_run_was_recorded_since():
    settings = scheduled(next_run_at="2026-11-30T10:00:00",
                         last_run_at="2026-11-30T10:10:00")
    assert not missed_run(settings, MONDAY)


def test_missed_when_last_run_predates_the_missed_slot():
    settings = scheduled(next_run_at="2026-11-29T21:00:00",
                         last_run_at="2026-11-28T21:00:00")
    assert missed_run(settings, MONDAY)


# -- recording a result ---------------------------------------------------


def test_record_result_ok_sets_last_fields_and_next_run():
    settings = scheduled()
    result = record_result(settings, "ok", "Backup completed.", now=MONDAY)
    assert result.last_result == "ok"
    assert result.last_message == "Backup completed."
    assert result.last_run_at == "2026-11-30T14:30:00+00:00"
    assert result.next_run_at == "2026-11-30T15:30:00+00:00"  # today 21:00 local
    assert is_due(result, MONDAY) is False


def test_record_result_manual_clears_the_next_run():
    result = record_result(scheduled(frequency="manual", next_run_at="2026-11-30T20:00:00"),
                           "skipped", "Password not entered.", now=MONDAY)
    assert result.next_run_at == ""
    assert result.last_result == "skipped"
    assert result.last_message == "Password not entered."
    assert not is_due(result, MONDAY)


def test_record_result_does_not_mutate_the_input():
    settings = scheduled()
    record_result(settings, "failed", "boom", now=MONDAY)
    assert settings.last_result == ""
    assert settings.last_run_at == ""


def test_record_result_aware_now_is_stored_as_utc():
    aware = MONDAY.replace(tzinfo=timezone.utc)
    result = record_result(scheduled(), "ok", now=aware)
    assert result.last_run_at == "2026-11-30T20:00:00+00:00"


# -- labels ---------------------------------------------------------------


def test_label_manual_or_disabled_says_not_scheduled():
    assert next_run_label(BackupSettings(), MONDAY) == "Not scheduled"
    assert next_run_label(scheduled(frequency="manual"), MONDAY) == "Not scheduled"
    assert next_run_label(scheduled(enabled=False, next_run_at="2026-12-01T21:00:00"),
                          MONDAY) == "Not scheduled"


def test_label_today():
    settings = scheduled(next_run_at="2026-11-30T21:00:00")
    assert next_run_label(settings, MONDAY_NOON) == "Today 21:00"


def test_label_tomorrow():
    settings = scheduled(next_run_at="2026-12-01T21:00:00")
    assert next_run_label(settings, MONDAY) == "Tomorrow 21:00"


def test_label_weekday_name_beyond_tomorrow():
    settings = scheduled(next_run_at="2026-12-03T21:00:00")  # Thursday
    assert next_run_label(settings, MONDAY) == "Thu 21:00"


def test_label_within_the_hour():
    settings = scheduled(next_run_at="2026-11-30T20:45:00")
    assert next_run_label(settings, MONDAY) == "In 45 minutes"
    assert next_run_label(scheduled(next_run_at="2026-11-30T20:01:00"), MONDAY) == "In 1 minute"
    assert next_run_label(scheduled(next_run_at="2026-11-30T20:00:30"), MONDAY) == (
        "In less than a minute"
    )


def test_label_in_hours():
    assert next_run_label(scheduled(next_run_at="2026-11-30T23:00:00"), MONDAY) == "In 3 hours"
    assert next_run_label(scheduled(next_run_at="2026-11-30T21:00:00"), MONDAY) == "In 1 hour"


def test_label_uses_the_stored_value_and_shows_far_dates():
    settings = scheduled(next_run_at="2026-12-28T10:00:00")
    assert next_run_label(settings, MONDAY) == "28 Dec 2026 10:00"


def test_label_overdue_reads_due_now():
    settings = scheduled(next_run_at="2026-11-30T19:00:00")
    assert next_run_label(settings, MONDAY) == "Due now"


def test_label_without_a_stored_value_computes_one():
    assert next_run_label(scheduled(), MONDAY_NOON) == "Today 21:00"
    assert next_run_label(scheduled(), datetime(2026, 11, 30, 21, 5)) == "Tomorrow 21:00"


# -- an end-to-end schedule cycle ----------------------------------------


def test_a_full_cycle_never_runs_twice():
    settings = scheduled()
    stamp = datetime(2026, 11, 30, 21, 0, 30)
    due_check = scheduled(next_run_at=compute_next_run(settings, MONDAY).isoformat())
    assert is_due(due_check, stamp)
    after = record_result(due_check, "ok", now=stamp)
    assert not is_due(after, stamp + timedelta(minutes=1))
    assert compute_next_run(after, stamp) == datetime(2026, 12, 1, 21, 0)
