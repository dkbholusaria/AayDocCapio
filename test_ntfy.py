"""Tests for ntfy push reminders (F-45).

No network calls: every publish is captured by a fake session.
All data is synthetic.
"""

import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core.litigation.ntfy as ntfy
from core.litigation.model import (
    EVENT_HEARING, EVENT_REPLY, UnifiedCase, UnifiedEvent, event_uid,
)
from vault import VaultManager

TODAY = date(2026, 12, 1)


class _FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


def _capture(monkeypatch, status_code=200):
    calls = []

    def fake_post(url, data=None, headers=None, auth=None, timeout=None):
        calls.append({"url": url, "data": data, "headers": headers or {},
                      "auth": auth})
        return _FakeResponse(status_code)

    monkeypatch.setattr(ntfy.requests, "post", fake_post)
    return calls


def _case(**overrides):
    data = dict(
        uid="itat:123", module="itat", native_id="123",
        client_pan="AABCP1234F", client_name="Sample Client",
        title="ITAT Appeal 123/2026", assessment_year="AY 2023-24",
        status="Open", urgency="High", case_type="appeal",
        matter_id="m1",
    )
    data.update(overrides)
    return UnifiedCase(**data)


def _event(kind=EVENT_HEARING, day=date(2026, 12, 8), state="open",
           key="h1", case_uid="itat:123"):
    return UnifiedEvent(
        eid=event_uid(case_uid, kind, key),
        case_uid=case_uid, module="itat", kind=kind,
        title="Hearing", date=day, state=state, urgency="High",
    )


def _settings(**overrides):
    cfg = {
        "ntfy_enabled": True,
        "ntfy_url": "https://ntfy.sh",
        "ntfy_topic": "aaydoc-test-topic",
        "ntfy_secret_mode": "",
        "ntfy_secret": "",
        "ntfy_priority": "default",
        "ntfy_notify_days": [7, 1],
        "ntfy_notify_morning": True,
        "ntfy_last_sent": {},
    }
    cfg.update(overrides)
    return cfg


def test_reminder_at_lead_time_carries_case_details(monkeypatch):
    calls = _capture(monkeypatch)
    result = ntfy.send_reminders(
        _settings(), [_case()], [_event()],
        {"m1": "AY 2023-24 appeal"}, today=TODAY)
    assert result["count"] == 1 and result["sent"] is True
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://ntfy.sh/aaydoc-test-topic"
    body = call["data"].decode("utf-8")
    assert "Sample Client" in body
    assert "ITAT" in body
    assert "AY 2023-24" in body
    assert "08-Dec-2026" in body
    assert "in 7 days" in body
    assert call["headers"]["Title"] == "Hearing in 7 day(s)"
    assert call["headers"]["Priority"] == "default"


def test_no_duplicate_reminders_and_cleared_state(monkeypatch):
    calls = _capture(monkeypatch)
    first = ntfy.send_reminders(
        _settings(), [_case()], [_event()], {}, today=TODAY)
    again = ntfy.send_reminders(
        _settings(ntfy_last_sent=first["state"]), [_case()], [_event()],
        {}, today=TODAY)
    assert first["count"] == 1
    assert again["count"] == 0
    assert len(calls) == 1

    # A deadline that is no longer visible drops out of the state.
    closed = ntfy.send_reminders(
        _settings(ntfy_last_sent=first["state"]), [_case()],
        [_event(state="closed")], {}, today=TODAY)
    assert closed["state"]["reminders"] == {}


def test_only_configured_days_and_hidden_events(monkeypatch):
    calls = _capture(monkeypatch)
    events = [
        _event(day=date(2026, 12, 3), key="a"),    # 2 days: not configured
        _event(day=date(2026, 12, 2), key="b"),    # 1 day: configured
        _event(day=date(2026, 12, 1), key="c"),    # today
        _event(day=date(2026, 11, 30), key="d"),   # overdue: never pushed
        _event(state="replied", day=date(2026, 12, 2), key="e"),
    ]
    result = ntfy.send_reminders(_settings(), [_case()], events, {}, today=TODAY)
    assert result["count"] == 2
    assert len(calls) == 2
    titles = sorted(c["headers"]["Title"] for c in calls)
    assert titles == ["Hearing in 1 day(s)", "Hearing today"]


