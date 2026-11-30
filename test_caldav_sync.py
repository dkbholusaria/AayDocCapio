"""Tests for CalDAV calendar sync (F-45).

All data is synthetic. No network calls are made here.
"""

import os
import sys
import tempfile
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.caldav_client import (
    CalDAVClient, parse_calendar_home, parse_calendar_list, parse_principal,
)
from core.litigation.caldav_sync import (
    UID_PREFIX, build_ics, build_sync_events, escape_text, fold_line,
    plan_sync,
)
from core.litigation.model import (
    EVENT_HEARING, EVENT_REPLY, UnifiedCase, UnifiedEvent, event_uid,
)
from vault import VaultManager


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


def _event(kind=EVENT_HEARING, day=date(2026, 12, 15), state="open",
           key="h1", case_uid="itat:123"):
    return UnifiedEvent(
        eid=event_uid(case_uid, kind, key),
        case_uid=case_uid, module="itat", kind=kind,
        title="Hearing", date=day, state=state, urgency="High",
    )


def test_event_carries_name_court_case_type_ay_and_date():
    events = build_sync_events(
        [_case()], [_event()], matters={"m1": "AY 2023-24 appeal"})
    assert len(events) == 1
    event = events[0]
    assert event.uid.startswith(UID_PREFIX)
    assert "Sample Client" in event.summary
    assert "ITAT" in event.summary
    assert "Appeal" in event.summary
    assert "AY 2023-24" in event.summary
    assert "Court/Forum: ITAT" in event.description
    assert "Case type: Appeal" in event.description
    assert "Financial year / AY: AY 2023-24" in event.description
    assert "Hearing date: 15-Dec-2026" in event.description
    assert "Matter: AY 2023-24 appeal" in event.description
    assert "PAN:" not in event.description


def test_include_pan_is_opt_in():
    events = build_sync_events([_case()], [_event()], include_pan=True)
    assert "PAN: AABCP1234F" in events[0].description


def test_hidden_events_are_not_built():
    events = build_sync_events(
        [_case()],
        [_event(state="replied"), _event(key="h2"), _event(kind=EVENT_REPLY, key="r1")],
    )
    assert len(events) == 2


def test_hide_details_removes_client_from_summary():
    events = build_sync_events([_case()], [_event()], hide_details=True)
    assert "Sample Client" not in events[0].summary
    assert "Sample Client" not in events[0].description
    assert "ITAT case" in events[0].summary


def test_ics_is_all_day_and_escaped():
    event = build_sync_events([_case()], [_event()])[0]
    ics = build_ics(event, dtstamp=datetime(2026, 11, 30, 10, 0, 0))
    assert "BEGIN:VCALENDAR" in ics
    assert "UID:" + event.uid in ics
    assert "DTSTART;VALUE=DATE:20261215" in ics
    assert "DTEND;VALUE=DATE:20261216" in ics
    assert "DTSTAMP:20261130T100000Z" in ics
    assert "SEQUENCE:1" in ics
    assert "\r\n" in ics


def test_escape_text_and_folding():
    assert escape_text("A, B; C\\D\nE") == "A\\, B\\; C\\\\D\\nE"
    long_line = "SUMMARY:" + ("x" * 200)
    folded = fold_line(long_line)
    assert all(len(line.encode("utf-8")) <= 75 for line in folded.split("\r\n"))


def test_plan_create_update_delete():
    first = build_sync_events([_case()], [_event()])[0]
    previous = {first.uid: {"href": "u1", "etag": "e1", "hash": first.content_hash,
                            "sequence": 1}}
    assert plan_sync([first], previous) == {"create": [], "update": [], "delete": []}

    changed = build_sync_events(
        [_case(client_name="Sample Pvt Ltd")], [_event()],
        previous=previous)[0]
    plan = plan_sync([changed], previous)
    assert plan["create"] == []
    assert plan["update"] and plan["update"][0].sequence == 2

    plan = plan_sync([], previous)
    assert plan["delete"] == [first.uid]
    assert plan["create"] == []


def test_event_url_is_stable_and_unique():
    a = CalDAVClient.event_url("https://example.com/cal/", "aaydoccapio-one")
    b = CalDAVClient.event_url("https://example.com/cal/", "aaydoccapio-one")
    c = CalDAVClient.event_url("https://example.com/cal/", "aaydoccapio-two")
    assert a == b
    assert a != c
    assert a.startswith("https://example.com/cal/")


