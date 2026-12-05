"""GST ▸ Reconciliation Reports (F-137).

A client and financial year picker, a report template list driven by the
registry, a month-by-month coverage strip, the built report in tabs, and an
Export to Excel action. Nothing here knows which report it is showing: the
builder returns ``ReportResult`` and this page renders it.
"""

from __future__ import annotations

import os
from datetime import date

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.gst_reports import ReportContext, get_report, reports
from core.gst_reports.model import state_label
from core.gst_reports.workbook import save_report_workbook
from core.gst_returns.helpers import financial_year_choices
from core.gst_returns.model import Period
from core.gst_returns.query import client_folder
from ui._theme import _t
from ui.eproc_ui_kit import _muted, _panel
from ui.helpers import _btn, _lbl
from ui.gst_returns import _client_label, _download_root, _DownloadWorker

_STATE_TONE = {
    "ok": "success",
    "no_data": "muted",
    "missing": "error",
    "partial": "warning",
    "failed": "warning",
}


def _current_fy(today: date | None = None) -> str:
    today = today or date.today()
    start = today.year if today.month >= 4 else today.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


class GstReconciliationPage(QWidget):
    """The reconciliation workspace: build one report for one client and FY."""

    def __init__(self, vault, assessees_provider, log_callback=None, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._assessees_provider = assessees_provider
        self._log = log_callback or (lambda _msg: None)
        self._worker = None
        self._result = None
        self._coverage_cells = []
        self._build()
        self.refresh()

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(11)

        outer.addWidget(_lbl("Reconciliation Reports", 15, bold=True))
        outer.addWidget(_muted(
            "Compare the returns already saved for a client. Nothing is sent "
            "anywhere; the report is built from the JSON in the client folder.", 11))

        filters = QFrame()
        filters.setStyleSheet(
            f"QFrame {{ background:{_t().bg_table_alt}; border:1px solid {_t().border};"
            f" border-radius:8px; }}")
        fv = QHBoxLayout(filters)
        fv.setContentsMargins(12, 10, 12, 10)
        fv.setSpacing(10)
        fv.addWidget(_lbl("Client", 10, bold=True))
        self._client_combo = QComboBox()
        self._client_combo.setMinimumWidth(230)
        self._client_combo.currentIndexChanged.connect(self._on_client_changed)
        fv.addWidget(self._client_combo)
        fv.addWidget(_lbl("Financial year", 10, bold=True))
        self._fy_combo = QComboBox()
        self._fy_combo.setMinimumWidth(110)
        self._fy_combo.currentIndexChanged.connect(self._on_fy_changed)
        fv.addWidget(self._fy_combo)
        fv.addWidget(_lbl("Period", 10, bold=True))
        self._period_combo = QComboBox()
        self._period_combo.setMinimumWidth(170)
        self._period_combo.currentIndexChanged.connect(self._rebuild)
        fv.addWidget(self._period_combo)
        fv.addWidget(_lbl("Report", 10, bold=True))
        self._report_combo = QComboBox()
        self._report_combo.setMinimumWidth(320)
        for spec in reports():
            self._report_combo.addItem(spec.title, spec.code)
        self._report_combo.currentIndexChanged.connect(self._rebuild)
        fv.addWidget(self._report_combo)
        fv.addStretch(1)
        build = _btn("Build Report", "primary", height=34)
        build.clicked.connect(self._rebuild)
        fv.addWidget(build)
        refresh = _btn("Refresh", "outline", height=34)
        refresh.clicked.connect(self.refresh)
        fv.addWidget(refresh)
        outer.addWidget(filters)

        self._subtitle = _muted("", 10)
        outer.addWidget(self._subtitle)

        self._coverage_box, coverage_layout = _panel("GstReportCoverage")
        head = QHBoxLayout()
        head.addWidget(_lbl("Coverage", 10, bold=True))
        self._coverage_badge = _muted("", 10)
        head.addWidget(self._coverage_badge)
        head.addStretch(1)
        self._gap_btn = _btn("Download missing and build", "primary", height=32)
        self._gap_btn.clicked.connect(self._download_missing)
        self._gap_btn.setVisible(False)
        head.addWidget(self._gap_btn)
        coverage_layout.addLayout(head)
        self._coverage_host = QWidget()
        self._coverage_grid = QGridLayout(self._coverage_host)
        self._coverage_grid.setContentsMargins(0, 0, 0, 0)
        self._coverage_grid.setHorizontalSpacing(4)
        coverage_layout.addWidget(self._coverage_host)
        outer.addWidget(self._coverage_box)

        self._kpi_host = QWidget()
        self._kpi_layout = QHBoxLayout(self._kpi_host)
        self._kpi_layout.setContentsMargins(0, 0, 0, 0)
        self._kpi_layout.setSpacing(9)
        outer.addWidget(self._kpi_host)

        self._tabs = QTabWidget()
        outer.addWidget(self._tabs, 1)

        actions = QHBoxLayout()
        self._export_btn = _btn("Export to Excel", "primary", height=34)
        self._export_btn.clicked.connect(self._export)
        self._export_btn.setEnabled(False)
        actions.addWidget(self._export_btn)
        open_folder = _btn("Open Reports Folder", "outline", height=34)
        open_folder.clicked.connect(self._open_reports_folder)
        actions.addWidget(open_folder)
        actions.addStretch(1)
        outer.addLayout(actions)

        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setVisible(False)
        self._progress.setFixedHeight(6)
        self._progress.setTextVisible(False)
        outer.addWidget(self._progress)
        self._status = _muted("", 10)
        outer.addWidget(self._status)

    # ------------------------------------------------------------------
    # Pickers
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._load_clients()
        self._load_years()

    def _load_clients(self) -> None:
        current = self._client_combo.currentData()
        self._client_combo.blockSignals(True)
        self._client_combo.clear()
        for client in self._assessees_provider() or []:
            if not (client.get("gst_username") and client.get("gst_password")):
                continue
            self._client_combo.addItem(_client_label(client), client)
        self._client_combo.blockSignals(False)
        if current is not None:
            for index in range(self._client_combo.count()):
                item = self._client_combo.itemData(index) or {}
                if item.get("id") == current.get("id"):
                    self._client_combo.setCurrentIndex(index)
                    break

    def _load_years(self) -> None:
        current = self._fy_combo.currentText()
        self._fy_combo.blockSignals(True)
        self._fy_combo.clear()
        for fy in financial_year_choices(date.today().year, 2017):
            self._fy_combo.addItem(fy)
        self._fy_combo.blockSignals(False)
        index = self._fy_combo.findText(current) if current else -1
        self._fy_combo.blockSignals(True)
        self._fy_combo.setCurrentIndex(index if index >= 0 else 0)
        self._fy_combo.blockSignals(False)
        self._on_fy_changed()

    def _on_fy_changed(self) -> None:
        from core.gst_returns.model import iter_periods
        fy = self._fy_combo.currentText() or _current_fy()
        current = self._period_combo.currentData()
        self._period_combo.blockSignals(True)
        self._period_combo.clear()
        self._period_combo.addItem("Full year (all months)", "full")
        try:
            for period in iter_periods([fy], kind="month"):
                self._period_combo.addItem(period.label, period.key)
        except ValueError:
            pass
        self._period_combo.blockSignals(False)
        index = self._period_combo.findData(current) if current else -1
        self._period_combo.blockSignals(True)
        self._period_combo.setCurrentIndex(index if index >= 0 else 0)
        self._period_combo.blockSignals(False)
        self._rebuild()

    def _months(self) -> list[str] | None:
        choice = self._period_combo.currentData()
        if not choice or choice == "full":
            return None
        return [choice]

    def _client(self) -> dict | None:
        return self._client_combo.currentData()

    def _client_dir(self) -> str:
        client = self._client()
        if not client:
            return ""
        return client_folder(_download_root(self._vault), client)

    def _gstin(self, client: dict | None = None) -> str:
        client = client or self._client() or {}
        return str(client.get("gstin") or client.get("gst_username") or "")

    def _spec(self):
        return get_report(str(self._report_combo.currentData() or "THREE_WAY"))

    def _on_client_changed(self) -> None:
        self._rebuild()

    # ------------------------------------------------------------------
    # Build the report
    # ------------------------------------------------------------------
    def _rebuild(self) -> None:
        client = self._client()
        client_dir = self._client_dir()
        self._tabs.clear()
        self._kpi_host.setVisible(False)
        self._export_btn.setEnabled(False)
        self._result = None
        if client is None or not client_dir:
            self._clear_coverage()
            self._subtitle.setText(
                "No GST-enabled client yet. Add a GST username and password "
                "under Clients, then come back.")
            self._status.setText("")
            return
        spec = self._spec()
        fy = self._fy_combo.currentText() or _current_fy()
        try:
            context = ReportContext(client_dir, self._gstin(client), fy,
                                    months=self._months(),
                                    client_name=str(client.get("name") or ""))
            result = spec.build(context)
        except Exception as exc:                      # never kill the app for a bad file
            self._clear_coverage()
            self._status.setText(f"Could not build the report: {exc}")
            self._log(f"[GST] Reconciliation build failed: {exc}")
            return
        self._result = result
        self._render_coverage(result)
        self._render_kpis(result)
        self._render_tabs(result)
        self._export_btn.setEnabled(True)
        self._subtitle.setText(f"{spec.title} · {result.subtitle}")
        self._status.setText("")

    def _clear_coverage(self) -> None:
        while self._coverage_grid.count():
            item = self._coverage_grid.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._coverage_badge.setText("")
        self._gap_btn.setVisible(False)
        self._coverage_cells = []

    def _render_coverage(self, result) -> None:
        self._clear_coverage()
        self._coverage_cells = list(result.coverage)
        for column, cell in enumerate(result.coverage):
            chip = QLabel(f"<b>{cell.label}</b><br>{state_label(cell.state)}")
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            palette = {
                "success": (_t().success_bg, _t().success),
                "warning": (_t().warning_bg, _t().warning),
                "error": (_t().error_bg, _t().error),
                "muted": (_t().bg_table_alt, _t().text_muted),
            }[_STATE_TONE.get(cell.state, "muted")]
            chip.setStyleSheet(
                f"QLabel {{ background:{palette[0]}; color:{palette[1]};"
                f" border:1px solid {_t().border}; border-radius:6px;"
                f" padding:4px 2px; font-size:10px; }}")
            chip.setToolTip(cell.detail or state_label(cell.state))
            self._coverage_grid.addWidget(chip, 0, column)
        gaps = result.gaps
        if gaps:
            self._coverage_badge.setText(
                f"{len(gaps)} month(s) not included: "
                + ", ".join(cell.label for cell in gaps))
            self._coverage_badge.setStyleSheet(
                f"color:{_t().error}; font-size:10px;")
            self._gap_btn.setVisible(True)
            self._gap_btn.setText(f"Download {len(gaps)} missing and build")
        else:
            self._coverage_badge.setText("All months included")
            self._coverage_badge.setStyleSheet(
                f"color:{_t().success}; font-size:10px;")
            self._gap_btn.setVisible(False)

    def _render_kpis(self, result) -> None:
        while self._kpi_layout.count():
            item = self._kpi_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        for kpi in result.kpis:
            frame = QFrame()
            frame.setStyleSheet(
                f"QFrame {{ background:{_t().bg_panel}; border:1px solid {_t().border};"
                f" border-radius:9px; }}")
            box = QVBoxLayout(frame)
            box.setContentsMargins(10, 8, 10, 8)
            box.setSpacing(1)
            box.addWidget(_muted(kpi.label.upper(), 9))
            colour = {"bad": _t().error, "warn": _t().warning,
                      "good": _t().success}.get(kpi.tone, _t().text_primary)
            value = _lbl(kpi.value, 17, bold=True, color=colour)
            box.addWidget(value)
            if kpi.note:
                box.addWidget(_muted(kpi.note, 9))
            self._kpi_layout.addWidget(frame)
        self._kpi_host.setVisible(bool(result.kpis))

    def _render_tabs(self, result) -> None:
        for table in result.sections:
            self._tabs.addTab(self._table_tab(table), table.name)
        findings = _findings_table(result.findings)
        self._tabs.addTab(self._table_tab(findings), "Findings")

    def _table_tab(self, table) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 6, 0, 0)
        headers = list(table.headers or [])
        if not headers and table.rows:
            headers = list(table.rows[0])
        grid = QTableWidget()
        grid.setColumnCount(len(headers))
        grid.setHorizontalHeaderLabels(headers)
        grid.setRowCount(min(len(table.rows), 2000))
        grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        grid.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        grid.verticalHeader().setVisible(False)
        header = grid.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        tones = {"Check": _t().error, "Note": _t().warning, "OK": _t().success}
        for row_index, row in enumerate(table.rows[:2000]):
            is_total = str(row.get(headers[0], "")).lower().startswith("total") if headers else False
            for col, header in enumerate(headers):
                value = row.get(header, "")
                cell = QTableWidgetItem(str(value))
                if is_total:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                    cell.setBackground(QColor(_t().bg_table_alt))
                if header == "State" and str(value) in tones:
                    cell.setForeground(QColor(tones[str(value)]))
                grid.setItem(row_index, col, cell)
        layout.addWidget(grid, 1)
        if len(table.rows) > 2000:
            layout.addWidget(_muted(
                f"Showing the first 2,000 of {len(table.rows)} rows. "
                f"Export to Excel for the full table.", 9))
        return holder

    # ------------------------------------------------------------------
    # Gap fill
    # ------------------------------------------------------------------
    def _running(self) -> bool:
        return bool(self._worker and self._worker.isRunning())

    def _download_missing(self) -> None:
        if self._result is None or self._running():
            return
        client = self._client()
        if client is None:
            return
        pairs = []
        for cell in self._result.gaps:
            for code, state in cell.per_report.items():
                if state in {"missing", "partial", "failed"}:
                    pairs.append((code, cell.period_key))
        if not pairs:
            QMessageBox.information(self, "Nothing Missing",
                                    "Every month this report needs is already saved.")
            return
        codes = sorted({code for code, _period in pairs})
        periods = sorted({period for _code, period in pairs})
        self._worker = _DownloadWorker(
            client, self._client_dir(), codes, periods,
            full_year=False, fy=self._fy_combo.currentText() or _current_fy(),
            parent=self)
        self._worker.progress.connect(self._on_progress)
        self._worker.completed.connect(self._on_downloaded)
        self._worker.failed.connect(self._on_download_failed)
        self._set_busy(True)
        missing = ", ".join(sorted({Period.parse(key, kind="month").label
                                    for key in periods if _is_month(key)}))
        self._status.setText(
            f"Downloading {len(codes)} report(s) for {missing}…")
        self._worker.start()

    def _on_progress(self, message: str) -> None:
        self._status.setText(message)
        self._log(message)

    def _on_downloaded(self, results: list) -> None:
        self._set_busy(False)
        saved = sum(1 for item in results if item.get("status") == "ok")
        self._status.setText(
            f"Download finished — {saved} report(s) saved. Rebuilding…")
        self._rebuild()

    def _on_download_failed(self, message: str) -> None:
        self._set_busy(False)
        self._status.setText(f"Download failed: {message}")
        self._log(f"[GST] Reconciliation gap fill failed: {message}")
        QMessageBox.warning(self, "GST Reconciliation", message)

    def _set_busy(self, busy: bool) -> None:
        self._progress.setVisible(busy)
        self._gap_btn.setEnabled(not busy)
        self._client_combo.setEnabled(not busy)
        self._fy_combo.setEnabled(not busy)
        self._period_combo.setEnabled(not busy)
        self._report_combo.setEnabled(not busy)

    def shutdown(self, timeout_ms: int = 15000) -> None:
        """Stop the download thread before Qt destroys this widget."""
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            worker.stop()
            if not worker.wait(timeout_ms):
                worker.terminate()
                worker.wait(2000)
        self._worker = None

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Export / open
    # ------------------------------------------------------------------
    def _export(self) -> None:
        if self._result is None:
            return
        try:
            path = save_report_workbook(
                self._client_dir(), self._result,
                client=str((self._client() or {}).get("name") or ""),
                gstin=self._gstin(), fy=self._fy_combo.currentText())
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))
            self._log(f"[GST] Reconciliation export failed: {exc}")
            return
        self._status.setText(f"Excel saved to {path}")
        self._log(f"[GST] Reconciliation report saved: {path}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_reports_folder(self) -> None:
        folder = os.path.join(self._client_dir(), "GST-Reports",
                              self._fy_combo.currentText())
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


def _findings_table(findings):
    from core.gst_returns.model import ReportTable
    tone_word = {"error": "Check", "warning": "Note", "success": "OK",
                 "info": "Info"}
    rows = [{"Severity": tone_word.get(finding.tone, "Info"),
             "Month": finding.period_key or "—",
             "Finding": finding.text} for finding in findings]
    return ReportTable(name="Findings", headers=["Severity", "Month", "Finding"],
                       rows=rows)


def _is_month(period_key: str) -> bool:
    try:
        Period.parse(period_key, kind="month")
        return True
    except ValueError:
        return False
