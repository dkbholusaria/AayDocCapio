"""ui/litigation/gstat_view.py — GSTAT cases tab for Litigation hub.

Mirrors the ITAT tab. The portal automation module
(``automation.gstat_case_status``) is imported lazily inside the fetch
worker only, so app startup stays safe while that module is still being
built.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QDialog, QFormLayout,
    QLineEdit, QComboBox, QTextEdit, QMessageBox, QDialogButtonBox,
)
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QColor

from ui._theme import _t
from ui.table_sort import HeaderSorter, text_key
from ui.helpers import _lbl, _btn
from core.litigation.model import case_uid


def _litigation_date(value) -> str:
    """Normalise a hearing / fetch date to ``DD-Mon-YYYY`` for sorting.

    The portal sends ``14-Dec-2026``; the scheduler stamps
    ``DD-Mon-YYYY HH:MM``. Anything else is returned as-is and sorts last
    when it cannot be read as a date.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    for fmt in ("%d-%b-%Y", "%d-%b-%Y %H:%M", "%d %b %Y", "%d/%m/%Y",
                "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:len(fmt) + 4].strip(), fmt).strftime(
                "%d-%b-%Y")
        except ValueError:
            continue
    return text


def _date_field_key(field):
    """Sort key for a ``DD-Mon-YYYY`` string field on a store row."""
    def key(case):
        text = _litigation_date(case.get(field))
        try:
            return datetime.strptime(text, "%d-%b-%Y").date()
        except ValueError:
            return None
    return key


_COLS = ("Case / Filing No", "Bench", "Type", "Year", "Name", "Court",
         "Status", "State", "Next Hearing", "Last Fetched")


def _row_key(*fields, first_only=False):
    """Case-folded text of the first non-empty field on a store row."""
    def key(case):
        for field in (fields[:1] if first_only else fields):
            value = case.get(field)
            if str(value or "").strip():
                return text_key(value)
        return ""
    return key


def _date_field_key(field):
    """Sort key for a ``DD-Mon-YYYY`` string field on a store row."""
    def key(case):
        text = _litigation_date(case.get(field))
        try:
            return datetime.strptime(text, "%d-%b-%Y").date()
        except ValueError:
            return None
    return key


def _state_key(store, uid_case, closed_label="Closed", open_label="Open"):
    """Open/Closed column, read from the store's per-case flag."""
    def key(case):
        closed = store.case_closed(uid_case(case))
        return 1 if closed else 0
    return key


_SORT_KEYS = {
    0: _row_key("filing_no", "search_value"),
    1: _row_key("bench_label", "bench"),
    2: _row_key("case_type_label", "case_type"),
    3: _row_key("year"),
    4: _row_key("name", "client_name"),
    5: _row_key("court"),
    6: _row_key("case_status", "status"),
    7: None,      # bound to the store in _build
    8: _date_field_key("next_hearing"),
    9: _date_field_key("last_fetched"),
}


# Fallback search-dialog options if automation.gstat_case_status is not
# importable; the dialog prefers that module's LOCATION_OPTIONS /
# CASE_TYPE_OPTIONS / SEARCH_TYPE_OPTIONS (real portal values) when present.
_FALLBACK_BENCHES = [
    ("Delhi", "7"),
    ("Ahmedabad", "8"),
    ("Bengaluru", "17"),
    ("Chennai", "32"),
    ("Hyderabad", "36"),
    ("Jaipur", "30"),
    ("Kolkata", "43"),
    ("Lucknow", "37"),
    ("Mumbai", "21"),
    ("Prayagraj", "41"),
]
_FALLBACK_CASE_TYPES = [
    ("Appeal", "1"),
    ("Rectification of Mistake", "2"),
    ("Condonation of Delay", "3"),
    ("Miscellaneous Application", "8"),
]
_FALLBACK_SEARCH_TYPES = [
    ("Filing No", "1"),
    ("Case Number", "3"),
]


def _now_label() -> str:
    return datetime.now().strftime("%d-%b-%Y %H:%M")


def _portal_options():
    """(bench, case-type, search-type) options for the search dialog.

    Never called at app startup — only when the user opens the dialog.
    Falls back to the local constants above if the automation module is
    not available yet or its option lists are in an unexpected shape.
    """
    try:
        from automation.gstat_case_status import (  # noqa: PLC0415
            LOCATION_OPTIONS, CASE_TYPE_OPTIONS, SEARCH_TYPE_OPTIONS,
        )
    except Exception:
        return _FALLBACK_BENCHES, _FALLBACK_CASE_TYPES, _FALLBACK_SEARCH_TYPES

    def _norm(opts, fallback):
        if not isinstance(opts, list) or not opts:
            return fallback
        out = []
        for opt in opts:
            if isinstance(opt, (tuple, list)) and len(opt) == 2:
                out.append((str(opt[0]), str(opt[1])))
            else:
                out.append((str(opt), str(opt)))
        return out or fallback

    return (_norm(LOCATION_OPTIONS, _FALLBACK_BENCHES),
            _norm(CASE_TYPE_OPTIONS, _FALLBACK_CASE_TYPES),
            _norm(SEARCH_TYPE_OPTIONS, _FALLBACK_SEARCH_TYPES))


