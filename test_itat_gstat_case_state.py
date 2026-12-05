"""Tests for ITAT/GSTAT manual case state and hearing history (#46)."""

import ast
import os
import re
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.adapters import collect_all
from core.litigation.calendar import visible_events
from core.litigation.model import (
    EVENT_HEARING,
    EVENT_STATE_CLOSED,
    EVENT_STATE_OPEN,
    MODULE_GSTAT,
    MODULE_ITAT,
)
from core.litigation.store import LitigationStore
from vault import VaultManager

TODAY = date(2026, 11, 30)

ITAT_SAMPLE = {
    "id": "itat_sample_1",
    "appeal_number": "ITA 100/DEL/2026",
    "case_status": "Pending",
    "next_hearing": "14-Dec-2026",
}

GSTAT_SAMPLE = {
    "id": "gstat_sample_1",
    "name": "Sample Appellant vs Sample Respondent",
    "case_status": "Disposed",
    "next_hearing": "14-Dec-2026",
}


def _store():
    tmp = tempfile.TemporaryDirectory()
    vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
    return tmp, LitigationStore(vault)


def _case(cases, module, native_id):
    uid = f"{module}:{native_id}"
    match = [c for c in cases if c.uid == uid]
    assert len(match) == 1, f"expected one {module} case for {uid}, got {len(match)}"
    return match[0]


def _hearings(events, uid):
    return [
        e for e in events
        if e.kind == EVENT_HEARING and e.case_uid == uid
    ]


def test_itat_manual_close_overrides_pending_portal_status():
    tmp, store = _store()
    try:
        store.add_itat_case(dict(ITAT_SAMPLE))
        uid = f"{MODULE_ITAT}:{ITAT_SAMPLE['id']}"
        store.set_case_closed(uid, True)

        cases, events = collect_all(tmp.name, [], store, today=TODAY)
        case = _case(cases, MODULE_ITAT, ITAT_SAMPLE["id"])
        assert case.closed is True

        hearings = _hearings(events, uid)
        assert len(hearings) == 1
        assert hearings[0].state == EVENT_STATE_CLOSED
        assert hearings[0] not in visible_events(events)
    finally:
        tmp.cleanup()


def test_gstat_manual_reopen_overrides_disposed_portal_status():
    tmp, store = _store()
    try:
        store.add_gstat_case(dict(GSTAT_SAMPLE))
        uid = f"{MODULE_GSTAT}:{GSTAT_SAMPLE['id']}"
        store.set_case_closed(uid, False)

        cases, events = collect_all(tmp.name, [], store, today=TODAY)
        case = _case(cases, MODULE_GSTAT, GSTAT_SAMPLE["id"])
        assert case.closed is False

        hearings = _hearings(events, uid)
        assert len(hearings) == 1
        assert hearings[0].state == EVENT_STATE_OPEN
        assert hearings[0] in visible_events(events)
    finally:
        tmp.cleanup()


def test_all_hearing_dates_become_calendar_events():
    tmp, store = _store()
    try:
        row = dict(ITAT_SAMPLE)
        row["next_hearing"] = "20-Dec-2026"
        store.add_itat_case(row)
        uid = f"{MODULE_ITAT}:{row['id']}"
        store.add_hearing(uid, "10-Nov-2026")

        _cases, events = collect_all(tmp.name, [], store, today=TODAY)
        hearings = _hearings(events, uid)
        assert len(hearings) == 2
        assert {e.date for e in hearings} == {
            date(2026, 11, 10),
            date(2026, 12, 20),
        }

        latest = next(e for e in hearings if e.date == date(2026, 12, 20))
        older = next(e for e in hearings if e.date == date(2026, 11, 10))
        assert latest.title.startswith("Next hearing")
        assert older.title.startswith("Hearing")
        assert not older.title.startswith("Next hearing")
    finally:
        tmp.cleanup()


def test_duplicate_hearing_dates_collapse_to_one_event():
    tmp, store = _store()
    try:
        store.add_gstat_case(dict(GSTAT_SAMPLE))
        uid = f"{MODULE_GSTAT}:{GSTAT_SAMPLE['id']}"
        store.add_hearing(uid, "14-Dec-2026")

        _cases, events = collect_all(tmp.name, [], store, today=TODAY)
        hearings = _hearings(events, uid)
        assert len(hearings) == 1
        assert hearings[0].date == date(2026, 12, 14)
    finally:
        tmp.cleanup()


def test_record_hearing_change_archives_previous_once():
    tmp, store = _store()
    try:
        row = dict(ITAT_SAMPLE)
        row["next_hearing"] = "20-Dec-2026"
        store.add_itat_case(row)
        uid = f"{MODULE_ITAT}:{row['id']}"

        assert store.record_hearing_change(uid, "10-Nov-2026", "20-Dec-2026") is True
        assert store.hearings(uid) == ["10-Nov-2026"]
        assert store.itat_cases()[0]["next_hearing"] == "20-Dec-2026"

        assert store.record_hearing_change(uid, "10-Nov-2026", "20-Dec-2026") is False
        assert store.hearings(uid) == ["10-Nov-2026"]
        assert store.itat_cases()[0]["next_hearing"] == "20-Dec-2026"
    finally:
        tmp.cleanup()


def test_record_hearing_change_noop_cases():
    tmp, store = _store()
    try:
        uid = "itat:itat_sample_1"
        assert store.record_hearing_change(uid, "", "20-Dec-2026") is False
        assert store.record_hearing_change(uid, "10-Nov-2026", "") is False
        assert store.record_hearing_change(uid, "20-Dec-2026", "20-Dec-2026") is False
        assert store.hearings(uid) == []
    finally:
        tmp.cleanup()


def test_blank_next_hearing_has_no_event_with_empty_history():
    tmp, store = _store()
    try:
        row = dict(GSTAT_SAMPLE)
        row["next_hearing"] = ""
        store.add_gstat_case(row)
        uid = f"{MODULE_GSTAT}:{row['id']}"

        _cases, events = collect_all(tmp.name, [], store, today=TODAY)
        assert store.hearings(uid) == []
        assert _hearings(events, uid) == []
    finally:
        tmp.cleanup()


def _cols_from_view(text):
    match = re.search(r"_COLS\s*=\s*(\([^)]*\))", text, re.S)
    assert match, "_COLS tuple not found"
    return ast.literal_eval(match.group(1))


def test_case_state_controls_in_itat_and_gstat_views():
    base = os.path.dirname(os.path.abspath(__file__))
    for name in ("itat_view.py", "gstat_view.py"):
        path = os.path.join(base, "ui", "litigation", name)
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()

        cols = _cols_from_view(text)
        assert "State" in cols, f"{name}: _COLS is missing the State column"
        assert "Close Case" in text, f"{name}: missing Close Case action"
        assert "Reopen Case" in text, f"{name}: missing Reopen Case action"
        assert "store.set_case_closed" in text, \
            f"{name}: missing store.set_case_closed call"
        assert "store.record_hearing_change" in text, \
            f"{name}: missing store.record_hearing_change call"
