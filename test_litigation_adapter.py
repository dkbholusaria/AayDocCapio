"""Tests for the Income Tax litigation adapter (F-26)."""

import json
import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.adapters import collect_all
from core.litigation.model import EVENT_REPLY, MODULE_IT
from core.litigation.store import LitigationStore
from vault import VaultManager


def _make_root(tmp, meta):
    """Lay out <root>/<PAN>-<Name>/AY_2024_25/e-Proceedings/1 - Scrutiny/."""
    pan = "AABCP1234F"
    client = os.path.join(tmp, f"{pan}-Sample Client")
    year = os.path.join(client, "AY_2024_25")
    eproc = os.path.join(year, "e-Proceedings")
    proc = os.path.join(eproc, "1 - Scrutiny")
    os.makedirs(proc)
    with open(os.path.join(proc, "_meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    return tmp


def _vault_and_store(tmp):
    vault = VaultManager(vault_path=os.path.join(tmp, "v.json"))
    return vault, LitigationStore(vault)


META = {
    "proceeding": {"name": "Scrutiny", "ay": "2024-25"},
    "notices": [
        {
            "index": 1,
            "description": "Notice under section 143(2)",
            "section": "143(2)",
            "issued_on": "01-Oct-2026",
            "response_due": "15-Nov-2026",
        },
    ],
}


def test_adapter_builds_unified_case_and_reply_event():
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    cases, events = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    assert len(cases) == 1
    case = cases[0]
    assert case.module == MODULE_IT
    assert case.client_pan == "AABCP1234F"
    assert case.case_type == "notice"

    replies = [e for e in events if e.kind == EVENT_REPLY]
    assert replies and replies[0].date == date(2026, 11, 15)
    assert replies[0].visible is True


def test_closing_case_from_litigation_updates_it_model_status():
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    cases, _ = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    uid = cases[0].uid
    store.set_case_closed(uid, True)

    cases2, events2 = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    assert cases2[0].closed is True
    assert cases2[0].status == "Closed"
    replies = [e for e in events2 if e.kind == EVENT_REPLY]
    assert replies and replies[0].visible is False


def test_manual_hearing_creates_separate_calendar_event():
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    cases, _ = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    uid = cases[0].uid
    store.add_hearing(uid, "20-Nov-2026")

    _, events = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    hearings = [e for e in events if e.kind == "hearing"]
    assert len(hearings) == 1
    assert hearings[0].date == date(2026, 11, 20)


def test_replied_doc_override_hides_reply_event():
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    _, events = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    reply_event = next(e for e in events if e.kind == EVENT_REPLY)
    store.set_doc_replied(f"it:{reply_event.native_doc_id}", True)

    _, events2 = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    replies = [e for e in events2 if e.kind == EVENT_REPLY]
    assert replies and replies[0].visible is False


def test_event_level_ignore_hides_deadline():
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    _, events = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    reply_event = next(e for e in events if e.kind == EVENT_REPLY)
    assert reply_event.visible is True

    store.set_doc_ignored(reply_event.eid, True)

    _, events2 = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    replies = [e for e in events2 if e.kind == EVENT_REPLY]
    assert replies and replies[0].visible is False


META_VC = {
    "proceeding": {"name": "Assessment u/s 147", "ay": "2015-16"},
    "notices": [
        {"index": 1, "description": "Show Cause Notice u/s 147",
         "section": "147", "issued_on": "01-Feb-2024",
         "response_due": "08-Feb-2024",
         "ref_id": "100075092422"},
    ],
    "hearings": [
        {"notice_ref": "100075092422", "vc_datetime": "07-Mar-2024 12:30 PM",
         "status": "Approved", "files": []},
        {"notice_ref": "100075092422", "vc_datetime": "20-Dec-2026 11:00 AM",
         "status": "Scheduled", "files": []},
    ],
}


def test_vc_hearings_become_hearing_events():
    from core.litigation.model import EVENT_HEARING
    tmp = tempfile.mkdtemp()
    _make_root(tmp, META_VC)
    _, store = _vault_and_store(tmp)
    assessees = [{"pan": "AABCP1234F", "name": "Sample Client"}]

    _, events = collect_all(tmp, assessees, store, today=date(2026, 10, 20))
    vc = [e for e in events if e.kind == EVENT_HEARING
          and e.title.startswith("Video conferencing")]
    dates = sorted(e.date for e in vc)
    assert dates == [date(2024, 3, 7), date(2026, 12, 20)]
    past = next(e for e in vc if e.date == date(2024, 3, 7))
    future = next(e for e in vc if e.date == date(2026, 12, 20))
    # A past VC is closed (held) and hidden; a future one is open + visible.
    assert past.visible is False
    assert future.visible is True


# -- GST hearings (F-133) ---------------------------------------------------

def _make_gst_root(tmp, notices):
    client = os.path.join(tmp, "GSTLOGIN01-Sample Client")
    base = os.path.join(client, "GST-Proceedings")
    os.makedirs(base)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as fh:
        json.dump({"schema": 2, "module": "gst",
                   "downloaded_at": "2026-11-30 10:00:00",
                   "notices": notices}, fh)
    return tmp


def _gst_notice(index, hearing_date, **extra):
    row = {"index": index, "notice_type": "DRC-01", "ref_id": f"AA{index:010d}",
           "gstin": "00AAAAA0000A0Z0", "section": "73",
           "issued_on": "01-Oct-2026", "due_date": "30-Nov-2026",
           "hearing_date": hearing_date, "status": "Pending",
           "responded": False, "is_order": False, "files": []}
    row.update(extra)
    return row


def test_gst_hearing_is_a_separate_calendar_event():
    tmp = tempfile.mkdtemp()
    _make_gst_root(tmp, [_gst_notice(1, "05-Nov-2026")])
    _, store = _vault_and_store(tmp)
    assessees = [{"gst_username": "GSTLOGIN01", "name": "Sample Client"}]

    _, events = collect_all(tmp, assessees, store, today=date(2026, 11, 1))
    hearings = [e for e in events if e.kind == "hearing"]
    assert len(hearings) == 1
    hearing = hearings[0]
    assert hearing.module == "gst"
    assert hearing.date == date(2026, 11, 5)
    assert hearing.state == "open"
    assert hearing.visible is True
    assert hearing.urgency == "High"          # within the week


def test_gst_past_hearing_is_closed_not_overdue():
    tmp = tempfile.mkdtemp()
    _make_gst_root(tmp, [_gst_notice(1, "05-Nov-2026")])
    _, store = _vault_and_store(tmp)
    assessees = [{"gst_username": "GSTLOGIN01", "name": "Sample Client"}]

    _, events = collect_all(tmp, assessees, store, today=date(2026, 11, 20))
    hearing = next(e for e in events if e.kind == "hearing")
    assert hearing.state == "closed"
    assert hearing.visible is False           # gone from the calendar
    assert hearing.urgency == "Medium"        # never escalated like a deadline
