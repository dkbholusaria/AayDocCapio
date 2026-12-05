"""Regression — the ITAT tab's "Add ITAT Case" button.

The dialog built its Save/Cancel row with ``QDialogButtonBox`` while that name
was never imported. Importing the module stayed fine, so the tab rendered and
looked healthy; only pressing "Add ITAT Case" blew up before the form appeared.

Two guards here:

* a static scan (no PyQt6 needed) that fails when a ``Q…`` widget name is used
  without being imported, which catches this whole class of bug in CI; and
* offscreen tests that open the real dialog and save through it.
"""

import ast
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_QT_NAME = re.compile(r"^Q[A-Z]\w*$")
_SCAN_DIRS = ("ui", "core", "automation")


def _qt_names_used_without_import(path):
    """Bare ``Q…`` names a module references but never imports or defines."""
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=str(path))
    imported, defined = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
    return sorted({
        node.id for node in ast.walk(tree)
        if isinstance(node, ast.Name) and _QT_NAME.match(node.id)
        and node.id not in imported and node.id not in defined
    })


def _python_files():
    for top in _SCAN_DIRS:
        for base, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for name in files:
                if name.endswith(".py"):
                    yield os.path.join(base, name)


def test_every_qt_widget_used_is_imported():
    offenders = {}
    for path in _python_files():
        missing = _qt_names_used_without_import(path)
        if missing:
            offenders[os.path.relpath(path, ROOT)] = missing
    assert offenders == {}, f"Qt names used but not imported: {offenders}"


# -- offscreen -------------------------------------------------------------

@pytest.fixture(scope="session")
def qapp():
    """Shadow conftest's fixture so only the Qt tests skip without PyQt6."""
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class _Handlers:
    def __init__(self):
        self.changes = 0

    def on_changed(self):
        self.changes += 1

    def __getattr__(self, name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


class _Store:
    """In-memory stand-in for the litigation store's ITAT slice."""

    def __init__(self):
        self.rows = []
        self.closed = set()

    def itat_cases(self):
        return [dict(row) for row in self.rows]

    def add_itat_case(self, case):
        self.rows.append(dict(case))
        return case

    def case_closed(self, uid):
        return uid in self.closed

    def set_case_closed(self, uid, closed):
        self.closed.discard(uid)
        if closed:
            self.closed.add(uid)


class _StubDialog:
    """Replaces the modal with a pre-filled answer so add_case() can run."""

    payload = {}
    last = None

    def __init__(self, parent=None, case=None):
        type(self).last = self
        self.parent = parent
        self.case = case

    def exec(self):
        from PyQt6.QtWidgets import QDialog
        return QDialog.DialogCode.Accepted

    def value(self):
        return dict(type(self).payload)


def _view(qapp):
    from ui.litigation.itat_view import ITATCasesView
    store = _Store()
    handlers = _Handlers()
    view = ITATCasesView(store, handlers)
    return view, store, handlers


def test_add_case_dialog_opens_with_save_and_cancel(qapp):
    from ui.litigation.itat_view import ITATCaseDialog
    from PyQt6.QtWidgets import QDialogButtonBox

    dlg = ITATCaseDialog(None)
    buttons = dlg.findChild(QDialogButtonBox)
    assert buttons is not None, "Add dialog has no Save/Cancel row"
    assert buttons.button(QDialogButtonBox.StandardButton.Save) is not None
    assert buttons.button(QDialogButtonBox.StandardButton.Cancel) is not None

    # The fields the view relies on must exist and start empty.
    assert dlg.bench.currentData()
    assert dlg.appeal_type.currentData()
    assert dlg.appeal_number.text() == ""


def test_add_case_button_saves_the_case_and_shows_a_row(qapp, monkeypatch):
    from ui.litigation import itat_view

    _StubDialog.payload = {
        "bench": "209", "bench_label": "Amritsar",
        "appeal_type": "ITA", "appeal_type_label": "Income Tax Appeal",
        "appeal_number_raw": "302", "year": "2026",
        "client_name": "Sample Client", "notes": "synthetic",
    }
    monkeypatch.setattr(itat_view, "ITATCaseDialog", _StubDialog)

    view, store, handlers = _view(qapp)
    assert view.table.rowCount() == 0

    view.add_case()

    assert len(store.rows) == 1
    saved = store.rows[0]
    assert saved["appeal_number_raw"] == "302"
    assert saved["appeal_number"] == "ITA 302/ASR/2026"
    assert saved["case_status"] == "Not fetched"

    # the new case is on screen, not only in the store
    assert view.table.rowCount() == 1
    assert view.table.item(0, 0).text() == "ITA 302/ASR/2026"
    assert view.table.item(0, 6).text() == "Open"
    assert handlers.changes == 1


def test_add_case_refuses_a_blank_number_or_year(qapp, monkeypatch):
    from ui.litigation import itat_view

    warnings = []
    monkeypatch.setattr(itat_view, "ITATCaseDialog", _StubDialog)
    monkeypatch.setattr(itat_view.QMessageBox, "warning",
                        lambda *a, **k: warnings.append(a))

    for payload in (
        {"bench": "209", "bench_label": "Amritsar", "appeal_type": "ITA",
         "appeal_type_label": "Income Tax Appeal", "appeal_number_raw": "",
         "year": "2026", "client_name": "", "notes": ""},
        {"bench": "209", "bench_label": "Amritsar", "appeal_type": "ITA",
         "appeal_type_label": "Income Tax Appeal", "appeal_number_raw": "302",
         "year": "", "client_name": "", "notes": ""},
    ):
        _StubDialog.payload = payload
        view, store, _handlers = _view(qapp)
        view.add_case()
        assert store.rows == []
        assert view.table.rowCount() == 0
    assert len(warnings) == 2
