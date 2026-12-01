"""B-40 / WS-2 — GST workspace UI (headless, offscreen).

Builds the real workspace against a fabricated ``_meta.json`` tree and a
dict-backed fake vault. Skips cleanly when PyQt6 is unavailable.
"""

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

pytest.importorskip("PyQt6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QFrame, QLabel  # noqa: E402

ASSESSEES = [{"gst_username": "GSTLOGIN01", "name": "Sample Client"}]


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


class FakeVault:
    """Only the two settings calls the workspace and the store use."""

    def __init__(self, settings):
        self._settings = dict(settings)

    def get_setting(self, key, default=None):
        return self._settings.get(key, default)

    def update_setting(self, key, value):
        self._settings[key] = value


def _write_meta(root, notices, schema=2):
    base = os.path.join(root, "GSTLOGIN01-Sample Client", "GST-Proceedings")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "_meta.json"), "w", encoding="utf-8") as fh:
        json.dump({"schema": schema, "module": "gst",
                   "downloaded_at": "2026-11-28 10:00:00",
                   "notices": notices}, fh)
    return base


def _standard_notices():
    return [
        {"index": 1, "notice_type": "DRC-01", "ref_id": "AA0000000001",
         "gstin": "00AAAAA0000A0Z0", "section": "73",
         "issued_on": "17 Nov 2025", "due_date": "05-Dec-2026",
         "status": "Pending", "files": []},
        {"index": 2, "notice_type": "DRC-07", "ref_id": "AA0000000002",
         "gstin": "00AAAAA0000A0Z0", "section": "73",
         "issued_on": "18-Dec-2025", "amount": "1,234.50", "is_order": True,
         "order_files": ["order.pdf"],
         "details": [{"bucket": "order", "period_from": "01/07/2017",
                      "period_to": "31/03/2018", "section": ["73"]}]},
        {"index": 3, "notice_type": "DRC-01", "ref_id": "AA0000000003",
         "gstin": "00AAAAA0000A0Z0", "section": "73",
         "issued_on": "01-Nov-2026", "due_date": "As Applicable*",
         "status": "Pending", "files": [],
         "details": [{"bucket": "remand", "doc_type": "Remand order"}]},
    ]


def _workspace(app, notices=None, **settings):
    tmp = tempfile.mkdtemp()
    _write_meta(tmp, notices if notices is not None else _standard_notices())
    vault = FakeVault({"download_root_dir": tmp, **settings})
    from ui.gst_proceedings import GstProceedingsWorkspace
    ws = GstProceedingsWorkspace(vault, lambda: list(ASSESSEES))
    ws.resize(1500, 850)
    ws.refresh()
    return tmp, vault, ws


# -- T29 --------------------------------------------------------------------

def test_kpi_cards_clickable_and_filter(app):
    _, _, ws = _workspace(app)
    assert len(ws._kpi_cards) == 13
    assert ws._table.rowCount() == 3

    ws._on_kpi("due7")
    assert not ws._kpi_pill.isHidden()
    assert ws._table.rowCount() == 1
    assert ws._table.rowCount() == ws.kpi_snapshot()["due7"]

    ws._clear_kpi_filter()
    assert ws._kpi_pill.isHidden()
    assert ws._table.rowCount() == 3


def test_every_count_card_equals_its_row_count(app):
    _, _, ws = _workspace(app)
    snapshot = ws.kpi_snapshot()
    for key in ("cases", "open_cases", "fresh_notices", "due7", "due15",
                "overdue", "replied", "closed_by_order", "remanded",
                "overdue_limitations"):
        ws._on_kpi(key)
        assert ws._table.rowCount() == snapshot[key], key


def test_clicking_the_active_card_again_clears_it(app):
    _, _, ws = _workspace(app)
    ws._on_kpi("open_cases")
    assert ws.kpi_filter() == "open_cases"
    ws._on_kpi("open_cases")
    assert ws.kpi_filter() == ""


