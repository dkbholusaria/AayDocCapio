"""ui/litigation/itat_view.py — ITAT cases tab for Litigation hub."""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import date, datetime

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QDialog, QFormLayout,
    QLineEdit, QComboBox, QTextEdit, QMessageBox, QFrame, QDialogButtonBox,
)
from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtGui import QColor

from ui._theme import _t
from ui.table_sort import HeaderSorter, text_key
from ui.helpers import _lbl, _btn
from core.litigation.model import case_uid
from automation.itat_case_status import BENCH_OPTIONS, TYPE_OPTIONS, fetch_itat_case_status

_COLS = ("Appeal No", "Bench", "Type", "Year", "Parties", "Status", "State", "Next Hearing", "Last Fetched")


def _row_key(*fields):
    def key(case):
        for field in fields:
            value = case.get(field)
            if str(value or "").strip():
                return text_key(value)
        return ""
    return key


def _date_field_key(field):
    def key(case):
        text = str(case.get(field) or "").strip()
        for fmt in ("%d-%b-%Y", "%d-%b-%Y %H:%M", "%d %b %Y", "%d/%m/%Y",
                    "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text[:len(fmt) + 4].strip(), fmt).date()
            except ValueError:
                continue
        return None
    return key


_SORT_KEYS = {
    0: _row_key("appeal_number", "appeal_number_raw"),
    1: _row_key("bench_label", "bench"),
    2: _row_key("appeal_type_label", "appeal_type"),
    3: _row_key("year"),
    4: _row_key("parties_raw", "parties", "client_name"),
    5: _row_key("case_status", "status"),
    6: None,      # bound to the store in _build
    7: _date_field_key("next_hearing"),
    8: _date_field_key("last_fetched"),
}



def _now_label() -> str:
    return datetime.now().strftime("%d-%b-%Y %H:%M")


class _FetchWorker(QObject):
    finished = pyqtSignal(dict)
    log = pyqtSignal(str)

    def __init__(self, params):
        super().__init__()
        self.params = params

    def run(self):
        try:
            res = asyncio.run(fetch_itat_case_status(**self.params, log=self.log.emit))
        except Exception as e:
            res = {"ok": False, "reason": f"error:{e.__class__.__name__}:{e}", "rows": []}
        self.finished.emit(res)


class ITATCaseDialog(QDialog):
    def __init__(self, parent=None, case=None):
        super().__init__(parent)
        self.setWindowTitle("Add ITAT Case" if case is None else "Edit ITAT Case")
        self.setMinimumWidth(520)
        t = _t()
        self.setStyleSheet(f"QDialog {{ background:{t.bg_panel}; color:{t.text_primary}; }}")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.bench = QComboBox()
        for label, value in BENCH_OPTIONS:
            self.bench.addItem(label, value)
        self.appeal_type = QComboBox()
        for label, value in TYPE_OPTIONS:
            self.appeal_type.addItem(label, value)
        self.appeal_number = QLineEdit()
        self.appeal_number.setPlaceholderText("e.g. 302")
        self.year = QLineEdit()
        self.year.setPlaceholderText("e.g. 2026")
        self.client_name = QLineEdit()
        self.client_name.setPlaceholderText("Optional client/name label")
        self.notes = QTextEdit()
        self.notes.setMaximumHeight(80)

        form.addRow("Bench *", self.bench)
        form.addRow("Appeal Type *", self.appeal_type)
        form.addRow("Appeal Number *", self.appeal_number)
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

    def _load(self, case):
        bench = str(case.get("bench") or "")
        typ = str(case.get("appeal_type") or "")
        for i in range(self.bench.count()):
            if self.bench.itemData(i) == bench:
                self.bench.setCurrentIndex(i); break
        for i in range(self.appeal_type.count()):
            if self.appeal_type.itemData(i) == typ:
                self.appeal_type.setCurrentIndex(i); break
        self.appeal_number.setText(str(case.get("appeal_number_raw") or case.get("appeal_number") or ""))
        self.year.setText(str(case.get("year") or ""))
        self.client_name.setText(str(case.get("client_name") or ""))
        self.notes.setPlainText(str(case.get("notes") or ""))

    def value(self) -> dict:
        return {
            "bench": self.bench.currentData(),
            "bench_label": self.bench.currentText(),
            "appeal_type": self.appeal_type.currentData(),
            "appeal_type_label": self.appeal_type.currentText(),
            "appeal_number_raw": self.appeal_number.text().strip(),
            "year": self.year.text().strip(),
            "client_name": self.client_name.text().strip(),
            "notes": self.notes.toPlainText().strip(),
        }


class ITATCasesView(QWidget):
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
        hdr.addWidget(_lbl("ITAT Cases", 14, bold=True))
        hdr.addStretch(1)
        self.btn_add = _btn("Add ITAT Case", "primary", height=32)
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

        info = _lbl("Add bench, appeal type, case number and year. Fetch solves audio captcha (AJAX pre-verified), reads case status/next hearing, and saves available case details. Next hearing appears in Calendar.", 10, color=t.text_muted)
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
        for i, w in enumerate([170, 110, 140, 70, 280, 120, 80, 120, 140]):
            self.table.setColumnWidth(i, w)
        hdrv.setStretchLastSection(True)
        # F-47: sortable headers; the store order stays until a header click.
        keys = dict(_SORT_KEYS)
        keys[6] = lambda case: 1 if self._store.case_closed(
            case_uid("itat", case.get("id"))) else 0
        self._sorter = HeaderSorter(
            self.table, keys, on_change=self._on_sort_changed)
        self.table.itemSelectionChanged.connect(self._sync_state_button)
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
        self._rows = self._store.itat_cases()
        self._render()
        self._sync_state_button()

    def _on_sort_changed(self, *_):
        self._render()
        self._sync_state_button()

    def _render(self):
        t = _t()
        selected = self._selected_case()
        selected_id = selected.get("id") if selected else None
        if self._sorter.state.active:
            self._rows = self._sorter.sort(self._rows)
        self.table.setRowCount(len(self._rows))
        for r, case in enumerate(self._rows):
            closed = self._store.case_closed(case_uid("itat", case["id"]))
            vals = [
                case.get("appeal_number") or case.get("appeal_number_raw") or "",
                case.get("bench_label") or case.get("bench") or "",
                case.get("appeal_type_label") or case.get("appeal_type") or "",
                case.get("year") or "",
                case.get("parties_raw") or case.get("parties") or case.get("client_name") or "",
                case.get("case_status") or case.get("status") or "",
                "Closed" if closed else "Open",
                case.get("next_hearing") or case.get("date_of_next_hearing") or "",
                case.get("last_fetched") or "",
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                item.setForeground(QColor(t.text_primary))
                if c == 6:
                    item.setForeground(QColor(t.text_muted if closed else t.text_primary))
                if c == 7 and not str(val).strip():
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
        closed = self._store.case_closed(case_uid("itat", case["id"]))
        self.btn_state.setText("Reopen Case" if closed else "Close Case")
        self.btn_state.setEnabled(True)

    def toggle_selected_state(self):
        case = self._selected_case()
        if not case:
            return
        uid = case_uid("itat", case["id"])
        closed = self._store.case_closed(uid)
        self._store.set_case_closed(uid, not closed)
        self.status_lbl.setText("Case reopened" if closed else "Case closed")
        self._h.on_changed()
        self.reload()
        self._sync_state_button()

    def add_case(self):
        dlg = ITATCaseDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.value()
        if not v["appeal_number_raw"] or not v["year"]:
            QMessageBox.warning(self, "ITAT", "Appeal number and year are required.")
            return
        case = {
            "id": f"itat_{uuid.uuid4().hex[:10]}",
            "appeal_number_raw": v["appeal_number_raw"],
            "appeal_number": f"{v['appeal_type']} {v['appeal_number_raw']}/{self._bench_short(v['bench_label'])}/{v['year']}",
            "bench": v["bench"], "bench_label": v["bench_label"],
            "appeal_type": v["appeal_type"], "appeal_type_label": v["appeal_type_label"],
            "year": v["year"],
            "client_name": v["client_name"],
            "notes": v["notes"],
            "case_status": "Not fetched",
            "next_hearing": "",
            "parties_raw": "",
            "last_fetched": "",
        }
        self._store.add_itat_case(case)
        self.status_lbl.setText(f"Added {case['appeal_number']}. Click Fetch / Refresh to pull status.")
        self._h.on_changed()
        self.reload()

    @staticmethod
    def _bench_short(label: str) -> str:
        m = {
            "Amritsar": "ASR", "Delhi": "DEL", "Mumbai": "MUM", "Chandigarh": "CHD",
            "Kolkata": "KOL", "Chennai": "CHE", "Ahmedabad": "AHD", "Bangalore": "BNG",
            "Hyderabad": "HYD", "Jaipur": "JPR", "Lucknow": "LKW", "Pune": "PUN",
        }
        return m.get(label, (label or "")[:3].upper())

    def edit_selected(self):
        case = self._selected_case()
        if not case:
            return
        dlg = ITATCaseDialog(self, case=case)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.value()
        if not v["appeal_number_raw"] or not v["year"]:
            QMessageBox.warning(self, "ITAT", "Appeal number and year are required.")
            return
        self._store.update_itat_case(case["id"], **v,
                                     appeal_number=f"{v['appeal_type']} {v['appeal_number_raw']}/{self._bench_short(v['bench_label'])}/{v['year']}")
        self._h.on_changed(); self.reload()

    def remove_selected(self):
        case = self._selected_case()
        if not case:
            return
        if QMessageBox.question(self, "Remove ITAT case", f"Remove {case.get('appeal_number','case')}?") != QMessageBox.StandardButton.Yes:
            return
        self._store.delete_itat_case(case["id"])
        self._h.on_changed(); self.reload()

    def fetch_selected(self):
        case = self._selected_case()
        if not case:
            QMessageBox.information(self, "ITAT", "Select a case to fetch.")
            return
        if self._worker_thread and self._worker_thread.is_alive():
            QMessageBox.information(self, "ITAT", "A fetch is already running.")
            return
        params = dict(
            bench=case.get("bench") or "209",
            appeal_type=case.get("appeal_type") or "ITA",
            appeal_number=case.get("appeal_number_raw") or case.get("appeal_number") or "",
            year=case.get("year") or "",
            max_attempts=6, pace_ms=4000, wait_ms=3500, wall_limit_s=300, headless=True,
        )
        self.status_lbl.setText(f"Fetching {case.get('appeal_number','')}...")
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
            QMessageBox.warning(self, "ITAT fetch failed", str(res.get("reason")))
            return
        rows = res.get("rows") or []
        if not rows:
            self._store.update_itat_case(case_id, case_status="No record found", next_hearing="", last_fetched=_now_label())
            self.status_lbl.setText("No record found.")
            self._h.on_changed(); self.reload(); return
        row = rows[0]
        parties = row.get("parties") or ""
        nh = (row.get("next_hearing") or "").strip()
        previous = (self._case_row(case_id) or {}).get("next_hearing") or ""
        self._store.record_hearing_change(case_uid("itat", case_id), previous, nh)
        self._store.update_itat_case(
            case_id,
            appeal_number=row.get("appeal_number") or "",
            parties_raw=parties,
            case_status=row.get("case_status") or "",
            next_hearing=nh,
            alpha_bench=row.get("bench") or "",
            details_url=row.get("details_url") or "",
            last_fetched=_now_label(),
            last_fetch_result={"reason": res.get("reason"), "row": row, "dialogs": res.get("dialogs", [])},
        )
        self.status_lbl.setText(f"Fetched. Next hearing: {nh or '(blank)'}")
        self._h.on_changed(); self.reload()

    def repaint_theme(self, t):
        self.table.setStyleSheet(self._table_qss(t))
        self.status_lbl.setStyleSheet(f"color:{t.text_muted}; font-size:10px;")
