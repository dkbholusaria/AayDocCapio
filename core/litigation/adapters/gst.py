"""core/litigation/adapters/gst.py — GST litigation adapter.

Maps GST notice/order records from :mod:`ui.gst_proceedings_model` into the
shared litigation records. Kept separate from the Income Tax adapter so the
core stays module-agnostic and GST can evolve its own fields.

B-40 / WS-2: the adapter no longer computes limitation dates itself — it reads
them from ``ui.gst_proceedings_model.compute_limitations`` (one model, two
consumers) and adds one calendar event per limitation row. Close, ignore and
replied state all come from the litigation store, and a close performed in the
hub is mirrored into ``gst_case_state`` so the GST workspace shows it too.
"""

from __future__ import annotations

from datetime import date as _date

from core.litigation.model import (
    EVENT_HEARING,
    EVENT_LIMITATION,
    EVENT_REPLY,
    EVENT_STATE_CLOSED,
    EVENT_STATE_IGNORED,
    EVENT_STATE_OPEN,
    EVENT_STATE_REPLIED,
    EVENT_STATE_SATISFIED,
    MODULE_GST,
    UnifiedCase,
    UnifiedEvent,
    case_uid,
    event_uid,
)

_GST_CASE_STATE_KEY = "gst_case_state"


def _model():
    import ui.gst_proceedings_model as model
    return model


def _case_state(store) -> dict:
    """The vault's ``gst_case_state`` merged with store close overrides."""
    vault = getattr(store, "_vault", None)
    if vault is None:
        return {}
    try:
        state = dict(vault.get_setting(_GST_CASE_STATE_KEY, {}) or {})
    except Exception:
        state = {}
    overrides = getattr(store, "case_close_overrides", None)
    for uid, closed in ((overrides() if callable(overrides) else {}) or {}).items():
        if not uid.startswith(f"{MODULE_GST}:"):
            continue
        native = uid.split(":", 1)[1]
        entry = state.get(native)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry["closed"] = bool(closed)
        state[native] = entry
    return state


def _doc_overrides(store) -> dict:
    getter = getattr(store, "doc_overrides", None)
    return dict(getter()) if callable(getter) else {}


def _nearest_limitation(case):
    model = _model()
    rows = [row for row in case.limitations
            if row.status != "Satisfied" and row.due_date]
    if not rows:
        return None
    return min(rows, key=lambda row: model._parse_date(row.due_date)
               or _date.max)