def test_kpi_composes_with_type_filter(app):
    _, _, ws = _workspace(app)
    ws._on_kpi("cases")
    index = ws._type_filter.findData("DRC-01")
    ws._type_filter.setCurrentIndex(index)
    assert ws._table.rowCount() == 2
    ws._type_filter.setCurrentIndex(0)


# -- T30 --------------------------------------------------------------------

def test_display_dates_in_the_table(app):
    _, _, ws = _workspace(app)
    issued = [ws._table.item(row, 0).text() for row in range(ws._table.rowCount())]
    assert "17-Nov-2025" in issued
    # "As Applicable*" is a sentinel, never shown as a date.
    due_cells = [ws._table.item(row, 5).text()
                 for row in range(ws._table.rowCount())]
    assert "\u2014" in due_cells
    assert not any("As Applicable" in cell for cell in due_cells)


def test_raw_portal_date_is_kept_in_the_tooltip(app):
    _, _, ws = _workspace(app)
    for row in range(ws._table.rowCount()):
        if ws._table.item(row, 0).text() == "17-Nov-2025":
            assert "17 Nov 2025" in ws._table.item(row, 0).toolTip()
            return
    pytest.fail("expected the normalised date row")


def test_chain_column_shows_multi_row_chains(app):
    notices = [
        {"index": 1, "notice_type": "DRC-01", "ref_id": "SAME",
         "case_id": "CASE-9", "issued_on": "01-Nov-2025", "files": []},
        {"index": 2, "notice_type": "DRC-07", "ref_id": "SAME2",
         "case_id": "CASE-9", "issued_on": "01-Dec-2025", "is_order": True,
         "order_files": ["o.pdf"]},
    ]
    _, _, ws = _workspace(app, notices)
    chain_cells = [ws._table.item(row, 8).text()
                   for row in range(ws._table.rowCount())]
    assert chain_cells == ["2 in chain", "2 in chain"]


# -- T31 --------------------------------------------------------------------

def test_close_reopen_persists_in_vault_and_store(app):
    _, vault, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:01")
    assert ws.selected_case_id() == "GSTLOGIN01:01"

    ws._set_case_closed("GSTLOGIN01:01", True)
    state = vault.get_setting("gst_case_state", {})
    assert state["GSTLOGIN01:01"]["closed"] is True
    assert state["GSTLOGIN01:01"]["updated"]
    assert state["GSTLOGIN01:01"]["ref_id"] == "AA0000000001"

    # Mirrored into the litigation store for the hub, with history.
    from core.litigation.store import LitigationStore
    store = LitigationStore(vault)
    assert store.case_closed("gst:GSTLOGIN01:01") is True
    assert [e["action"] for e in store.history("gst:GSTLOGIN01:01")] \
        == ["closed"]

    # Survives a rescan.
    ws.refresh()
    case = ws._case_by_id["GSTLOGIN01:01"]
    assert case.case_open is False
    assert ws.badges_text().count("CASE CLOSED") == 1

    ws._set_case_closed("GSTLOGIN01:01", False)
    assert vault.get_setting("gst_case_state", {})[
        "GSTLOGIN01:01"]["closed"] is False
    ws.refresh()
    assert ws._case_by_id["GSTLOGIN01:01"].case_open is True


