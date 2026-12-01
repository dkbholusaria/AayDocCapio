"""core/litigation/gcal_service.py — Google Calendar sync orchestration (F-45).

Bridges the pure event builder, the Calendar API transport and the stored
settings. Nothing here touches Qt and nothing writes to the vault: the caller
saves ``map``, ``calendar_id`` and ``status`` on the UI thread.

Settings used (all optional except the token provider):

``google_calendar_id``          the secondary calendar the app owns. Empty on
                                the first run: the calendar
                                "AayDocCapio Litigation" is created once and
                                the returned id must be stored.
``google_event_map``            ``{uid: {event_id, hash, sequence}}`` ownership
                                map, exactly like the CalDAV one.
``google_hide_details``         hide the client name from summaries.
``google_include_pan``          include the PAN in the description.
``access_token_provider``       callable ``provider(refresh=False) -> str``
                                supplied by the caller (the OAuth module owns
                                the refresh token; this module never sees it).

Event content comes from ``caldav_sync.build_sync_events`` so the Google and
CalDAV paths always describe a deadline the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from core.litigation.caldav_sync import build_sync_events, plan_sync
from core.litigation.gcal_client import (
    MARKER_KEY, MARKER_UID_KEY, MARKER_VALUE, GoogleAPIError,
    GoogleAuthRequired, GoogleCalendarClient, GoogleForbidden, GoogleGone,
    GoogleNotFound, managed_uid,
)

DEFAULT_CALENDAR_NAME = "AayDocCapio Litigation"

# One week before and one day before, at the popup time Google picks for an
# all-day event (09:00 local).
REMINDER_MINUTES = (10080, 1440)


def _client(cfg: dict) -> GoogleCalendarClient:
    provider = cfg.get("access_token_provider")
    if not callable(provider):
        raise GoogleAuthRequired(
            "Connect your Google account before syncing the calendar.")
    return GoogleCalendarClient(provider)


def build_event_body(event) -> dict:
    """Turn one ``SyncEvent`` into a Calendar v3 event body.

    The date is sent as a plain ``start.date`` / ``end.date`` pair: all-day
    events are timezone-neutral, so the day a CA sees is the day stored, with
    no shift when the user travels. The end date is exclusive for Google, so
    it is the day after the deadline.
    """
    return {
        "summary": event.summary,
        "description": event.description,
        "start": {"date": event.day.isoformat()},
        "end": {"date": (event.day + timedelta(days=1)).isoformat()},
        "transparency": "transparent",
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "popup", "minutes": minutes}
                for minutes in REMINDER_MINUTES
            ],
        },
        "extendedProperties": {
            "private": {
                MARKER_KEY: MARKER_VALUE,
                MARKER_UID_KEY: event.uid,
            },
        },
    }


def _adopt_existing(client: GoogleCalendarClient, calendar_id: str) -> dict:
    """Rebuild an empty ownership map from events already on the calendar.

    Keeps a vault restore or a second machine from duplicating every event.
    Best effort: a refused listing just means a normal create pass.
    """
    adopted: dict = {}
    try:
        existing = client.list_managed_events(calendar_id)
    except GoogleAPIError:
        return adopted
    for item in existing:
        uid = managed_uid(item)
        event_id = str(item.get("id") or "").strip()
        if uid and event_id:
            adopted[uid] = {"event_id": event_id, "hash": "", "sequence": 1}
    return adopted


def sync_calendar(cfg: dict, cases, events, matters: dict | None = None,
                  client: GoogleCalendarClient | None = None) -> dict:
    """Push open litigation deadlines to the app's Google calendar.

    Returns ``{map, created, updated, removed, errors, status, timestamp,
    calendar_id}``. Per-event failures are collected so one bad event does not
    stop the pass; a missing or deleted calendar, a refused sign-in or an
    unreachable Google raise a typed error instead, because nothing can be
    synced in that state.
    """
    previous = {
        uid: dict(entry or {})
        for uid, entry in (cfg.get("google_event_map")
                           or cfg.get("google_calendar_event_map")
                           or {}).items()
    }
    hide_details = cfg.get("google_hide_details", cfg.get("calendar_hide_details"))
    include_pan = cfg.get("google_include_pan", cfg.get("calendar_include_pan"))
    sync_events = build_sync_events(
        cases, events,
        hide_details=bool(hide_details),
        include_pan=bool(include_pan),
        matters=matters or {},
        previous=previous,
    )
    plan = plan_sync(sync_events, previous)
    client = client or _client(cfg)

    calendar_id = (cfg.get("google_calendar_id") or "").strip()
    if calendar_id:
        # A deleted calendar must be reported, never silently recreated: the
        # old events would be orphaned and the user would lose their reminder
        # history without noticing.
        try:
            client.get_calendar(calendar_id)
        except (GoogleNotFound, GoogleGone):
            raise GoogleGone(
                "The Google calendar was deleted. Create a new one from "
                "settings.", 410) from None
    else:
        calendar_id = client.ensure_litigation_calendar(
            "", DEFAULT_CALENDAR_NAME)
        if not previous:
            previous = _adopt_existing(client, calendar_id)
            plan = plan_sync(sync_events, previous)

    new_map = {uid: dict(entry) for uid, entry in previous.items()}
    errors: list[str] = []
    created = updated = removed = 0

    def _store(event, event_id: str):
        new_map[event.uid] = {
            "event_id": event_id,
            "hash": event.content_hash,
            "sequence": max(1, int(event.sequence)),
        }

    def _create(event):
        saved = client.insert_event(calendar_id, build_event_body(event))
        event_id = str(saved.get("id") or "").strip()
        if not event_id:
            raise GoogleAPIError(
                "Google saved the event but did not return its id.")
        return event_id

    for event in plan["create"]:
        try:
            _store(event, _create(event))
        except GoogleAPIError as exc:
            errors.append(f"{event.summary}: {exc}")
            continue
        created += 1

    for event in plan["update"]:
        entry = previous.get(event.uid) or {}
        event_id = str(entry.get("event_id") or "").strip()
        body = build_event_body(event)
        try:
            if event_id:
                try:
                    client.update_event(calendar_id, event_id, body)
                except (GoogleNotFound, GoogleGone):
                    # The event was removed on Google; put it back.
                    event_id = _create(event)
            else:
                event_id = _create(event)
        except GoogleAPIError as exc:
            errors.append(f"{event.summary}: {exc}")
            continue
        _store(event, event_id)
        updated += 1

    for uid in plan["delete"]:
        entry = previous.get(uid) or {}
        event_id = str(entry.get("event_id") or "").strip()
        if event_id:
            try:
                client.delete_event(calendar_id, event_id)
            except (GoogleNotFound, GoogleGone):
                # Already gone on Google; drop it from the map.
                pass
            except GoogleForbidden as exc:
                # A refused delete means the event is not ours (the marker is
                # missing). Report it, but forget the entry: it has left the
                # user's open deadlines, and retrying would never succeed.
                errors.append(f"Remove {uid}: {exc}")
                new_map.pop(uid, None)
                continue
            except GoogleAPIError as exc:
                errors.append(f"Remove {uid}: {exc}")
                continue
        new_map.pop(uid, None)
        removed += 1

    if created or updated or removed:
        status = f"{created} created, {updated} updated, {removed} removed"
    else:
        status = "Already up to date"
    if errors:
        status += f" — {len(errors)} failed"
    timestamp = datetime.now().strftime("%d-%b-%Y %H:%M")

    return {
        "map": new_map,
        "created": created,
        "updated": updated,
        "removed": removed,
        "errors": errors,
        "status": status,
        "timestamp": timestamp,
        "calendar_id": calendar_id,
    }


__all__ = [
    "DEFAULT_CALENDAR_NAME",
    "REMINDER_MINUTES",
    "build_event_body",
    "sync_calendar",
]