class _FetchWorker(QObject):
    finished = pyqtSignal(dict)
    log = pyqtSignal(str)

    def __init__(self, params):
        super().__init__()
        self.params = params

    def run(self):
        # Lazy import: the automation module may not exist yet, and it must
        # never be loaded at app startup.
        try:
            from automation.gstat_case_status import fetch_gstat_case_status
        except Exception as e:
            self.finished.emit(
                {"ok": False, "reason": f"unavailable:{e.__class__.__name__}:{e}",
                 "rows": []})
            return
        try:
            res = asyncio.run(fetch_gstat_case_status(**self.params,
                                                      log=self.log.emit))
        except TypeError:
            # Retry once in case the worker signature has no ``log``.
            try:
                res = asyncio.run(fetch_gstat_case_status(**self.params))
            except Exception as e:
                res = {"ok": False,
                       "reason": f"error:{e.__class__.__name__}:{e}", "rows": []}
        except Exception as e:
            res = {"ok": False, "reason": f"error:{e.__class__.__name__}:{e}",
                   "rows": []}
        self.finished.emit(res)


class GSTATCaseDialog(QDialog):
    def __init__(self, parent=None, case=None):
        super().__init__(parent)
        self.setWindowTitle("Add GSTAT Case" if case is None else "Edit GSTAT Case")
        self.setMinimumWidth(520)
        t = _t()
        self.setStyleSheet(f"QDialog {{ background:{t.bg_panel}; color:{t.text_primary}; }}")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        benches, case_types, search_types = _portal_options()

        self.bench = QComboBox()
        for label, value in benches:
            self.bench.addItem(label, value)
        self.case_type = QComboBox()
        for label, value in case_types:
            self.case_type.addItem(label, value)
        self.search_type = QComboBox()
        for label, value in search_types:
            self.search_type.addItem(label, value)
        self.search_value = QLineEdit()
        self.search_value.setPlaceholderText("e.g. filing / case number")
        self.year = QLineEdit()
        self.year.setPlaceholderText("e.g. 2026")
        self.client_name = QLineEdit()
        self.client_name.setPlaceholderText("Optional client/name label")
        self.notes = QTextEdit()
        self.notes.setMaximumHeight(80)

        form.addRow("Bench *", self.bench)
        form.addRow("Case Type *", self.case_type)
        form.addRow("Search Type *", self.search_type)
        form.addRow("Search Value *", self.search_value)
        form.addRow("Year *", self.year)
        form.addRow("Client Name", self.client_name)
        form.addRow("Notes", self.notes)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        if case:
            self._load(case)

    def _select(self, combo, value):
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                break

    def _load(self, case):
        self._select(self.bench, str(case.get("bench") or ""))
        self._select(self.case_type, str(case.get("case_type") or ""))
        self._select(self.search_type, str(case.get("search_type") or ""))
        self.search_value.setText(str(case.get("search_value") or ""))
        self.year.setText(str(case.get("year") or ""))
        self.client_name.setText(str(case.get("client_name") or ""))
        self.notes.setPlainText(str(case.get("notes") or ""))

    def value(self) -> dict:
        return {
            "bench": self.bench.currentData(),
            "bench_label": self.bench.currentText(),
            "case_type": self.case_type.currentData(),
            "case_type_label": self.case_type.currentText(),
            "search_type": self.search_type.currentData(),
            "search_type_label": self.search_type.currentText(),
            "search_value": self.search_value.text().strip(),
            "year": self.year.text().strip(),
            "client_name": self.client_name.text().strip(),
            "notes": self.notes.toPlainText().strip(),
        }