def test_manual_close_shows_the_override_badge(app):
    _, _, ws = _workspace(app)
    # B-134: :02 is the DRC-07 order row and stays open (its own appeal
    # decision is still pending), so closing it manually is the override.
    ws.goto_case("GSTLOGIN01:02")
    assert "CASE OPEN" in ws.badges_text()
    ws._set_case_closed("GSTLOGIN01:02", True)
    assert "MANUALLY CLOSED" in ws.badges_text()

    # The same override on a notice row.
    ws.goto_case("GSTLOGIN01:01")
    ws._set_case_closed("GSTLOGIN01:01", True)
    assert "MANUALLY CLOSED" in ws.badges_text()

    # Reopening a case the portal closed is the opposite override.
    closed_notice = [{
        "index": 1, "notice_type": "DRC-01", "ref_id": "AA0000000009",
        "gstin": "00AAAAA0000A0Z0", "section": "73",
        "issued_on": "17 Nov 2026", "due_date": "05-Dec-2026",
        "status": "Closed", "files": []}]
    _, _, reopened = _workspace(app, notices=closed_notice)
    reopened.goto_case("GSTLOGIN01:01")
    assert "CASE CLOSED" in reopened.badges_text()
    reopened._set_case_closed("GSTLOGIN01:01", False)
    assert "REOPENED BY YOU" in reopened.badges_text()


