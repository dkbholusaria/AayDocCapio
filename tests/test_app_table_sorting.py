"""F-47 — app-level tables: client picker sorting and widget safety.

The main clients grid is exercised through its source contract: it must sort
the client records and rebuild rows, never call Qt's own ``setSortingEnabled``
(which moves cells but leaves the tick-box and path widgets behind).
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("PyQt6")


def _clients():
    return [
        {"id": "c", "name": "Gamma", "pan": "AABCP1236H"},
        {"id": "a", "name": "alpha", "pan": "AABCP1234F"},
        {"id": "b", "name": "Beta", "pan": "AABCP1235G"},
    ]


def test_client_picker_sorts_and_keeps_ticks(qapp):
    from app import _ClientPickerDialog

    dlg = _ClientPickerDialog(None, _clients(), "delete")
    # tick the client that starts last
    for client_id, box in dlg._checks:
        if client_id == "c":
            box.setChecked(True)

    dlg._sorter.toggle(1)
    assert [c["name"] for c in dlg._clients] == ["alpha", "Beta", "Gamma"]
    assert dlg.selected_ids == ["c"]

    dlg._sorter.toggle(1)
    assert [c["name"] for c in dlg._clients] == ["Gamma", "Beta", "alpha"]
    assert dlg.selected_ids == ["c"]


def test_client_picker_tick_follows_the_same_row_after_sort(qapp):
    from app import _ClientPickerDialog

    dlg = _ClientPickerDialog(None, _clients(), "delete")
    dlg._sorter.toggle(2)          # PAN ascending
    # the widget at row 0 must be the client now shown at row 0
    row_zero_id = dlg._clients[0]["id"]
    assert dlg._checks[0][0] == row_zero_id

    dlg._checks[0][1].setChecked(True)
    assert dlg.selected_ids == [row_zero_id]
    assert dlg._checks[0][1].isChecked()


def test_main_clients_grid_sorts_source_records_not_widget_cells():
    source = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "app.py"), encoding="utf-8").read()
    assert "self._client_sorter = HeaderSorter(" in source
    assert "self.assessee_list = self._client_sorter.sort(self.assessee_list)" in source
    assert ".setSortingEnabled(True)" not in source


def test_home_downloads_sorts_source_records():
    source = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "app.py"), encoding="utf-8").read()
    assert "self._dl_sorter = HeaderSorter(" in source
    assert "assessees = self._dl_sorter.sort(assessees)" in source