class GSTATCasesView(QWidget):
    def __init__(self, store, handlers, parent=None):
        super().__init__(parent)
        self._store = store
        self._h = handlers
        self._rows = []
        self._worker_thread = None
        self._worker = None
        self._build()
        self.reload()

    def _build(self):
        t = _t()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 16)
        outer.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.addWidget(_lbl("GSTAT Cases", 14, bold=True))
        hdr.addStretch(1)
        self.btn_add = _btn("Add GSTAT Case", "primary", height=32)
        self.btn_add.clicked.connect(self.add_case)
        hdr.addWidget(self.btn_add)
        self.btn_fetch = _btn("Fetch / Refresh", "secondary", height=32)
        self.btn_fetch.clicked.connect(self.fetch_selected)
        hdr.addWidget(self.btn_fetch)
        self.btn_edit = _btn("Edit", "secondary", height=32)
        self.btn_edit.clicked.connect(self.edit_selected)
        hdr.addWidget(self.btn_edit)
        self.btn_delete = _btn("Remove", "secondary", height=32)
        self.btn_delete.clicked.connect(self.remove_selected)
        hdr.addWidget(self.btn_delete)
        self.btn_state = _btn("Close Case", "secondary", height=32)
        self.btn_state.clicked.connect(self.toggle_selected_state)
        hdr.addWidget(self.btn_state)
        outer.addLayout(hdr)

        info = _lbl("Add bench, case type, search type and value, then Fetch / Refresh. "
                    "Fetch reads the case name, court, filing number, status and next "
                    "hearing from the GSTAT portal and saves them. Next hearing appears "
                    "in Calendar.", 10, color=t.text_muted)
        info.setWordWrap(True)
        outer.addWidget(info)

        self.table = QTableWidget(0, len(_COLS))
        self.table.setHorizontalHeaderLabels(list(_COLS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet(self._table_qss(t))
        hdrv = self.table.horizontalHeader()
        hdrv.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for i, w in enumerate([180, 160, 110, 60, 240, 140, 120, 80, 120, 140]):
            self.table.setColumnWidth(i, w)
        hdrv.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._sync_state_button)
        # F-47: sortable headers; the store order stays until a header click.
        keys = dict(_SORT_KEYS)
        keys[7] = lambda case: 1 if self._store.case_closed(
            case_uid("gstat", case.get("id"))) else 0
        self._sorter = HeaderSorter(
            self.table, keys, on_change=self._on_sort_changed)
        outer.addWidget(self.table, 1)

        self.status_lbl = _lbl("", 10, color=t.text_muted)
        outer.addWidget(self.status_lbl)

    @staticmethod
    def _table_qss(t):
        return (
            "QTableWidget {"
            f" background:{t.bg_table}; alternate-background-color:{t.bg_table_alt};"
            f" gridline-color:{t.grid}; border:1.5px solid {t.border}; border-radius:8px; outline:0; }}"
            "QHeaderView::section {"
            f" background:{t.bg_header}; color:{t.text_muted}; font-weight:bold; border:none; border-bottom:1px solid {t.border}; padding:6px; }}"
            "QTableWidget::item:selected {"
            f" background:{t.row_selected_bg}; color:{t.row_selected_fg}; }}"
        )

    def reload(self):
        self._rows = self._store.gstat_cases()
        self._render()
        self._sync_state_button()

    def _sort_rows(self, rows):
        """Apply the chosen header sort to the working rows."""
        if not getattr(self, "_sorter", None) or not self._sorter.state.active:
            return list(rows)
        return self._sorter.sort(rows)

    def _on_sort_changed(self, *_):
        self._render()
        self._sync_state_button()

    def _render(self):
        t = _t()
        selected = self._selected_case()
        selected_id = selected.get("id") if selected else None
        self._rows = self._sort_rows(self._rows)
        self.table.setRowCount(len(self._rows))
        for r, case in enumerate(self._rows):
            closed = self._store.case_closed(case_uid("gstat", case["id"]))
            vals = [
                case.get("filing_no") or case.get("search_value") or "",
                case.get("bench_label") or case.get("bench") or "",
                case.get("case_type_label") or case.get("case_type") or "",
                case.get("year") or "",
                case.get("name") or case.get("client_name") or "",
                case.get("court") or "",
                case.get("case_status") or case.get("status") or "",
                "Closed" if closed else "Open",
                case.get("next_hearing") or "",
                case.get("last_fetched") or "",
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                item.setForeground(QColor(t.text_primary))
                if c == 7:
                    item.setForeground(QColor(t.text_muted if closed else t.text_primary))
                if c in (4, 5, 8) and not str(val).strip():
                    item.setText("—")
                    item.setForeground(QColor(t.text_muted))
                self.table.setItem(r, c, item)
        if selected_id is not None:
            for r, case in enumerate(self._rows):
                if case.get("id") == selected_id:
                    self.table.blockSignals(True)
                    self.table.selectRow(r)
                    self.table.blockSignals(False)
                    break
        self.table.resizeRowsToContents()

    def _selected_case(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def _case_row(self, case_id):
        for case in self._rows:
            if case.get("id") == case_id:
                return case
        return None

    def _sync_state_button(self):
        case = self._selected_case()
        if not case:
            self.btn_state.setText("Close Case")
            self.btn_state.setEnabled(False)
            return
        closed = self._store.case_closed(case_uid("gstat", case["id"]))
        self.btn_state.setText("Reopen Case" if closed else "Close Case")
        self.btn_state.setEnabled(True)

    def toggle_selected_state(self):
        case = self._selected_case()
        if not case:
            return
        uid = case_uid("gstat", case["id"])
        closed = self._store.case_closed(uid)
        self._store.set_case_closed(uid, not closed)
        self.status_lbl.setText("Case reopened" if closed else "Case closed")
        self._h.on_changed()
        self.reload()
        self._sync_state_button()

    def add_case(self):
        dlg = GSTATCaseDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.value()
        if not v["search_value"] or not v["year"]:
            QMessageBox.warning(self, "GSTAT", "Search value and year are required.")
            return
        case = {
            "id": f"gstat_{uuid.uuid4().hex[:10]}",
            "bench": v["bench"], "bench_label": v["bench_label"],
            "case_type": v["case_type"], "case_type_label": v["case_type_label"],
            "search_type": v["search_type"], "search_type_label": v["search_type_label"],
            "search_value": v["search_value"],
            "year": v["year"],
            "client_name": v["client_name"],
            "notes": v["notes"],
            "name": "", "court": "", "filing_no": "",
            "case_status": "Not fetched",
            "next_hearing": "",
            "last_fetched": "",
        }
        self._store.add_gstat_case(case)
        self.status_lbl.setText(f"Added {v['search_value']}. Click Fetch / Refresh to pull status.")
        self._h.on_changed()
        self.reload()

    def edit_selected(self):
        case = self._selected_case()
        if not case:
            return
        dlg = GSTATCaseDialog(self, case=case)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.value()
        if not v["search_value"] or not v["year"]:
            QMessageBox.warning(self, "GSTAT", "Search value and year are required.")
            return
        self._store.update_gstat_case(case["id"], **v)
        self._h.on_changed(); self.reload()

    def remove_selected(self):
        case = self._selected_case()
        if not case:
            return
        if QMessageBox.question(self, "Remove GSTAT case",
                                f"Remove {case.get('filing_no') or case.get('search_value', 'case')}?") \
                != QMessageBox.StandardButton.Yes:
            return
        self._store.delete_gstat_case(case["id"])
        self._h.on_changed(); self.reload()

    def fetch_selected(self):
        case = self._selected_case()
        if not case:
            QMessageBox.information(self, "GSTAT", "Select a case to fetch.")
            return
        if self._worker_thread and self._worker_thread.is_alive():
            QMessageBox.information(self, "GSTAT", "A fetch is already running.")
            return
        params = dict(
            bench=case.get("bench") or "",
            case_type=case.get("case_type") or "appeal",
            year=case.get("year") or "",
            search_type=case.get("search_type") or "filing_no",
            search_value=case.get("search_value") or "",
        )
        self.status_lbl.setText(f"Fetching {case.get('filing_no') or case.get('search_value', '')}...")
        self.btn_fetch.setEnabled(False)
        self._worker = _FetchWorker(params)
        self._worker_thread = threading.Thread(target=self._worker.run, daemon=True)
        self._worker.log.connect(lambda m: self.status_lbl.setText(m))
        self._worker.finished.connect(lambda res: self._on_fetch_done(case["id"], res))
        self._worker_thread.start()

    def _on_fetch_done(self, case_id, res):
        self.btn_fetch.setEnabled(True)
        if not res.get("ok"):
            self.status_lbl.setText(f"Fetch failed: {res.get('reason')}")
            QMessageBox.warning(self, "GSTAT fetch failed", str(res.get("reason")))
            return
        rows = res.get("rows") or []
        if not rows:
            self._store.update_gstat_case(case_id, case_status="No record found",
                                          next_hearing="", last_fetched=_now_label())
            self.status_lbl.setText("No record found.")
            self._h.on_changed(); self.reload(); return
        row = rows[0] if isinstance(rows[0], dict) else {}
        name = str(row.get("name") or row.get("parties") or "").strip()
        court = str(row.get("court") or "").strip()
        status = str(row.get("case_status") or row.get("status") or "").strip()
        filing_no = str(row.get("filing_no") or row.get("filing_number") or "").strip()
        nh = str(row.get("next_hearing") or "").strip()
        previous = (self._case_row(case_id) or {}).get("next_hearing") or ""
        self._store.record_hearing_change(case_uid("gstat", case_id), previous, nh)
        self._store.update_gstat_case(
            case_id,
            name=name,
            court=court,
            case_status=status,
            filing_no=filing_no,
            next_hearing=nh,
            last_fetched=_now_label(),
            last_fetch_result={"reason": res.get("reason"), "row": row},
        )
        self.status_lbl.setText(f"Fetched. Next hearing: {nh or '(blank)'}")
        self._h.on_changed(); self.reload()

    def repaint_theme(self, t):
        self.table.setStyleSheet(self._table_qss(t))
        self.status_lbl.setStyleSheet(f"color:{t.text_muted}; font-size:10px;")
