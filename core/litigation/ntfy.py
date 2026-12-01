"""core/litigation/ntfy.py — ntfy.sh push reminder fallback (F-45).

ntfy is not a calendar and cannot be subscribed to like CalDAV. It is a
fallback notification channel: when CalDAV is not configured or a sync fails,
the app can still push deadline reminders to a phone or desktop through the
user's own ntfy topic.

Pure builders + one small HTTP publisher. The caller owns the vault state.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from urllib.parse import quote

import requests

from core.litigation.model import UnifiedCase, UnifiedEvent

DEFAULT_URL = "https://ntfy.sh"
DEFAULT_TIMEOUT = 20
_DATE_LABELS = {
    "hearing": "Hearing",
    "reply_due": "Reply due",
    "limitation": "Limitation",
}


class NtfyError(Exception):
    """A safe-to-show ntfy failure."""


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else None


def _case_type_label(case: UnifiedCase | None) -> str:
    raw = (getattr(case, "case_type", "") or "").strip()
    return raw.replace("_", " ").title() if raw else ""


def _event_line(event: UnifiedEvent, case: UnifiedCase | None,
                matter_title: str = "") -> str:
    if case is None:
        return f"{event.kind_label}: {event.title}"
    bits = [case.client_name or "Client", case.module_label]
    case_type = _case_type_label(case)
    if case_type:
        bits.append(case_type)
    if case.assessment_year:
        bits.append(case.assessment_year)
    line = f"{event.kind_label} — " + " — ".join(b for b in bits if b)
    if case.title:
        line += f" — {case.title}"
    if matter_title:
        line += f" (Matter: {matter_title})"
    when = _day(event.date)
    if when is not None:
        line += f" — {when.strftime('%d-%b-%Y')}"
    return line


def _relative(day: date, today: date) -> str:
    delta = (day - today).days
    if delta < 0:
        return f"overdue by {-delta} day(s)"
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    return f"in {delta} days"


def _safe_title(title: str) -> str:
    # HTTP headers are Latin-1; ntfy titles are short status lines. Client
    # names go in the message body, where UTF-8 is safe.
    return title.encode("ascii", "replace").decode("ascii")[:120]


def _visible_events(events) -> list:
    return [e for e in events if getattr(e, "visible", True)
            and _day(getattr(e, "date", None)) is not None]


def _digest(events, cases, matters, today: date) -> dict | None:
    """One message covering every open deadline (used as a fallback)."""
    cases_by_uid = {c.uid: c for c in cases}
    matter_titles = matters or {}
    rows = []
    for event in sorted(_visible_events(events),
                        key=lambda e: (_day(e.date), e.kind)):
        case = cases_by_uid.get(event.case_uid)
        matter = matter_titles.get(getattr(case, "matter_id", ""), "") if case else ""
        day = _day(event.date)
        rows.append((day, f"{_event_line(event, case, matter)} "
                          f"({_relative(day, today)})"))
    if not rows:
        return None
    overdue = sum(1 for day, _ in rows if day < today)
    upcoming = len(rows) - overdue
    title = f"{upcoming} deadline(s) upcoming"
    if overdue:
        title += f", {overdue} overdue"
    lines = [line for _, line in rows[:25]]
    if len(rows) > 25:
        lines.append(f"+ {len(rows) - 25} more in AayDocCapio")
    digest_hash = hashlib.sha1(
        "\n".join(f"{day.isoformat()}|{line}" for day, line in rows)
        .encode("utf-8")).hexdigest()
    return {
        "title": title,
        "message": "\n".join(lines),
        "hash": digest_hash,
        "count": len(rows),
        "priority": "high" if overdue else "default",
        "tags": ["calendar", "warning"] if overdue else ["calendar"],
    }


def _publish(settings: dict, title: str, message: str,
             priority: str | None = None, tags: list | None = None) -> None:
    url = (settings.get("ntfy_url") or DEFAULT_URL).strip().rstrip("/")
    topic = (settings.get("ntfy_topic") or "").strip()
    if not url or not topic:
        raise NtfyError("Enter an ntfy server and topic first.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    headers = {
        "Title": _safe_title(title),
        "Priority": priority or settings.get("ntfy_priority") or "default",
        "Tags": ",".join(tags or ["calendar"]),
    }
    auth = None
    secret = settings.get("ntfy_secret") or ""
    mode = settings.get("ntfy_secret_mode") or ""
    if mode == "basic" and secret:
        user, _, password = secret.partition(":")
        auth = (user, password)
    elif mode == "token" and secret:
        headers["Authorization"] = f"Bearer {secret}"

    try:
        response = requests.post(
            f"{url}/{quote(topic, safe='')}",
            data=(message or "").encode("utf-8"),
            headers=headers, auth=auth, timeout=DEFAULT_TIMEOUT)
    except requests.RequestException:
        raise NtfyError(
            "Could not reach the ntfy server. Check the address and your "
            "internet connection.") from None

    if response.status_code in (401, 403):
        raise NtfyError("The ntfy topic is protected. Check the access token or login.")
    if response.status_code == 404:
        raise NtfyError("The ntfy server did not accept this topic.")
    if response.status_code == 429:
        raise NtfyError("The ntfy server is rate-limiting. Try again later.")
    if response.status_code >= 400:
        raise NtfyError(f"The ntfy server returned an error ({response.status_code}).")


def send_test(settings: dict) -> dict:
    """Send one clearly marked test notification."""
    _publish(
        settings,
        "AayDocCapio test notification",
        "ntfy is connected. Litigation deadline reminders will arrive here.\n"
        "This is a test message; no client data is included.",
        priority="default",
        tags=["test_tube"],
    )
    return {"status": "Test notification sent."}


def send_digest(settings: dict, cases, events, matters: dict | None = None,
                today: date | None = None, force: bool = False) -> dict:
    """Send one digest of open deadlines; at most once per day per content."""
    if not settings.get("ntfy_enabled"):
        return {"sent": False, "status": "ntfy reminders are off."}
    today = today or date.today()
    digest = _digest(events, cases, matters or {}, today)
    if digest is None:
        return {"sent": False, "status": "No open deadlines to send."}

    state = dict(settings.get("ntfy_last_sent") or {})
    last = dict(state.get("digest") or {})
    if not force and last.get("date") == today.isoformat() \
            and last.get("hash") == digest["hash"]:
        return {"sent": False, "status": "Digest already sent today."}

    _publish(settings, digest["title"], digest["message"],
             priority=digest["priority"], tags=digest["tags"])
    state["digest"] = {"date": today.isoformat(), "hash": digest["hash"]}
    return {
        "sent": True,
        "status": f"Sent digest: {digest['count']} deadline(s).",
        "state": state,
    }


def send_reminders(settings: dict, cases, events, matters: dict | None = None,
                   today: date | None = None) -> dict:
    """Push each event once at every configured lead time.

    Default lead times are 7 days and 1 day, plus the morning of the deadline.
    """
    if not settings.get("ntfy_enabled"):
        return {"sent": False, "status": "ntfy reminders are off.", "count": 0}
    today = today or date.today()
    thresholds = {int(d) for d in (settings.get("ntfy_notify_days") or [])
                  if str(d).isdigit()}
    if settings.get("ntfy_notify_morning", True):
        thresholds.add(0)

    cases_by_uid = {c.uid: c for c in cases}
    matter_titles = matters or {}
    state = dict(settings.get("ntfy_last_sent") or {})
    reminders = dict(state.get("reminders") or {})
    sent = 0
    errors: list[str] = []

    for event in sorted(_visible_events(events),
                        key=lambda e: (_day(e.date), e.kind)):
        day = _day(event.date)
        days = (day - today).days
        if days < 0 or days not in thresholds:
            continue
        key = f"{event.eid}|{days}"
        if key in reminders:
            continue
        case = cases_by_uid.get(event.case_uid)
        matter = matter_titles.get(getattr(case, "matter_id", ""), "") if case else ""
        title = f"{_DATE_LABELS.get(event.kind, event.kind_label)} " + (
            "today" if days == 0 else f"in {days} day(s)")
        body = _event_line(event, case, matter) + f"\n({_relative(day, today)})"
        try:
            _publish(settings, title, body,
                     priority="high" if days <= 1 else settings.get("ntfy_priority"))
        except NtfyError as exc:
            errors.append(str(exc))
            continue
        reminders[key] = {"date": today.isoformat(), "days": days}
        sent += 1

    # Keep the state small: retain only keys for events still open.
    open_keys = {f"{e.eid}|{d}" for e in _visible_events(events)
                 for d in thresholds}
    reminders = {k: v for k, v in reminders.items() if k in open_keys}
    state["reminders"] = reminders

    if errors:
        status = f"{sent} sent, {len(errors)} failed: {errors[0]}"
    elif sent:
        status = f"Sent {sent} reminder(s)."
    else:
        status = "No reminders due right now."
    return {"sent": bool(sent), "status": status, "count": sent,
            "state": state, "errors": errors}


def test_settings(settings: dict) -> dict:
    """Validate the address/topic and send a test message."""
    return send_test(settings)


__all__ = [
    "NtfyError",
    "send_digest",
    "send_reminders",
    "send_test",
    "test_settings",
]