def test_refresh_keeps_the_selected_case(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:02")
    ws.refresh()
    assert ws.selected_case_id() == "GSTLOGIN01:02"


# -- T32 --------------------------------------------------------------------

def test_badges_for_open_closed_and_remanded(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:01")
    assert "CASE OPEN" in ws.badges_text()
    # B-134: an order is an open action, not a closed case.
    ws.goto_case("GSTLOGIN01:02")
    assert "CASE OPEN" in ws.badges_text()
    assert "CASE CLOSED" not in ws.badges_text()
    ws.goto_case("GSTLOGIN01:03")
    assert "REMANDED" in ws.badges_text()


# -- T33 --------------------------------------------------------------------

def test_detail_tabs_render(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:02")
    from ui.gst_proceedings import TAB_KEYS
    for index, key in enumerate(TAB_KEYS):
        ws._switch_tab(key)
        assert ws._stack.currentIndex() == index
        assert ws._stack.currentWidget() is not None
    ws._switch_tab("overview")


def test_timeline_tab_renders_entries(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:02")
    ws._switch_tab("timeline")
    cards = ws._timeline.findChildren(QFrame, "EprocTimelineCard")
    assert len(cards) >= 2          # the order record and its period/order row
    ws._switch_tab("overview")


def test_limitations_tab_shows_the_guidance_note(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:02")
    ws._switch_tab("limitations")
    page = ws._stack.currentWidget()
    texts = [label.text() for label in page.findChildren(QLabel)]
    joined = " ".join(texts)
    assert "not legal advice" in joined.lower()
    ws._switch_tab("overview")


def test_spotlight_carries_the_note(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:02")
    page = ws._stack.currentWidget()
    texts = " ".join(label.text() for label in
                     page.findChildren(QLabel))
    assert "Computed guidance" in texts


# -- T34 --------------------------------------------------------------------

def test_export_csv_rows_match_the_table(app):
    from ui.gst_proceedings import _COLUMNS, cases_to_csv
    _, _, ws = _workspace(app)
    rows = cases_to_csv(ws._filtered())
    assert rows[0] == list(_COLUMNS)
    assert len(rows) == ws._table.rowCount() + 1
    for column in range(len(_COLUMNS)):
        shown = [ws._table.item(row, column).text().replace("\n", " · ")
                 for row in range(ws._table.rowCount())]
        exported = [row[column] for row in rows[1:]]
        assert shown == exported, column


def test_indian_amount_grouping():
    from ui.gst_proceedings import _inr
    assert _inr(1234.5) == "1,234"
    assert _inr(1234567) == "12,34,567"
    assert _inr(0) == "0"


# -- T35 --------------------------------------------------------------------

def test_workspace_builds_in_both_themes(app):
    from themes import get_theme
    _, _, ws = _workspace(app)
    for name in ("dark", "light"):
        theme = get_theme(name)
        ws.repaint_theme(theme)
        assert len(ws._kpi_cards) == 13
        for card in ws._kpi_cards.values():
            assert card.styleSheet()
        assert ws._table.rowCount() == 3


def test_no_hardcoded_hex_in_new_ui_files():
    import re
    from pathlib import Path
    hex_re = re.compile(r"(?<!&)#[0-9A-Fa-f]{3}(?:[0-9A-Fa-f]{3})?\b")
    for name in ("ui/gst_proceedings.py", "ui/gst_case_timeline.py",
                 "ui/eproc_ui_kit.py"):
        for number, line in enumerate(
                Path(name).read_text(encoding="utf-8").splitlines(), 1):
            assert not hex_re.search(line), f"{name}:{number}: {line.strip()}"


# -- degradation ------------------------------------------------------------

def test_legacy_meta_without_dates_or_details_does_not_raise(app):
    notices = [{"index": 1, "notice_type": "DRC-01", "ref_id": "OLD1"}]
    _, _, ws = _workspace(app, notices)
    assert ws._table.rowCount() == 1
    for key in ("overview", "timeline", "appeals", "limitations"):
        ws._switch_tab(key)
    assert ws.badges_text()


def test_empty_root_shows_a_placeholder(app):
    tmp = tempfile.mkdtemp()
    vault = FakeVault({"download_root_dir": tmp})
    from ui.gst_proceedings import GstProceedingsWorkspace
    ws = GstProceedingsWorkspace(vault, lambda: list(ASSESSEES))
    ws.refresh()
    assert ws._table.rowCount() == 0
    assert ws.selected_case_id() == ""


def test_goto_case_clears_filters_when_needed(app):
    _, _, ws = _workspace(app)
    ws._on_kpi("due7")
    assert ws.goto_case("GSTLOGIN01:02") is None
    assert ws.selected_case_id() == "GSTLOGIN01:02"
    assert ws.kpi_filter() == ""


def test_copy_case_id_and_folder_helpers_do_not_raise(app):
    _, _, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:01")
    ws._copy_case_id("GSTLOGIN01:01")
    ws._open_case_folder()


def test_add_note_records_history(app):
    _, vault, ws = _workspace(app)
    ws.goto_case("GSTLOGIN01:01")
    ws._switch_tab("timeline")
    ws._note_edit.setText("05-Dec-2026 \u2014 waiting for the portal order")
    ws._add_note(ws._case_by_id["GSTLOGIN01:01"])
    from core.litigation.store import LitigationStore
    history = LitigationStore(vault).history("gst:GSTLOGIN01:01")
    assert history and history[0]["action"] == "note"
    assert "waiting for the portal order" in history[0]["label"]


# ---------------------------------------------------------------------------
# app.py wiring: the hub's "open case" reaches the GST Proceedings tab
# ---------------------------------------------------------------------------

def test_gst_proceedings_tab_constant_matches_the_tab_labels():
    import inspect
    import app as app_mod

    assert app_mod._GST_TAB_PROCEEDINGS == 2
    source = inspect.getsource(app_mod.AayDocCapioApp._mk_gst_page)
    assert '"Actions", "Download Documents", "Proceedings"' in source


def test_open_litigation_case_gst_branch_selects_the_case(monkeypatch):
    """``_open_litigation_case("gst", id)`` switches to GST ▸ Proceedings and
    selects the case. Built on a stub app so the real window is never created.
    """
    import types
    import app as app_mod

    seen = {}

    class _Ws:
        def refresh(self):
            seen["refresh"] = True

        def goto_case(self, native_id):
            seen["case"] = native_id

    inst = types.SimpleNamespace()
    inst._nav_shell = types.SimpleNamespace(go=lambda key: seen.setdefault("nav", key))
    inst._switch_gst_tab = lambda index: seen.setdefault("tab", index)
    inst._gst_ws = _Ws()
    inst.log = lambda *_: None

    app_mod.AayDocCapioApp._open_litigation_case(inst, "gst", "GSTLOGIN01:02")

    assert seen["nav"] == "gst"
    assert seen["tab"] == app_mod._GST_TAB_PROCEEDINGS
    assert seen["refresh"] is True
    assert seen["case"] == "GSTLOGIN01:02"
