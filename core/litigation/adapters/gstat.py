"""core/litigation/adapters/gstat.py — GSTAT litigation adapter.

Maps manually-added/fetched GSTAT (GST Appellate Tribunal) case-status
records stored in the litigation vault namespace into shared
UnifiedCase/UnifiedEvent records. Mirrors the ITAT adapter; the module key
is ``"gstat"`` (distinct from the GST returns/notice module ``"gst"``).
"""

from __future__ import annotations

from datetime import date

from core.litigation.model import (
    EVENT_HEARING,
    EVENT_STATE_CLOSED,
    EVENT_STATE_IGNORED,
    EVENT_STATE_OPEN,
    MODULE_GSTAT,
    UnifiedCase,
    UnifiedEvent,
    case_uid,
    event_uid,
)

# Shared date parsing/formatting with the ITAT adapter (deliberately
# exported there via __all__).
from core.litigation.adapters.itat import _parse_date, _fmt_date  # noqa: F401


def _case_urgency(status: str, next_hearing, today: date) -> str:
    """Same urgency ladder as the ITAT adapter."""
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


class GSTATAdapter:
    key = MODULE_GSTAT
    label = "GSTAT"

    def __init__(self):
        self._cache = {}

    def collect_cases(self, root, assessees, store, today=None):
        current = today or date.today()
        rows = store.gstat_cases()
        self._cache = {r.get("id", ""): r for r in rows if r.get("id")}
        matter_map = store.case_matter_map()
        close_overrides = store.case_close_overrides()
        out = []
        for raw in rows:
            cid = str(raw.get("id") or "").strip()
            if not cid:
                continue
            uid = case_uid(MODULE_GSTAT, cid)
            status = str(raw.get("case_status") or raw.get("status") or "Pending").strip()
            closed = close_overrides.get(uid)
            if closed is None:
                closed = "disposed" in status.lower() or "closed" in status.lower()
            next_hearing = raw.get("next_hearing") or ""
            name = str(raw.get("name") or raw.get("parties") or "").strip()
            filing_no = str(raw.get("filing_no") or raw.get("filing_number") or "").strip()
            search_value = str(raw.get("search_value") or "").strip()
            title = name or filing_no or search_value or cid
            case_type = str(raw.get("case_type") or "appeal").strip()
            ay = str(raw.get("year") or raw.get("assessment_year") or "").strip()
            client_name = str(raw.get("client_name") or name or title).strip()
            out.append(UnifiedCase(
                uid=uid,
                module=MODULE_GSTAT,
                native_id=cid,
                client_pan=str(raw.get("client_pan") or "").strip().upper(),
                client_name=client_name,
                title=title,
                assessment_year=ay,
                status=status,
                urgency=_case_urgency(status, next_hearing, current),
                case_type=case_type,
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
            if uc.module != MODULE_GSTAT:
                continue
            raw = self._cache.get(uc.native_id) or {}
            labels = [raw.get("next_hearing") or ""]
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
                    module=MODULE_GSTAT,
                    kind=EVENT_HEARING,
                    title=title,
                    date=hearing_date,
                    state=state,
                    urgency=urgency,
                    native_doc_id=uc.native_id,
                ))
        return out


__all__ = ["GSTATAdapter", "_parse_date", "_fmt_date"]