class GstAdapter:
    key = MODULE_GST
    label = "GST"

    def __init__(self):
        self._case_cache: dict = {}

    # -- cases -----------------------------------------------------------

    def collect_cases(self, root, assessees, store, today=None):
        model = _model()
        cases = model.build_cases(root, assessees, today=today,
                                  case_state=_case_state(store),
                                  doc_overrides=_doc_overrides(store))
        self._case_cache = {case.id: case for case in cases}
        matter_map = store.case_matter_map()

        out = []
        for case in cases:
            uid = case_uid(MODULE_GST, case.id)
            nearest = _nearest_limitation(case)
            out.append(UnifiedCase(
                uid=uid,
                module=MODULE_GST,
                native_id=case.id,
                client_pan=case.client_key,
                client_name=case.client_name,
                title=case.title,
                assessment_year="",
                status=case.status,
                urgency=_case_urgency(case, today),
                case_type="assessment" if case.is_order else "notice",
                matter_id=matter_map.get(uid, ""),
                closed=not case.case_open,
                replied=case.responded,
                ignored=store.case_ignored(uid),
                issued=case.display_issued or case.issued,
                due=case.display_due,
                issued_date=model._parse_date(case.display_issued),
                due_date=model._due_date_of(case),
                limitation=nearest.due_date if nearest is not None else "",
                limitation_date=(model._parse_date(nearest.due_date)
                                 if nearest is not None else None),
                has_limitation=bool(nearest is not None),
            ))
        return out

    # -- events ----------------------------------------------------------

    def collect_events(self, cases, store, today=None):
        model = _model()
        current = today or model._today()
        doc_overrides = _doc_overrides(store)
        out = []
        for uc in cases:
            if uc.module != MODULE_GST:
                continue
            case = self._case_cache.get(uc.native_id)
            if case is None:
                continue
            override = (doc_overrides.get(f"gst:{case.id}")
                        or doc_overrides.get(f"gst:{case.ref_id}")
                        or doc_overrides.get(f"{MODULE_GST}:{case.id}") or {})
            due = model._due_date_of(case)
            hidden = bool(override.get("ignored"))
            replied = uc.replied or bool(override.get("replied"))
            if due is not None:
                if uc.closed:
                    state = EVENT_STATE_CLOSED
                elif replied:
                    state = EVENT_STATE_REPLIED
                elif uc.ignored or hidden:
                    state = EVENT_STATE_IGNORED
                else:
                    state = EVENT_STATE_OPEN
                overdue = due < current
                soon = not overdue and 0 <= (due - current).days <= 7
                out.append(UnifiedEvent(
                    eid=event_uid(uc.uid, EVENT_REPLY, case.id),
                    case_uid=uc.uid,
                    module=MODULE_GST,
                    kind=EVENT_REPLY,
                    title=f"Reply due — {case.title}",
                    date=due,
                    state=state,
                    urgency="High" if (overdue or soon) else "Medium",
                    native_doc_id=case.id,
                ))
            # A hearing is a dated event, never a deadline: it is open while
            # it is still ahead and closed once the date has passed, and it is
            # never marked overdue (F-133).
            for entry in case.history or []:
                if getattr(entry, "kind", "") not in ("hearing", "adjournment"):
                    continue
                hearing_date = model._parse_date(getattr(entry, "date_text", ""))
                if hearing_date is None:
                    continue
                if uc.closed:
                    state = EVENT_STATE_CLOSED
                elif hearing_date < current:
                    state = EVENT_STATE_CLOSED      # held, not overdue
                elif uc.ignored or hidden:
                    state = EVENT_STATE_IGNORED
                else:
                    state = EVENT_STATE_OPEN
                soon = state == EVENT_STATE_OPEN \
                    and 0 <= (hearing_date - current).days <= 7
                out.append(UnifiedEvent(
                    eid=event_uid(uc.uid, EVENT_HEARING, entry.key),
                    case_uid=uc.uid,
                    module=MODULE_GST,
                    kind=EVENT_HEARING,
                    title=entry.title or "Personal hearing",
                    date=hearing_date,
                    state=state,
                    urgency="High" if soon else "Medium",
                    native_doc_id=entry.key,
                ))
            for lim in case.limitations or []:
                lim_date = model._parse_date(lim.due_date)
                if lim_date is None or lim.status == "Satisfied":
                    continue
                if uc.closed:
                    state = EVENT_STATE_CLOSED
                elif hidden or uc.ignored:
                    state = EVENT_STATE_IGNORED
                else:
                    state = EVENT_STATE_OPEN
                out.append(UnifiedEvent(
                    eid=event_uid(uc.uid, EVENT_LIMITATION, lim.key),
                    case_uid=uc.uid,
                    module=MODULE_GST,
                    kind=EVENT_LIMITATION,
                    title=f"{lim.title} ({lim.provision})",
                    date=lim_date,
                    state=state,
                    urgency="High" if lim.status == "Overdue" else "Medium",
                    native_doc_id=case.id,
                ))
        return out


def _case_urgency(case, today) -> str:
    model = _model()
    if not case.case_open:
        return "Low"
    current = today or model._today()
    due = model._due_date_of(case)
    if due is not None and due < current:
        return "High"
    if due is not None and 0 <= (due - current).days <= 7:
        return "Medium"
    if any(row.status == "Overdue" for row in case.limitations or []):
        return "High"
    return "Low"


__all__ = ["GstAdapter"]