def test_parse_discovery_xml():
    principal = (
        '<d:multistatus xmlns:d="DAV:"><d:response><d:href>/</d:href>'
        '<d:propstat><d:prop><d:current-user-principal>'
        '<d:href>/principals/user/</d:href>'
        '</d:current-user-principal></d:prop>'
        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat>'
        '</d:response></d:multistatus>'
    )
    assert parse_principal(principal) == "/principals/user/"

    home = (
        '<d:multistatus xmlns:d="DAV:" '
        'xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response>'
        '<d:href>/principals/user/</d:href><d:propstat><d:prop>'
        '<c:calendar-home-set><d:href>/calendars/user/</d:href>'
        '</c:calendar-home-set></d:prop>'
        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat>'
        '</d:response></d:multistatus>'
    )
    assert parse_calendar_home(home) == "/calendars/user/"

    calendars = (
        '<d:multistatus xmlns:d="DAV:" '
        'xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:response><d:href>/calendars/user/work/</d:href>'
        '<d:propstat><d:prop><d:resourcetype><d:collection/>'
        '<c:calendar/></d:resourcetype><d:displayname>Work</d:displayname>'
        '<c:supported-calendar-component-set><c:comp name="VEVENT"/>'
        '</c:supported-calendar-component-set></d:prop>'
        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
        '<d:response><d:href>/calendars/user/tasks/</d:href>'
        '<d:propstat><d:prop><d:resourcetype><d:collection/>'
        '<c:calendar/></d:resourcetype><d:displayname>Tasks</d:displayname>'
        '<c:supported-calendar-component-set><c:comp name="VTODO"/>'
        '</c:supported-calendar-component-set></d:prop>'
        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
        '</d:multistatus>'
    )
    found = parse_calendar_list(calendars)
    assert len(found) == 1
    assert found[0]["name"] == "Work"


def test_sync_service_creates_updates_and_removes(monkeypatch):
    import core.litigation.caldav_service as service

    class FakeClient:
        def __init__(self):
            self.puts = []
            self.deletes = []

        def event_url(self, calendar, uid):
            return calendar.rstrip("/") + "/" + uid + ".ics"

        def put_event(self, url, ics, etag=None):
            self.puts.append((url, etag))
            return '"etag-1"'

        def delete_event(self, url, etag=None):
            self.deletes.append((url, etag))

    fake = FakeClient()
    monkeypatch.setattr(service, "_client", lambda cfg: fake)

    cfg = {
        "calendar_url": "https://example.com/cal/",
        "calendar_event_map": {},
        "calendar_hide_details": False,
        "calendar_include_pan": False,
    }
    first = service.sync_calendar(
        cfg, [_case()], [_event()], {"m1": "AY 2023-24 appeal"})
    assert first["created"] == 1
    assert first["updated"] == 0
    assert len(first["map"]) == 1

    cfg2 = dict(cfg, calendar_event_map=first["map"])
    second = service.sync_calendar(
        cfg2, [_case()], [_event()], {"m1": "AY 2023-24 appeal"})
    assert (second["created"], second["updated"], second["removed"]) == (0, 0, 0)

    changed = service.sync_calendar(
        cfg2, [_case(client_name="Sample Pvt Ltd")], [_event()],
        {"m1": "AY 2023-24 appeal"})
    assert changed["updated"] == 1
    assert changed["map"][next(iter(changed["map"]))]["sequence"] == 2

    cfg3 = dict(cfg2, calendar_event_map=changed["map"])
    removed = service.sync_calendar(cfg3, [_case()], [])
    assert removed["removed"] == 1
    assert removed["map"] == {}
    assert len(fake.deletes) == 1


def test_vault_round_trip_encrypts_password():
    tmp = tempfile.TemporaryDirectory()
    try:
        vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
        vault.save_calendar_settings({
            "calendar_sync_enabled": True,
            "calendar_provider": "icloud",
            "calendar_server_url": "https://caldav.icloud.com",
            "calendar_username": "client@example.com",
            "calendar_password": "testpass",
            "calendar_url": "https://caldav.icloud.com/calendars/user/work/",
            "calendar_name": "Work",
            "calendar_hide_details": False,
            "calendar_include_pan": False,
            "calendar_auto_sync": True,
            "calendar_event_map": {"aaydoccapio-one": {"href": "u1", "etag": "e1",
                                                       "hash": "h", "sequence": 1}},
            "calendar_last_sync": "30-Nov-2026 10:00",
            "calendar_last_status": "1 created",
        })
        cfg = vault.get_calendar_settings()
        assert cfg["calendar_password"] == "testpass"
        assert cfg["calendar_provider"] == "icloud"
        assert cfg["calendar_auto_sync"] is True
        assert cfg["calendar_event_map"]["aaydoccapio-one"]["etag"] == "e1"
        with open(vault.vault_file, "r", encoding="utf-8") as handle:
            raw = handle.read()
        assert "testpass" not in raw
    finally:
        tmp.cleanup()


def test_vault_defaults_are_disabled():
    tmp = tempfile.TemporaryDirectory()
    try:
        vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
        cfg = vault.get_calendar_settings()
        assert cfg["calendar_sync_enabled"] is False
        assert cfg["calendar_url"] == ""
        assert cfg["calendar_hide_details"] is False
        assert cfg["calendar_event_map"] == {}
    finally:
        tmp.cleanup()
