"""Tests for the Google Calendar client and sync service (F-45).

All data is synthetic and no network call is made: the transport is exercised
through a fake ``requests`` session and the sync through a fake client.
"""

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation import gcal_service
from core.litigation.caldav_sync import build_sync_events
from core.litigation.gcal_client import (
    GoogleAPIError, GoogleAuthRequired, GoogleCalendarClient, GoogleForbidden,
    GoogleGone, GoogleNotFound, GoogleRateLimited, is_managed_event,
)
from core.litigation.gcal_service import build_event_body
from core.litigation.model import (
    EVENT_HEARING, UnifiedCase, UnifiedEvent, event_uid,
)


# -- fixtures -----------------------------------------------------------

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


def _sync_event(event=None):
    return build_sync_events([_case()], [event or _event()])[0]


class _Response:
    def __init__(self, status, payload=None, content=True):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.content = b"{}" if content else b""

    def json(self):
        return self._payload


class _Session:
    """Stand-in for ``requests.Session`` with a scripted reply queue."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _provider(tokens=("token-1", "token-2")):
    calls = []
    queue = list(tokens)

    def provider(refresh=False):
        calls.append(bool(refresh))
        if refresh:
            return queue[-1]
        return queue.pop(0) if queue else "token-1"

    provider.calls = calls
    return provider


class FakeCalendarClient:
    """In-memory stand-in for ``GoogleCalendarClient``."""

    def __init__(self, calendar_id="cal-1", exists=True):
        self.calendar_id = calendar_id
        self.exists = exists
        self.calendar_checks = []
        self.ensure_calls = []
        self.inserted = []
        self.updated = []
        self.deleted = []
        self.events = {}
        self.foreign = {}
        self.list_calls = 0
        self.list_error = None
        self.fail_insert = None
        self.fail_update = None
        self.fail_delete = None
        self._next_id = 1

    # calendar side
    def get_calendar(self, calendar_id):
        self.calendar_checks.append(calendar_id)
        if not self.exists:
            raise GoogleGone(
                "The Google calendar was deleted. Create a new one from "
                "settings.", 410)
        return {"id": calendar_id, "summary": "AayDocCapio Litigation"}

    def ensure_litigation_calendar(self, existing_id="", summary=""):
        self.ensure_calls.append((existing_id, summary))
        if existing_id:
            return existing_id
        return self.calendar_id

    # event side
    def list_managed_events(self, calendar_id):
        self.list_calls += 1
        if self.list_error is not None:
            raise self.list_error
        return list(self.events.values())

    def insert_event(self, calendar_id, body):
        if self.fail_insert is not None:
            raise self.fail_insert
        event_id = f"evt-{self._next_id}"
        self._next_id += 1
        self.inserted.append(body)
        self.events[event_id] = dict(body, id=event_id)
        return {"id": event_id}

    def update_event(self, calendar_id, event_id, body):
        if self.fail_update is not None:
            raise self.fail_update
        self.updated.append((event_id, body))
        self.events[event_id] = dict(body, id=event_id)
        return {"id": event_id}

    def delete_event(self, calendar_id, event_id):
        if self.fail_delete is not None:
            raise self.fail_delete
        self.deleted.append(event_id)
        self.events.pop(event_id, None)


def _cfg(**overrides):
    data = {
        "google_calendar_id": "cal-1",
        "google_calendar_event_map": {},
        "calendar_hide_details": False,
        "calendar_include_pan": False,
    }
    data.update(overrides)
    return data


# -- event body ---------------------------------------------------------

def test_vault_key_names_are_accepted():
    fake = FakeCalendarClient()
    cfg = {
        "google_calendar_id": "cal-1",
        "google_event_map": {},
        "google_hide_details": True,
        "google_include_pan": False,
    }
    result = gcal_service.sync_calendar(
        cfg, [_case()], [_event()], client=fake)
    assert result["created"] == 1
    body = fake.inserted[0]
    assert "Sample Client" not in body["summary"]
    assert "Sample Client" not in body["description"]


def test_event_body_is_all_day_with_exclusive_end():
    body = build_event_body(_sync_event())
    assert body["start"] == {"date": "2026-12-15"}
    assert body["end"] == {"date": "2026-12-16"}
    assert body["transparency"] == "transparent"
    # Timezone-neutral: an all-day date must never carry a clock or a zone.
    text = repr(body)
    assert "dateTime" not in text
    assert "timeZone" not in text
    assert "T00:00" not in text


def test_event_body_carries_reminders_and_ownership_marker():
    body = build_event_body(_sync_event())
    reminders = body["reminders"]
    assert reminders["useDefault"] is False
    assert [o["minutes"] for o in reminders["overrides"]] == [10080, 1440]
    assert all(o["method"] == "popup" for o in reminders["overrides"])
    private = body["extendedProperties"]["private"]
    assert private["aaydoccapio"] == "1"
    assert private["aaydoccapio_uid"].startswith("aaydoccapio-")
    assert is_managed_event(body)


def test_event_body_summary_and_description_come_from_shared_builder():
    case = _case()
    event = _sync_event()
    body = build_event_body(event)
    assert body["summary"] == event.summary
    assert body["description"] == event.description
    assert "Sample Client" in body["summary"]
    assert "Hearing date: 15-Dec-2026" in body["description"]


# -- sync service -------------------------------------------------------

def test_sync_creates_then_reports_up_to_date():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(
        _cfg(), [_case()], [_event()], {"m1": "AY 2023-24 appeal"},
        client=fake)
    assert first["created"] == 1
    assert (first["updated"], first["removed"]) == (0, 0)
    assert len(first["map"]) == 1
    uid, entry = next(iter(first["map"].items()))
    assert uid.startswith("aaydoccapio-")
    assert set(entry) == {"event_id", "hash", "sequence"}
    assert entry["event_id"].startswith("evt-")
    assert entry["sequence"] == 1
    assert first["status"] == "1 created, 0 updated, 0 removed"
    assert first["calendar_id"] == "cal-1"
    assert len(first["timestamp"]) == 17

    second = gcal_service.sync_calendar(
        dict(_cfg(), google_calendar_event_map=first["map"]),
        [_case()], [_event()], {"m1": "AY 2023-24 appeal"}, client=fake)
    assert (second["created"], second["updated"], second["removed"]) == (0, 0, 0)
    assert second["status"] == "Already up to date"
    assert len(fake.inserted) == 1
    assert fake.updated == []


def test_sync_updates_changed_event_and_bumps_sequence():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    cfg = dict(_cfg(), google_calendar_event_map=first["map"])

    changed = gcal_service.sync_calendar(
        cfg, [_case(client_name="Sample Pvt Ltd")], [_event()], client=fake)
    assert changed["updated"] == 1
    assert changed["created"] == 0
    entry = next(iter(changed["map"].values()))
    assert entry["sequence"] == 2
    assert len(fake.updated) == 1
    assert "Sample Pvt Ltd" in fake.updated[0][1]["summary"]


def test_sync_removes_events_that_left_the_view():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    cfg = dict(_cfg(), google_calendar_event_map=first["map"])

    removed = gcal_service.sync_calendar(cfg, [_case()], [], client=fake)
    assert removed["removed"] == 1
    assert removed["map"] == {}
    assert removed["status"] == "0 created, 0 updated, 1 removed"
    assert fake.deleted == [next(iter(first["map"].values()))["event_id"]]


def test_hidden_events_are_removed_from_the_calendar():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    cfg = dict(_cfg(), google_calendar_event_map=first["map"])

    # Marking the hearing as replied hides it from the litigation view, so the
    # reminder must disappear from Google too.
    result = gcal_service.sync_calendar(
        cfg, [_case()], [_event(state="replied")], client=fake)
    assert result["removed"] == 1
    assert result["map"] == {}
    assert result["created"] == 0


def test_first_sync_creates_the_calendar_once():
    fake = FakeCalendarClient(calendar_id="cal-new")
    cfg = _cfg(google_calendar_id="")

    result = gcal_service.sync_calendar(cfg, [_case()], [_event()],
                                        client=fake)
    assert fake.ensure_calls == [("", "AayDocCapio Litigation")]
    assert result["calendar_id"] == "cal-new"
    assert result["created"] == 1
    assert fake.calendar_checks == []


def test_first_sync_adopts_events_already_on_the_calendar():
    fake = FakeCalendarClient(calendar_id="cal-new")
    existing = build_event_body(_sync_event())
    fake.events["evt-old"] = dict(existing, id="evt-old")

    result = gcal_service.sync_calendar(
        _cfg(google_calendar_id=""), [_case()], [_event()], client=fake)
    # The event is adopted and refreshed, not duplicated.
    assert fake.inserted == []
    assert result["created"] == 0
    assert result["updated"] == 1
    entry = next(iter(result["map"].values()))
    assert entry["event_id"] == "evt-old"


def test_adoption_failure_falls_back_to_a_create():
    fake = FakeCalendarClient(calendar_id="cal-new")
    fake.list_error = GoogleForbidden("Calendar listing is not permitted.", 403)

    result = gcal_service.sync_calendar(
        _cfg(google_calendar_id=""), [_case()], [_event()], client=fake)
    assert result["created"] == 1


def test_deleted_calendar_raises_instead_of_recreating():
    fake = FakeCalendarClient(exists=False)
    with pytest.raises(GoogleGone) as raised:
        gcal_service.sync_calendar(_cfg(), [_case()], [_event()], client=fake)
    assert "deleted" in str(raised.value).lower()
    assert fake.ensure_calls == []
    assert fake.inserted == []


def test_update_recreates_an_event_deleted_on_google():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    fake.fail_update = GoogleGone("The event was deleted.", 410)

    changed = gcal_service.sync_calendar(
        dict(_cfg(), google_calendar_event_map=first["map"]),
        [_case(client_name="Sample Pvt Ltd")], [_event()], client=fake)
    assert changed["updated"] == 1
    assert changed["errors"] == []
    entry = next(iter(changed["map"].values()))
    assert entry["event_id"] != next(iter(first["map"].values()))["event_id"]


def test_delete_tolerates_an_event_already_gone():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    fake.fail_delete = GoogleNotFound("Already gone.", 404)

    result = gcal_service.sync_calendar(
        dict(_cfg(), google_calendar_event_map=first["map"]),
        [_case()], [], client=fake)
    assert result["removed"] == 1
    assert result["errors"] == []


def test_foreign_events_are_never_touched_by_sync():
    fake = FakeCalendarClient()
    fake.foreign["user-event"] = {"id": "user-event", "summary": "Dentist"}
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    cfg = dict(_cfg(), google_calendar_event_map=first["map"])
    gcal_service.sync_calendar(cfg, [_case()], [], client=fake)

    assert fake.deleted == [next(iter(first["map"].values()))["event_id"]]
    assert fake.foreign["user-event"]["summary"] == "Dentist"
    assert "user-event" not in fake.deleted


def test_refused_delete_reports_and_forgets_the_entry():
    fake = FakeCalendarClient()
    first = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                       client=fake)
    fake.fail_delete = GoogleForbidden(
        "Refusing to change an event AayDocCapio did not create.", 403)

    result = gcal_service.sync_calendar(
        dict(_cfg(), google_calendar_event_map=first["map"]),
        [_case()], [], client=fake)
    assert result["removed"] == 0
    assert result["map"] == {}
    assert len(result["errors"]) == 1
    assert result["status"].endswith("1 failed")


def test_per_event_failure_is_collected():
    fake = FakeCalendarClient()
    fake.fail_insert = GoogleAPIError("Google is busy.")
    result = gcal_service.sync_calendar(_cfg(), [_case()], [_event()],
                                        client=fake)
    assert result["created"] == 0
    assert result["map"] == {}
    assert len(result["errors"]) == 1
    assert result["status"].endswith("1 failed")


def test_sync_needs_a_connected_account():
    with pytest.raises(GoogleAuthRequired):
        gcal_service.sync_calendar(_cfg(), [_case()], [_event()])


# -- client transport ---------------------------------------------------

def _client(responses, tokens=("token-1", "token-2")):
    provider = _provider(tokens)
    return GoogleCalendarClient(provider, session=_Session(responses)), provider


def test_401_refreshes_the_token_once_and_retries():
    client, provider = _client([
        _Response(401, {"error": {"status": "UNAUTHENTICATED"}}),
        _Response(200, {"id": "cal-1", "summary": "Work"}),
    ])
    assert client.get_calendar("cal-1")["id"] == "cal-1"
    assert provider.calls == [False, True]
    calls = client._session.calls
    assert len(calls) == 2
    assert calls[0]["headers"]["Authorization"] == "Bearer token-1"
    assert calls[1]["headers"]["Authorization"] == "Bearer token-2"


def test_two_401s_raise_auth_required():
    client, provider = _client([
        _Response(401, {}),
        _Response(401, {}),
    ])
    with pytest.raises(GoogleAuthRequired):
        client.get_calendar("cal-1")
    assert provider.calls == [False, True]


def test_a_provider_without_a_token_raises_auth_required():
    client = GoogleCalendarClient(lambda refresh=False: "",
                                  session=_Session([]))
    with pytest.raises(GoogleAuthRequired):
        client.get_calendar("cal-1")


@pytest.mark.parametrize("status,error,payload", [
    (403, GoogleForbidden, {"error": {"errors": [{"reason": "forbidden"}]}}),
    (404, GoogleNotFound, {}),
    (410, GoogleGone, {}),
    (429, GoogleRateLimited, {}),
    (500, GoogleRateLimited, {}),
    (403, GoogleRateLimited,
     {"error": {"errors": [{"reason": "rateLimitExceeded"}]}}),
])
def test_status_codes_map_to_typed_errors(status, error, payload):
    client, _ = _client([_Response(status, payload)])
    with pytest.raises(error):
        client.get_calendar("cal-1")


def test_connection_failure_is_a_typed_error():
    import requests

    client, _ = _client([requests.ConnectionError("boom")])
    with pytest.raises(GoogleAPIError) as raised:
        client.get_calendar("cal-1")
    assert "internet" in str(raised.value).lower()


def test_update_and_delete_refuse_foreign_events():
    foreign = {"id": "user-event", "summary": "Dentist"}
    client, _ = _client([
        _Response(200, foreign), _Response(200, foreign),
    ])
    with pytest.raises(GoogleForbidden):
        client.update_event("cal-1", "user-event", {"summary": "Changed"})
    with pytest.raises(GoogleForbidden):
        client.delete_event("cal-1", "user-event")
    # Only the two GETs happened: nothing was written to the foreign event.
    assert [c["method"] for c in client._session.calls] == ["GET", "GET"]


def test_update_and_delete_allow_marked_events():
    marked = {
        "id": "evt-1",
        "extendedProperties": {"private": {"aaydoccapio": "1",
                                           "aaydoccapio_uid": "aaydoccapio-x"}},
    }
    client, _ = _client([
        _Response(200, marked),
        _Response(200, {"id": "evt-1"}),
        _Response(200, marked),
        _Response(204, None, content=False),
    ])
    client.update_event("cal-1", "evt-1", {"summary": "Changed"})
    client.delete_event("cal-1", "evt-1")
    methods = [c["method"] for c in client._session.calls]
    assert methods == ["GET", "PUT", "GET", "DELETE"]


def test_insert_refuses_a_body_without_the_marker():
    client, _ = _client([])
    with pytest.raises(GoogleAPIError):
        client.insert_event("cal-1", {"summary": "No marker"})
    assert client._session.calls == []


def test_insert_sends_the_body_to_the_calendar():
    client, _ = _client([_Response(200, {"id": "evt-9"})])
    body = build_event_body(_sync_event())
    assert client.insert_event("cal-1", body)["id"] == "evt-9"
    call = client._session.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/calendars/cal-1/events")
    assert call["json"]["extendedProperties"]["private"]["aaydoccapio"] == "1"


def test_list_managed_events_filters_foreign_entries_and_pages():
    foreign = {"id": "user-event", "summary": "Dentist"}
    managed = {
        "id": "evt-1",
        "extendedProperties": {"private": {"aaydoccapio": "1",
                                           "aaydoccapio_uid": "aaydoccapio-x"}},
    }
    client, _ = _client([
        _Response(200, {"items": [foreign], "nextPageToken": "p2"}),
        _Response(200, {"items": [managed]}),
    ])
    found = client.list_managed_events("cal-1")
    assert [item["id"] for item in found] == ["evt-1"]
    first = client._session.calls[0]
    assert first["params"]["privateExtendedProperty"] == "aaydoccapio=1"
    assert client._session.calls[1]["params"]["pageToken"] == "p2"


def test_ensure_calendar_reuses_the_stored_id_without_calling_google():
    client, _ = _client([])
    assert client.ensure_litigation_calendar("cal-1") == "cal-1"
    assert client._session.calls == []


def test_ensure_calendar_creates_one_when_missing():
    client, _ = _client([_Response(200, {"id": "cal-new"})])
    calendar_id = client.ensure_litigation_calendar("", "AayDocCapio Litigation")
    assert calendar_id == "cal-new"
    call = client._session.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/calendar/v3/calendars")
    assert call["json"]["summary"] == "AayDocCapio Litigation"


def test_list_calendars_is_best_effort_and_sorted():
    client, _ = _client([
        _Response(200, {"items": [{"id": "b", "summary": "Work"},
                                  {"id": "a", "summary": "Home"}]}),
    ])
    assert [c["summary"] for c in client.list_calendars()] == ["Home", "Work"]


def test_calendar_ids_are_url_quoted():
    client, _ = _client([_Response(200, {"id": "x"})])
    client.get_calendar("user@example.com")
    assert "/calendars/user%40example.com" in client._session.calls[0]["url"]
