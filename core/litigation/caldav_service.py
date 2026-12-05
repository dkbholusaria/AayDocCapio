"""core/litigation/caldav_service.py — CalDAV sync orchestration (F-45).

Bridges the pure event builder, the CalDAV transport and the vault settings.
Nothing here touches Qt and nothing writes to the vault: the caller saves the
returned map and status on the UI thread.
"""

from __future__ import annotations

from datetime import datetime

from core.litigation.caldav_client import (
    CalDAVClient, CalDAVConflict, CalDAVError,
)
from core.litigation.caldav_sync import build_ics, build_sync_events, plan_sync

DEFAULT_CALENDAR_NAME = "AayDocCapio Litigation"


def _client(cfg: dict) -> CalDAVClient:
    server = (cfg.get("calendar_server_url") or "").strip()
    username = (cfg.get("calendar_username") or "").strip()
    password = cfg.get("calendar_password") or ""
    if not server:
        raise CalDAVError("Enter the calendar server address.")
    if not username:
        raise CalDAVError("Enter the calendar username.")
    if not password:
        raise CalDAVError("Enter the app password for the calendar.")
    return CalDAVClient(server, username, password)


def list_calendars(cfg: dict) -> list[dict]:
    """Connect and return the account's calendars."""
    return _client(cfg).discover_calendars()


def create_app_calendar(cfg: dict,
                        name: str = DEFAULT_CALENDAR_NAME) -> dict:
    """Create (or find) the dedicated litigation calendar."""
    client = _client(cfg)
    calendar = client.create_calendar(name)
    return calendar


def test_connection(cfg: dict) -> list[dict]:
    """Alias used by the settings dialog's Test button."""
    return list_calendars(cfg)


def sync_calendar(cfg: dict, cases, events, matters: dict | None = None) -> dict:
    """Push open litigation events to the selected calendar.

    Returns the new ownership map, counts, a human status line and a
    timestamp. Per-event failures are collected rather than aborting the
    whole pass; authentication/connection failures raise.
    """
    calendar_url = (cfg.get("calendar_url") or "").strip()
    if not calendar_url:
        raise CalDAVError("Choose a calendar before syncing.")

    previous = dict(cfg.get("calendar_event_map") or {})
    sync_events = build_sync_events(
        cases, events,
        hide_details=bool(cfg.get("calendar_hide_details")),
        include_pan=bool(cfg.get("calendar_include_pan")),
        matters=matters or {},
        previous=previous,
    )
    plan = plan_sync(sync_events, previous)
    client = _client(cfg)

    new_map = {uid: dict(entry) for uid, entry in previous.items()}
    errors: list[str] = []
    created = updated = removed = 0

    def _store(event, href: str, etag: str):
        new_map[event.uid] = {
            "href": href,
            "etag": etag or "",
            "hash": event.content_hash,
            "sequence": event.sequence,
        }

    for event in plan["create"]:
        href = client.event_url(calendar_url, event.uid)
        ics = build_ics(event)
        try:
            etag = client.put_event(href, ics)
        except CalDAVConflict:
            # The event exists on the server but not in our map.
            try:
                etag = client.fetch_etag(href)
                etag = client.put_event(href, ics, etag=etag) if etag else \
                    client.put_event(href, ics)
            except CalDAVError as exc:
                errors.append(f"{event.summary}: {exc}")
                continue
        except CalDAVError as exc:
            errors.append(f"{event.summary}: {exc}")
            continue
        _store(event, href, etag)
        created += 1

    for event in plan["update"]:
        entry = previous.get(event.uid) or {}
        href = entry.get("href") or client.event_url(calendar_url, event.uid)
        ics = build_ics(event)
        try:
            etag = client.put_event(href, ics, etag=entry.get("etag") or None)
        except CalDAVConflict:
            try:
                current = client.fetch_etag(href)
                etag = (client.put_event(href, ics, etag=current) if current
                        else client.put_event(href, ics))
            except CalDAVError as exc:
                errors.append(f"{event.summary}: {exc}")
                continue
        except CalDAVError as exc:
            if exc.status == 404:
                # The event was removed on the server; recreate it.
                try:
                    etag = client.put_event(href, ics)
                except CalDAVError as retry_exc:
                    errors.append(f"{event.summary}: {retry_exc}")
                    continue
            else:
                errors.append(f"{event.summary}: {exc}")
                continue
        _store(event, href, etag)
        updated += 1

    for uid in plan["delete"]:
        entry = previous.get(uid) or {}
        href = entry.get("href") or client.event_url(calendar_url, uid)
        try:
            client.delete_event(href, etag=entry.get("etag") or None)
        except CalDAVError as exc:
            if exc.status != 404:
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
    }


def status_text(cfg: dict, ntfy_cfg: dict | None = None,
                google_cfg: dict | None = None) -> str:
    """Short line for the litigation calendar footer.

    Shows every active channel so a user can see at a glance which one is
    delivering deadlines: CalDAV, Google Calendar and ntfy.
    """
    parts: list[str] = []
    if (cfg.get("calendar_url") or "").strip():
        if cfg.get("calendar_last_status"):
            when = cfg.get("calendar_last_sync") or ""
            parts.append(f"CalDAV: {cfg['calendar_last_status']}"
                         + (f" ({when})" if when else ""))
        else:
            parts.append(
                f"CalDAV: {cfg.get('calendar_name') or 'connected'}")
    google = google_cfg or {}
    if (google.get("google_refresh_token") or "").strip():
        if google.get("google_last_status"):
            when = google.get("google_last_sync") or ""
            parts.append(f"Google: {google['google_last_status']}"
                         + (f" ({when})" if when else ""))
        else:
            parts.append(
                f"Google: {google.get('google_email') or 'connected'}")
    if (ntfy_cfg or {}).get("ntfy_enabled"):
        topic = (ntfy_cfg or {}).get("ntfy_topic") or ""
        parts.append("ntfy reminders on" + (f" ({topic})" if topic else ""))
    if not parts:
        return "Calendar sync not connected"
    return " · ".join(parts)


__all__ = [
    "DEFAULT_CALENDAR_NAME",
    "create_app_calendar",
    "list_calendars",
    "status_text",
    "sync_calendar",
    "test_connection",
]
