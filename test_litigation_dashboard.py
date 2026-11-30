"""B-40 / WS-2 — Litigation hub dashboard (headless, offscreen).

Asserts the Issued / Reply-due columns, the per-module breakdown line, the
side-pane history block and that a GST case opens through the
``openCaseRequested`` signal.
"""

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

pytest.importorskip("PyQt6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.litigation.model import (  # noqa: E402
    EVENT_REPLY,
    UnifiedCase,
    UnifiedEvent,
    event_uid,
)


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


class _Handlers:
    """Minimal callback bundle: the dashboard calls these on actions."""

    def __init__(self):
        self.matter_options = lambda: []

    def __getattr__(self, name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


def _case(module, native, **extra):
    values = dict(
        uid=f"{module}:{native}", module=module, native_id=native,
        client_pan="GSTLOGIN01" if module == "gst" else "AABCP1234F",
        client_name="Sample Client", title=f"{module.upper()} sample notice",
        assessment_year="2025-26" if module == "it" else "",
        status="Open", urgency="High", case_type="notice",
    )
    values.update(extra)
    return UnifiedCase(**values)


def _dashboard(app):
    from ui.litigation.dashboard import LitigationDashboard
    dash = LitigationDashboard(_Handlers())
    dash.resize(1400, 800)
    return dash


def _data():
    cases = [
        _case("gst", "GSTLOGIN01:01", issued="17-Nov-2025", due="05-Dec-2026",
              issued_date=date(2025, 11, 17), due_date=date(2026, 12, 5),
              limitation="31-Dec-2027", has_limitation=True),
        _case("it", "AABCP1234F:01:AY_2025_26", issued="01-Oct-2026",
              due="15-Nov-2026", issued_date=date(2026, 10, 1),
              due_date=date(2026, 11, 15), case_type="appeal"),
    ]
    events = [
        UnifiedEvent(eid=event_uid("gst:GSTLOGIN01:01", EVENT_REPLY, "n1"),
                     case_uid="gst:GSTLOGIN01:01", module="gst",
                     kind=EVENT_REPLY, title="Reply due", date=date(2026, 12, 5),
                     state="open", urgency="Medium", native_doc_id="n1"),
    ]
    return cases, events


def test_columns_show_issued_and_reply_due(app):
    from ui.litigation.dashboard import _COLS
    assert "Issued" in _COLS and "Reply due" in _COLS
    assert "Matter" not in _COLS and "AY" not in _COLS

    dash = _dashboard(app)
    cases, events = _data()
    dash.set_data(cases, events)
    issued_col = _COLS.index("Issued")
    due_col = _COLS.index("Reply due")
    shown_issued = {dash._table.item(row, issued_col).text()
                    for row in range(dash._table.rowCount())}
    shown_due = {dash._table.item(row, due_col).text()
                 for row in range(dash._table.rowCount())}
    assert "17-Nov-2025" in shown_issued
    assert "05-Dec-2026" in shown_due


def test_breakdown_line_mentions_modules(app):
    dash = _dashboard(app)
    cases, events = _data()
    dash.set_data(cases, events)
    text = dash._breakdown.text()
    assert "Income Tax" in text and "GST" in text
    assert "Matters" in text and "Under appeal" in text


def test_side_pane_shows_issued_due_timeline_and_history(app):
    dash = _dashboard(app)
    cases, events = _data()
    dash.set_history({
        "gst:GSTLOGIN01:01": [
            {"ts": "05-Nov-2026 10:00", "action": "closed", "label": ""},
            {"ts": "01-Nov-2026 09:00", "action": "note",
             "label": "waiting for the portal"},
        ],
    })
    dash.set_data(cases, events)
    dash._render_detail(cases[0])

    meta = dash._side_meta.text()
    assert "17-Nov-2025" in meta and "05-Dec-2026" in meta
    assert "Matter" in meta and "AY / Period" in meta
    assert "not legal advice" in meta.lower()

    timeline = dash._side_timeline.text()
    assert "Reply due" in timeline

    history = dash._side_history.text()
    assert "Case closed" in history
    assert "waiting for the portal" in history


def test_history_empty_state(app):
    dash = _dashboard(app)
    cases, _events = _data()
    dash.set_data(cases, [])
    dash._render_detail(cases[1])
    assert "No actions recorded yet" in dash._side_history.text()


def test_gst_case_emits_open_signal(app):
    dash = _dashboard(app)
    cases, events = _data()
    dash.set_data(cases, events)
    received = []
    dash.openCaseRequested.connect(lambda m, n: received.append((m, n)))
    dash._render_detail(cases[0])
    dash._open_selected()
    assert received == [("gst", "GSTLOGIN01:01")]


def test_mark_replied_uses_the_module_prefix(app):
    from ui.litigation.dashboard import LitigationDashboard
    recorded = {}

    class Handlers(_Handlers):
        def mark_replied(self, case_uid, doc_uid):
            recorded["args"] = (case_uid, doc_uid)

    dash = LitigationDashboard(Handlers())
    cases, events = _data()
    dash.set_data(cases, events)
    dash._mark_replied(cases[0])
    assert recorded["args"] == ("gst:GSTLOGIN01:01", "gst:n1")


def test_due_cell_is_tinted_by_date(app):
    t_before = _dashboard(app)
    cases, events = _data()
    t_before.set_data(cases, events)
    from ui.litigation.dashboard import _COLS
    col = _COLS.index("Reply due")
    for row in range(t_before._table.rowCount()):
        case = t_before._rows[row]
        colour = t_before._table.item(row, col).foreground().color().name()
        assert colour.upper() == t_before._due_color(case).upper()


def test_theme_repaint_keeps_history(app):
    from themes import get_theme
    dash = _dashboard(app)
    cases, events = _data()
    dash.set_history({"it:AABCP1234F:01:AY_2025_26": [
        {"ts": "05-Nov-2026", "action": "reopened", "label": ""}]})
    dash.set_data(cases, events)
    dash._render_detail(cases[1])
    dash.repaint_theme(get_theme("dark"))
    assert "Case reopened" in dash._side_history.text()
