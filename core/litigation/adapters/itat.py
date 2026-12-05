"""core/litigation/adapters/itat.py — ITAT litigation adapter.

Maps manually-added/fetched ITAT case-status records stored in the litigation
vault namespace into shared UnifiedCase/UnifiedEvent records.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from core.litigation.model import (
    EVENT_HEARING,
    EVENT_STATE_CLOSED,
    EVENT_STATE_IGNORED,
    EVENT_STATE_OPEN,
    MODULE_ITAT,
    UnifiedCase,
    UnifiedEvent,
    case_uid,
    event_uid,
)

_DISPLAY = "%d-%b-%Y"
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() in {"na", "n/a", "-", "—"}:
        return None
    for fmt in ("%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y",
                "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    m = re.search(r"(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{2,4})", text)
    if m:
        day, mon, year = m.groups()
        mn = _MONTHS.get(mon[:3].lower())
        if mn:
            y = int(year)
            if y < 100:
                y += 1900 if y >= 70 else 2000
            try:
                return date(y, mn, int(day))
            except ValueError:
                return None
    return None


def _fmt_date(value) -> str:
    d = _parse_date(value)
    return d.strftime(_DISPLAY) if d else (str(value).strip() if value else "")


def _case_urgency(status: str, next_hearing, today: date) -> str:
    st = (status or "").lower()
    if "disposed" in st or "closed" in st:
        return "Low"
    nh = _parse_date(next_hearing)
    if nh is None:
        return "Medium" if "pending" in st else "Low"
    delta = (nh - today).days
    if delta < 0:
        return "High"
    if delta <= 7:
        return "High"
    if delta <= 30:
        return "Medium"
    return "Low"


class ITATAdapter:
    key = MODULE_ITAT
    label = "ITAT"

    def __init__(self):
        self._cache = {}

    def collect_cases(self, root, assessees, store, today=None):
        current = today or date.today()
        rows = store.itat_cases()
        self._cache = {r.get("id", ""): r for r in rows if r.get("id")}
        matter_map = store.case_matter_map()
        close_overrides = store.case_close_overrides()
        out = []
        for raw in rows:
            cid = str(raw.get("id") or "").strip()
            if not cid:
                continue
            uid = case_uid(MODULE_ITAT, cid)
            status = str(raw.get("case_status") or raw.get("status") or "Pending").strip()
            closed = close_overrides.get(uid)
            if closed is None:
                closed = "disposed" in status.lower() or "closed" in status.lower()
            next_hearing = raw.get("next_hearing") or raw.get("date_of_next_hearing") or ""
            title = str(raw.get("appeal_number") or raw.get("title") or cid).strip()
            appeal_type = str(raw.get("appeal_type_label") or raw.get("appeal_type") or "").strip()
            bench = str(raw.get("bench_label") or raw.get("bench") or "").strip()
            if appeal_type and appeal_type not in title.upper():
                # keep title as appeal number; details shown elsewhere
                pass
            ay = str(raw.get("assessment_year") or raw.get("ay") or "").strip()
            parties = str(raw.get("parties_raw") or raw.get("parties") or "").strip()
            if not parties:
                ap = str(raw.get("appellant") or "").strip()
                rs = str(raw.get("respondent") or "").strip()
                if ap or rs:
                    parties = f"{ap} VS. {rs}".strip()
            client_name = str(raw.get("client_name") or parties or title).strip()
            out.append(UnifiedCase(
                uid=uid,
                module=MODULE_ITAT,
                native_id=cid,
                client_pan=str(raw.get("client_pan") or "").strip().upper(),
                client_name=client_name,
                title=title,
                assessment_year=ay,
                status=status,
                urgency=_case_urgency(status, next_hearing, current),
                case_type="appeal",
                matter_id=matter_map.get(uid, ""),
                closed=closed,
                replied=False,
                ignored=store.case_ignored(uid),
            ))
        return out

    def collect_events(self, cases, store, today=None):
        current = today or date.today()
        hearings_map = store.all_hearings()
        out = []
        for uc in cases:
            if uc.module != MODULE_ITAT:
                continue
            raw = self._cache.get(uc.native_id) or {}
            labels = [raw.get("next_hearing") or raw.get("date_of_next_hearing") or ""]
            labels.extend(hearings_map.get(uc.uid) or [])
            dates = {d for d in (_parse_date(label) for label in labels)
                     if d is not None}
            if not dates:
                continue
            if uc.closed:
                state = EVENT_STATE_CLOSED
            elif uc.ignored:
                state = EVENT_STATE_IGNORED
            else:
                state = EVENT_STATE_OPEN
            latest = max(dates)
            for hearing_date in sorted(dates):
                days = (hearing_date - current).days
                urgency = "High" if 0 <= days <= 7 else ("Medium" if days > 7 else "High")
                title = (f"Next hearing — {uc.title}" if hearing_date == latest
                         else f"Hearing — {uc.title}")
                out.append(UnifiedEvent(
                    eid=event_uid(uc.uid, EVENT_HEARING,
                                  f"next:{hearing_date.isoformat()}"),
                    case_uid=uc.uid,
                    module=MODULE_ITAT,
                    kind=EVENT_HEARING,
                    title=title,
                    date=hearing_date,
                    state=state,
                    urgency=urgency,
                    native_doc_id=uc.native_id,
                ))
        return out


__all__ = ["ITATAdapter", "_parse_date", "_fmt_date"]
