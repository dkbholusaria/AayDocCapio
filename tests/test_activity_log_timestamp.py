"""Regression tests for the Activity Log timestamp parser (#58)."""

import app as appmod


def test_activity_log_reads_the_full_date_time_stamp():
    match = appmod.AayDocCapioApp._LOG_TS_RE.match(
        "[04-12-2026 11:51:14] [System] Test message")

    assert match is not None
    assert match.group(1) == "11:51:14"
    assert match.group(2) == "[System] Test message"


def test_activity_log_still_reads_legacy_time_only_stamps():
    match = appmod.AayDocCapioApp._LOG_TS_RE.match(
        "[11:51:14] [System] Older log line")

    assert match is not None
    assert match.group(1) == "11:51:14"
    assert match.group(2) == "[System] Older log line"
