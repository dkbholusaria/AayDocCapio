"""core/litigation/caldav_sync.py — build external calendar events (F-45).

Pure functions only: no network, no Qt, no vault. The CalDAV transport lives
in ``caldav_client.py`` and the orchestration in ``caldav_service.py``.

The calendar entry carries what a CA needs at a glance: client name, court /
forum, case type, assessment year, the deadline date and the case reference.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from core.litigation.model import UnifiedCase, UnifiedEvent

PRODID = "-//AayDocCapio//Litigation Calendar//EN"
UID_PREFIX = "aaydoccapio-"

_DATE_LABELS = {
    "hearing": "Hearing date",
    "reply_due": "Reply due date",
    "limitation": "Limitation date",
}


@dataclass(frozen=True)
class SyncEvent:
    """One external-calendar event, ready to serialise."""

    uid: str
    summary: str
    description: str
    day: date
    kind: str
    content_hash: str
    sequence: int = 1

    @property
    def dtstart(self) -> str:
        return self.day.strftime("%Y%m%d")

    @property
    def dtend(self) -> str:
        return (self.day + timedelta(days=1)).strftime("%Y%m%d")


def escape_text(value: str) -> str:
    """Escape a value for an iCalendar text field (RFC 5545 §3.3.11)."""
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def fold_line(line: str, limit: int = 75) -> str:
    """Fold one logical iCalendar line to ``limit`` UTF-8 octets."""
    if len(line.encode("utf-8")) <= limit:
        return line
    chunks: list[str] = []
    current = ""
    for char in line:
        candidate = current + char
        if len(candidate.encode("utf-8")) > limit:
            chunks.append(current)
            current = " " + char
        else:
            current = candidate
    chunks.append(current)
    return "\r\n".join(chunks)


def _case_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _case_type_label(case: UnifiedCase) -> str:
    raw = (getattr(case, "case_type", "") or "").strip()
    return raw.replace("_", " ").title() if raw else ""


def _summary(event: UnifiedEvent, case: UnifiedCase | None,
             hide_details: bool) -> str:
    kind = event.kind_label
    if hide_details or case is None:
        court = case.module_label if case is not None else event.module.upper()
        return f"{kind} — {court} case"

    court = case.module_label
    case_type = _case_type_label(case)
    parts = [kind, case.client_name or "Client", court]
    if case_type:
        parts.append(case_type)
    if case.assessment_year:
        parts.append(case.assessment_year)
    return " — ".join(p for p in parts if p)


def _description(event: UnifiedEvent, case: UnifiedCase | None,
                 hide_details: bool, include_pan: bool,
                 matter_title: str = "") -> str:
    day = _case_date(event.date)
    lines: list[str] = []
    if case is not None:
        if not hide_details:
            lines.append(f"Client: {case.client_name or 'Client'}")
            if include_pan and case.client_pan:
                lines.append(f"PAN: {case.client_pan}")
        lines.append(f"Court/Forum: {case.module_label}")
        case_type = _case_type_label(case)
        if case_type:
            lines.append(f"Case type: {case_type}")
        if case.assessment_year:
            lines.append(f"Financial year / AY: {case.assessment_year}")
        if not hide_details:
            if case.title:
                lines.append(f"Case: {case.title}")
            if matter_title:
                lines.append(f"Matter: {matter_title}")
            if case.status:
                lines.append(f"Status: {case.status}")
        urgency = event.urgency or case.urgency
        if urgency:
            lines.append(f"Urgency: {urgency}")
    if day is not None:
        label = _DATE_LABELS.get(event.kind, "Date")
        lines.append(f"{label}: {day.strftime('%d-%b-%Y')}")
    lines.append(f"Source: AayDocCapio ({event.module.upper()})")
    return "\n".join(lines)


def _content_hash(summary: str, description: str, day: date) -> str:
    payload = f"{summary}\x00{description}\x00{day.isoformat()}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def build_sync_events(cases, events, hide_details: bool = False,
                      include_pan: bool = False,
                      matters: dict | None = None,
                      previous: dict | None = None) -> list[SyncEvent]:
    """Turn visible litigation events into ``SyncEvent`` objects.

    ``previous`` is the stored ownership map (``{uid: {...}}``) so an event
    that changed content gets an incremented SEQUENCE instead of restarting.
    """
    cases_by_uid = {c.uid: c for c in cases}
    matter_titles = matters or {}
    previous = previous or {}
    built: list[SyncEvent] = []

    for event in events:
        if not getattr(event, "visible", True):
            continue
        day = _case_date(event.date)
        if day is None:
            continue
        case = cases_by_uid.get(event.case_uid)
        summary = _summary(event, case, hide_details)
        matter_title = matter_titles.get(getattr(case, "matter_id", ""), "") if case else ""
        description = _description(
            event, case, hide_details, include_pan, matter_title)
        digest = _content_hash(summary, description, day)
        uid = UID_PREFIX + event.eid

        prev = previous.get(uid) or {}
        sequence = int(prev.get("sequence") or 1)
        if prev.get("hash") and prev.get("hash") != digest:
            sequence += 1

        built.append(SyncEvent(
            uid=uid,
            summary=summary,
            description=description,
            day=day,
            kind=event.kind,
            content_hash=digest,
            sequence=max(1, sequence),
        ))

    built.sort(key=lambda e: (e.day, e.summary, e.uid))
    return built


def build_ics(event: SyncEvent, dtstamp: datetime | None = None) -> str:
    """Serialise one event as a complete VCALENDAR document."""
    stamp = (dtstamp or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{event.uid}",
        f"DTSTAMP:{stamp}",
        f"DTSTART;VALUE=DATE:{event.dtstart}",
        f"DTEND;VALUE=DATE:{event.dtend}",
        f"SUMMARY:{escape_text(event.summary)}",
        f"DESCRIPTION:{escape_text(event.description)}",
        f"CATEGORIES:{escape_text(event.kind)}",
        "TRANSP:TRANSPARENT",
        "STATUS:CONFIRMED",
        f"SEQUENCE:{max(1, int(event.sequence))}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"


def plan_sync(sync_events, previous: dict | None = None) -> dict:
    """Return ``{"create": [...], "update": [...], "delete": [uid, ...]}``."""
    previous = previous or {}
    local = {event.uid: event for event in sync_events}
    create = [event for uid, event in local.items() if uid not in previous]
    update = [
        event for uid, event in local.items()
        if uid in previous and previous[uid].get("hash") != event.content_hash
    ]
    delete = [uid for uid in previous if uid not in local]
    return {"create": create, "update": update, "delete": delete}


__all__ = [
    "SyncEvent",
    "build_ics",
    "build_sync_events",
    "escape_text",
    "fold_line",
    "plan_sync",
]