def test_disabled_ntfy_sends_nothing(monkeypatch):
    calls = _capture(monkeypatch)
    result = ntfy.send_reminders(
        _settings(ntfy_enabled=False), [_case()], [_event()], {}, today=TODAY)
    assert result["sent"] is False
    assert calls == []


def test_digest_once_per_day_then_suppressed(monkeypatch):
    calls = _capture(monkeypatch)
    first = ntfy.send_digest(
        _settings(), [_case()], [_event(day=date(2026, 12, 20))],
        {"m1": "AY 2023-24 appeal"}, today=TODAY)
    assert first["sent"] is True
    assert "1 deadline(s) upcoming" in calls[0]["headers"]["Title"]
    again = ntfy.send_digest(
        _settings(ntfy_last_sent=first["state"]), [_case()],
        [_event(day=date(2026, 12, 20))], {"m1": "AY 2023-24 appeal"},
        today=TODAY)
    assert again["sent"] is False
    assert len(calls) == 1


def test_auth_headers_and_errors(monkeypatch):
    calls = _capture(monkeypatch)
    ntfy.send_test(_settings(ntfy_secret_mode="token", ntfy_secret="testtoken"))
    assert calls[0]["headers"]["Authorization"] == "Bearer testtoken"

    calls = _capture(monkeypatch)
    ntfy.send_test(_settings(ntfy_secret_mode="basic",
                             ntfy_secret="testuser:testpass"))
    assert calls[0]["auth"] == ("testuser", "testpass")

    _capture(monkeypatch, status_code=401)
    try:
        ntfy.send_test(_settings())
    except ntfy.NtfyError as exc:
        assert "protected" in str(exc)
    else:
        raise AssertionError("expected NtfyError")

    try:
        ntfy.send_test(_settings(ntfy_topic=""))
    except ntfy.NtfyError:
        pass
    else:
        raise AssertionError("expected NtfyError for empty topic")


def test_vault_ntfy_round_trip_and_defaults():
    tmp = tempfile.TemporaryDirectory()
    try:
        vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
        cfg = vault.get_ntfy_settings()
        assert cfg["ntfy_enabled"] is False
        assert cfg["ntfy_url"] == "https://ntfy.sh"
        assert cfg["ntfy_notify_days"] == [7, 1]
        assert cfg["ntfy_secret_mode"] == ""
        assert cfg["ntfy_secret"] == ""

        vault.save_ntfy_settings({
            "ntfy_enabled": True,
            "ntfy_url": "https://ntfy.example.com",
            "ntfy_topic": "aaydoc-test-topic",
            "ntfy_secret_mode": "token",
            "ntfy_secret": "testtoken",
            "ntfy_priority": "high",
            "ntfy_notify_days": [5, 1],
            "ntfy_notify_morning": False,
        })
        saved = vault.get_ntfy_settings()
        assert saved["ntfy_secret"] == "testtoken"
        assert saved["ntfy_secret_mode"] == "token"
        assert saved["ntfy_notify_days"] == [5, 1]
        assert saved["ntfy_notify_morning"] is False
        with open(vault.vault_file, "r", encoding="utf-8") as handle:
            raw = handle.read()
        assert "testtoken" not in raw

        # Clearing the secret removes it.
        vault.save_ntfy_settings({"ntfy_secret_mode": "", "ntfy_secret": ""})
        assert vault.get_ntfy_settings()["ntfy_secret"] == ""
    finally:
        tmp.cleanup()


def test_reply_and_limitation_labels():
    events = [
        _event(kind=EVENT_REPLY, day=date(2026, 12, 2), key="r"),
    ]
    import core.litigation.ntfy as module
    calls = []
    body = module._event_line(events[0], _case())
    assert body.startswith("Reply due — Sample Client — ITAT")
    assert calls == []
