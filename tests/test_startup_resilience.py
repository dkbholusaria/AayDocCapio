"""Regression tests for startup failures that used to escape as tracebacks.

See issue #55 (B-136): a missing package or a hub that fails to build must not
take the whole main window down before the Activity Log panel exists.
"""

import sys
import types

import pytest

import app as appmod


def test_append_log_before_log_box_is_a_noop():
    """Hub fallbacks call self.log() before _mk_activity_log_page runs."""
    fake = types.SimpleNamespace(_LOG_TS_RE=appmod.AayDocCapioApp._LOG_TS_RE)

    # Would raise AttributeError: '...' object has no attribute 'log_box'
    # before the fix.
    appmod.AayDocCapioApp._append_log(
        fake, "[04-12-2026 11:51:14] [Error] Litigation hub failed to build")


class _CalendarLabel:
    def __init__(self):
        self.text = ""
        self.tooltip = ""

    def setText(self, text):
        self.text = text

    def setToolTip(self, text):
        self.tooltip = text


class _CalendarVault:
    def get_calendar_settings(self):
        return {}

    def get_ntfy_settings(self):
        return {}

    def get_google_calendar_settings(self):
        return {}


def test_calendar_summary_with_unavailable_module_does_not_crash(monkeypatch):
    """Missing CalDAV dependencies must only disable the calendar line."""
    label = _CalendarLabel()
    fake = types.SimpleNamespace(
        lbl_calendar_sync=label,
        vault=_CalendarVault(),
        log=lambda _message: None,
    )
    monkeypatch.setitem(sys.modules, "core.litigation.caldav_service", None)

    appmod.AayDocCapioApp._refresh_calendar_sync_summary(fake)

    assert "unavailable" in label.text.lower()
    assert label.tooltip == label.text


def test_bootstrap_failure_is_plain_text_and_exits(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(SystemExit) as exc:
        appmod._bootstrap_failure("Required Python package(s) are missing: PyQt6")

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "AayDocCapio could not start" in err
    assert "pip install -r requirements.txt" in err
    assert "Required Python package(s) are missing: PyQt6" in err
