"""GST ▸ Returns workspace (F-51).

Client and financial-year pickers, a report list where each report can be
downloaded on its own, and an in-app viewer for the stored JSON/Excel.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, timedelta

from PyQt6.QtCore import QThread, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.gst_returns.helpers import financial_year_choices, record_state
from core.gst_returns.model import Period
from core.gst_returns.query import (
    client_folder,
    find_record,
    has_preview,
    preview_tables,
    records_for,
)
from core.gst_returns.registry import get_report, ledgers, returns
from ui._theme import _t
from ui.eproc_ui_kit import _muted, _panel
from ui.helpers import _btn, _lbl

_MONTHS = ("April", "May", "June", "July", "August", "September",
           "October", "November", "December", "January", "February", "March")


class _Stopped(Exception):
    """Raised inside the download coroutine when the page asks it to stop."""


def _checkpoint(stop) -> None:
    """Cooperative cancellation point: abort the fetch when asked to stop."""
    if stop():
        raise _Stopped()


def _current_fy(today: date | None = None) -> str:
    today = today or date.today()
    start = today.year if today.month >= 4 else today.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def _fy_start(fy: str) -> date:
    try:
        return date(int(str(fy)[:4]), 4, 1)
    except (TypeError, ValueError):
        return date.today()


def download_plan(codes: list[str], period_keys: list[str], *,
                  full_year: bool = False, fy: str = "") -> list[dict]:
    """Ordered list of portal requests for the selected reports.

    A ledger is a date-range statement: in full-year mode one request covers the
    whole FY, so it appears once; otherwise it runs once per month. Returns are
    always fetched month by month. Keeping this plan pure is what makes the
    "one ledger request, not twelve" rule testable without a portal.
    """
    plan: list[dict] = []
    period_keys = [key for key in period_keys if key]
    if not period_keys:
        return plan
    # Imported here, not at module scope: `automation.gst.returns` imports
    # Playwright, which should not load when the UI is merely built.
    from automation.gst.returns import period_kind

    def _entry(code: str, start: date, until: date, label: str,
               period=None) -> dict:
        return {"code": code, "definition": get_report(code), "start": start,
                "until": until, "label": label, "period": period}

    fy_start = _fy_start(fy) if (full_year and fy) else None
    if fy_start is not None:
        fy_end = _period_end(period_keys[-1])
        for code in codes:
            if get_report(code).is_ledger:
                plan.append(_entry(code, fy_start, fy_end, f"FY {fy}"))
        for key in period_keys:
            period = Period.parse(key, kind=period_kind(key))
            month_start = date(int(key[2:]), int(key[:2]), 1)
            for code in codes:
                if not get_report(code).is_ledger:
                    plan.append(_entry(code, month_start, _period_end(key),
                                       period.label, period))
        return plan

    for key in period_keys:
        period = Period.parse(key, kind=period_kind(key))
        month_start = date(int(key[2:]), int(key[:2]), 1)
        for code in codes:
            plan.append(_entry(code, month_start, _period_end(key),
                               period.label, period))
    return plan


def _period_end(period_key: str) -> date:
    """Last day of a month period, clamped to today (ledger ranges end today)."""
    year, month = int(period_key[2:]), int(period_key[:2])
    if month == 12:
        last = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    today = date.today()
    return min(last, today)


def _client_label(client: dict) -> str:
    name = str(client.get("name") or "").strip()
    user = str(client.get("gst_username") or "").strip()
    return f"{name}  ({user})" if name and user else (name or user or "Client")


def _download_root(vault) -> str:
    root = vault.get_setting("download_root_dir", "") or ""
    if root:
        return root
    try:
        from config import _default_download_dir
        return _default_download_dir()
    except Exception:
        return os.path.expanduser("~/Downloads")


class _DownloadWorker(QThread):
    progress = pyqtSignal(str)
    failed = pyqtSignal(str)
    completed = pyqtSignal(list)

    def __init__(self, client: dict, client_dir: str, codes: list[str],
                 period_keys: list[str], *, headless: bool = True,
                 full_year: bool = False, fy: str = "", parent=None):
        super().__init__(parent)
        self._client = dict(client)
        self._client_dir = client_dir
        self._codes = list(codes)
        self._period_keys = list(period_keys)
        self._headless = headless
        self._full_year = full_year
        self._fy = fy
        self._stop = False
        self.setObjectName("GstReturnsDownload")

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            results = asyncio.run(self._run())
            if self._stop:
                return  # cancelled: the page is being torn down, do not signal it
            self.completed.emit(results)
        except _Stopped:
            pass
        except RuntimeError as exc:
            # Emitting to a QWidget that Qt already deleted raises RuntimeError;
            # that is a normal shutdown race, not a failure worth reporting.
            if not self._stop:
                self.failed.emit(str(exc)[:300])
        except Exception as exc:
            if not self._stop:
                self.failed.emit(str(exc)[:300])

    async def _run(self) -> list[dict]:
        from playwright.async_api import async_playwright
        from automation.gst.login import login_gst
        from automation.gst.returns import (
            GstSession, download_ledger, download_return, period_kind,
        )

        results: list[dict] = []
        async with async_playwright() as pw:
            # Same anti-WAF launch hardening the main ITD browser uses: the
            # default ``--enable-automation`` flag and the automation blink
            # feature make the GST WAF reject the returns dashboard.
            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--disable-features=IsolateOrigins,site-per-process",
                "--password-store=basic",
                "--use-mock-keychain",
            ]
            if self._headless:
                launch_args += [
                    "--headless=new", "--disable-gpu",
                    "--window-position=-10000,-10000",
                ]
            browser = await pw.chromium.launch(
                headless=self._headless, args=launch_args,
                ignore_default_args=["--enable-automation"])
            context = await browser.new_context()
            page = await context.new_page()
            try:
                self.progress.emit("Signing in to the GST portal…")
                login = await login_gst(
                    page, self._client.get("gst_username", ""),
                    self._client.get("gst_password", ""),
                    lambda msg: self.progress.emit(msg))
                if not login.get("ok") or login.get("reason") in {
                        "credentials", "locked", "exhausted", "error"}:
                    self.failed.emit(
                        f"GST login did not complete ({login.get('reason')}).")
                    return results
                try:
                    from urllib.parse import urlparse
                    landed = urlparse(login.get("url") or "").netloc or "unknown host"
                except Exception:
                    landed = "unknown host"
                self.progress.emit(f"Signed in to GST ({landed}).")

                session = GstSession(page, log=lambda msg: self.progress.emit(msg))
                snapshot = await session.get_json(
                    "https://services.gst.gov.in/returns/auth/api/filingsnapshot")
                body = snapshot.get("body") if isinstance(snapshot, dict) else {}
                data = body.get("data") if isinstance(body, dict) else {}
                gstin = str((data or {}).get("gstin") or "")
                if gstin:
                    self._client["gstin"] = gstin

                plan = download_plan(self._codes, self._period_keys,
                                     full_year=self._full_year, fy=self._fy)
                # The returns host is only needed by GSTR-1/2A/3B and the
                # return-host ledgers; GSTR-2B has its own host.
                needs_returns = any(
                    task["definition"].host == "return.gst.gov.in"
                    for task in plan)
                if needs_returns:
                    try:
                        opened_returns = await session.open_returns()
                    except Exception:
                        opened_returns = False
                    if not opened_returns:
                        self.progress.emit(
                            "Could not open Returns dashboard; will try per-report "
                            "navigation…")
                total = max(1, len(plan))
                meta_cache: dict = {}
                for index, task in enumerate(plan, start=1):
                    _checkpoint(lambda: self._stop)
                    definition = task["definition"]
                    self.progress.emit(
                        f"Fetching {definition.display} for {task['label']} "
                        f"({index}/{total})…")
                    if definition.is_ledger:
                        outcomes = await download_ledger(
                            session, self._client_dir, self._client, task["code"],
                            task["start"], task["until"])
                        ok = sum(1 for item in outcomes
                                 if item.get("status") == "ok")
                        results.append({
                            "report": definition.display,
                            "period": task["label"],
                            "status": "ok" if ok else (outcomes[0].get("status")
                                                       if outcomes else "failed"),
                            "message": "" if ok else (
                                outcomes[0].get("message", "") if outcomes else ""),
                            "files": ok,
                        })
                        if not ok:
                            # The page usually needs a moment before the next
                            # portal call; give it one after a miss.
                            await asyncio.sleep(3)
                        continue
                    record = await download_return(
                        session, self._client_dir, self._client, task["code"],
                        task["period"],
                        client_name=str(self._client.get("name") or ""),
                        meta_cache=meta_cache)
                    _checkpoint(lambda: self._stop)
                    results.append({
                        "report": definition.display,
                        "period": task["label"],
                        "status": record.status,
                        "message": record.error_message,
                        "files": len(record.files),
                    })
                return results
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
                try:
                    await browser.close()
                except Exception:
                    pass


class GstReportViewer(QDialog):
    """Read-only preview of one stored return."""

    def __init__(self, client_dir: str, record, parent=None):
        super().__init__(parent)
        self._client_dir = client_dir
        self._record = record
        self.setWindowTitle(f"{get_report(record.report_code).display} — {record.period_key}")
        self.resize(980, 680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        title = _lbl(get_report(record.report_code).display, 15, bold=True)
        layout.addWidget(title)
        meta = " · ".join(item for item in (
            f"Period {record.period_key}",
            f"FY {record.fy_key}",
            f"Status {record.status}",
            f"ARN {record.arn}" if record.arn else "",
            f"{len(record.files)} file(s)") if item)
        layout.addWidget(_muted(meta, 10))

        tables = preview_tables(client_dir, record)
        if tables:
            tabs = QTabWidget()
            for table in tables:
                tabs.addTab(self._table_tab(table), table.name)
            layout.addWidget(tabs, 1)
        else:
            box = QFrame()
            box.setStyleSheet(
                f"QFrame {{ background:{_t().bg_table_alt}; border:1px solid {_t().border};"
                f" border-radius:8px; }}")
            bv = QVBoxLayout(box)
            bv.addWidget(_muted(
                "No table preview is available for this record. Open the saved "
                "JSON/PDF/Excel file in the system viewer.", 11))
            layout.addWidget(box, 1)

        actions = QHBoxLayout()
        for item in record.files:
            if item.format not in ("json", "xlsx", "pdf"):
                continue
            path = os.path.join(client_dir, item.rel_path.replace("/", os.sep))
            if not os.path.isfile(path):
                continue
            label = f"Open {item.format.upper()}"
            button = _btn(label, "outline", height=32)
            button.clicked.connect(lambda _=False, p=path: self._open(p))
            actions.addWidget(button)
        folder = _btn("Open Folder", "outline", height=32)
        folder.clicked.connect(self._open_folder)
        actions.addWidget(folder)
        actions.addStretch(1)
        close = _btn("Close", "secondary", height=32)
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)

    def _table_tab(self, table) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 6, 0, 0)
        grid = QTableWidget()
        grid.setColumnCount(len(table.headers))
        grid.setHorizontalHeaderLabels(table.headers)
        grid.setRowCount(min(len(table.rows), 1000))
        grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        grid.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        grid.verticalHeader().setVisible(False)
        grid.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents)
        for row_index, row in enumerate(table.rows[:1000]):
            for col, header in enumerate(table.headers):
                value = row.get(header, "")
                grid.setItem(row_index, col, QTableWidgetItem(str(value)))
        layout.addWidget(grid, 1)
        if len(table.rows) > 1000:
            layout.addWidget(_muted(
                f"Showing the first 1,000 of {len(table.rows)} rows. "
                f"Open the Excel file for the full table.", 9))
        return holder

    def _open(self, path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_folder(self) -> None:
        paths = [os.path.join(self._client_dir, item.rel_path.replace("/", os.sep))
                 for item in self._record.files]
        folder = os.path.dirname(paths[0]) if paths else self._client_dir
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


class GstReturnsPage(QWidget):
    """GST Returns page: client, year, report list, download and preview."""

    def __init__(self, vault, assessees_provider, log_callback=None, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._assessees_provider = assessees_provider
        self._log = log_callback or (lambda _msg: None)
        self._worker = None
        self._clients: list[dict] = []
        self._rows: list[dict] = []

        self._build()
        self.refresh()

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(12)

        outer.addWidget(_lbl("GST Returns", 15, bold=True))
        outer.addWidget(_muted(
            "Pick a client and financial year, then download any return on its "
            "own. Downloaded returns stay in the client folder and open here "
            "for reading.", 11))

        filters = QFrame()
        filters.setStyleSheet(
            f"QFrame {{ background:{_t().bg_table_alt}; border:1px solid {_t().border};"
            f" border-radius:8px; }}")
        fv = QHBoxLayout(filters)
        fv.setContentsMargins(12, 10, 12, 10)
        fv.setSpacing(10)
        fv.addWidget(_lbl("Client", 10, bold=True))
        self._client_combo = QComboBox()
        self._client_combo.setMinimumWidth(240)
        self._client_combo.currentIndexChanged.connect(self._refresh_table)
        fv.addWidget(self._client_combo)
        fv.addWidget(_lbl("Financial year", 10, bold=True))
        self._fy_combo = QComboBox()
        self._fy_combo.setMinimumWidth(110)
        self._fy_combo.currentIndexChanged.connect(self._on_fy_changed)
        fv.addWidget(self._fy_combo)
        fv.addWidget(_lbl("Period", 10, bold=True))
        self._period_combo = QComboBox()
        self._period_combo.setMinimumWidth(200)
        self._period_combo.currentIndexChanged.connect(self._refresh_table)
        fv.addWidget(self._period_combo)
        fv.addStretch(1)
        outer.addWidget(filters)

        self._summary = _muted("", 10)
        outer.addWidget(self._summary)

        self._table = QTableWidget()
        self._table.setColumnCount(7)
        self._table.setHorizontalHeaderLabels(
            ["Report", "Group", "Period", "Status", "Files", "Fetched", "Actions"])
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self._table.itemChanged.connect(lambda _item: self._refresh_summary())
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(52)
        # Make checkboxes easier to click/tap
        self._table.setStyleSheet(
            self._table.styleSheet()
            + "\nQTableWidget::indicator { width: 20px; height: 20px; }"
        )
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft |
                                   Qt.AlignmentFlag.AlignVCenter)
        for col in range(1, 7):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeaderItem(6).setTextAlignment(
            Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self._table, 1)

        actions = QHBoxLayout()
        self._download_btn = _btn("Download Selected", "primary", height=34)
        self._download_btn.clicked.connect(self._download_selected)
        actions.addWidget(self._download_btn)
        self._select_all_btn = _btn("Select All", "outline", height=34)
        self._select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        actions.addWidget(self._select_all_btn)
        self._clear_btn = _btn("Clear", "outline", height=34)
        self._clear_btn.clicked.connect(lambda: self._set_all_checked(False))
        actions.addWidget(self._clear_btn)
        self._filed_only_btn = _btn("Select Filed Only", "outline", height=34)
        self._filed_only_btn.setToolTip(
            "Tick returns the portal shows as filed, plus every ledger.")
        self._filed_only_btn.clicked.connect(self._select_filed_only)
        actions.addWidget(self._filed_only_btn)
        self._stop_btn = _btn("Stop", "outline", height=34)
        self._stop_btn.clicked.connect(self._stop)
        self._stop_btn.setEnabled(False)
        actions.addWidget(self._stop_btn)
        self._view_btn = _btn("View Selected", "outline", height=34)
        self._view_btn.clicked.connect(self._view_selected)
        actions.addWidget(self._view_btn)
        refresh = _btn("Refresh", "outline", height=34)
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        open_root = _btn("Open Folder", "outline", height=34)
        open_root.clicked.connect(self._open_client_folder)
        actions.addWidget(open_root)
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
        self._destination = _muted("", 9)
        outer.addWidget(self._destination)

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._load_clients()
        self._load_years()
        self._on_fy_changed()

    def _load_clients(self) -> None:
        current = self._client_combo.currentData()
        self._client_combo.blockSignals(True)
        self._client_combo.clear()
        self._clients = []
        for client in self._assessees_provider() or []:
            if not (client.get("gst_username") and client.get("gst_password")):
                continue
            self._clients.append(client)
            self._client_combo.addItem(_client_label(client), client)
        self._client_combo.blockSignals(False)
        if current is not None:
            for index in range(self._client_combo.count()):
                if self._client_combo.itemData(index).get("id") == current.get("id"):
                    self._client_combo.setCurrentIndex(index)
                    break

    def _load_years(self) -> None:
        current = self._fy_combo.currentText()
        self._fy_combo.blockSignals(True)
        self._fy_combo.clear()
        for fy in financial_year_choices(date.today().year, 2017):
            self._fy_combo.addItem(fy)
        self._fy_combo.blockSignals(False)
        if current:
            index = self._fy_combo.findText(current)
            if index >= 0:
                self._fy_combo.setCurrentIndex(index)

    def _on_fy_changed(self) -> None:
        fy = self._fy_combo.currentText() or _current_fy()
        current = self._period_combo.currentData()
        self._period_combo.blockSignals(True)
        self._period_combo.clear()
        self._period_combo.addItem("Full year (all periods)", "full")
        try:
            from core.gst_returns.model import iter_periods
            for period in iter_periods([fy], kind="month"):
                self._period_combo.addItem(period.label, period.key)
        except ValueError:
            pass
        self._period_combo.blockSignals(False)
        if current:
            index = self._period_combo.findData(current)
            if index >= 0:
                self._period_combo.setCurrentIndex(index)
        else:
            # Default to the current month when the FY is the running one.
            current_fy = _current_fy()
            if fy == current_fy:
                key = f"{date.today().month:02d}{date.today().year}"
                index = self._period_combo.findData(key)
                if index >= 0:
                    self._period_combo.setCurrentIndex(index)
        self._refresh_table()

    def _client(self) -> dict | None:
        return self._client_combo.currentData()

    def _client_dir(self) -> str:
        client = self._client()
        if not client:
            return ""
        return client_folder(_download_root(self._vault), client)

    def _records_for(self, code: str) -> list:
        client_dir = self._client_dir()
        if not client_dir:
            return []
        fy = self._fy_combo.currentText()
        period = self._period_combo.currentData()
        if period and period != "full":
            record = find_record(client_dir, code, period, fy)
            if record is None:
                # Ledger windows are named by date range: 20261001-20261031.
                prefix = f"{period[2:]}{period[:2]}"
                for candidate in records_for(client_dir, fy=fy, report_code=code):
                    if candidate.period_key.startswith(prefix):
                        record = candidate
                        break
            return [record] if record else []
        return records_for(client_dir, fy=fy, report_code=code)

    def _refresh_table(self) -> None:
        client = self._client()
        fy = self._fy_combo.currentText()
        period = self._period_combo.currentData()
        period_label = self._period_combo.currentText()
        self._rows = []
        definitions = returns() + ledgers()
        self._table.setRowCount(len(definitions))
        for row, definition in enumerate(definitions):
            records = self._records_for(definition.code)
            latest = records[-1] if records else None
            if period and period != "full":
                badge, token = record_state(latest)
                files = len(latest.files) if latest else 0
                fetched = (latest.fetched_at or "")[:19] if latest else ""
            else:
                stored = len(records)
                expected = 1 if definition.is_ledger else 12
                badge = (f"{stored} period(s) stored" if stored
                         else "Not downloaded")
                token = ("success" if stored >= expected
                         else ("warning" if stored else "muted"))
                files = sum(len(record.files) for record in records)
                fetched = max((record.fetched_at or "" for record in records),
                              default="")[:19]
            self._set_row(row, definition, badge, token, files, fetched,
                          period_label if period and period != "full" else "Full year",
                          latest)
            self._rows.append({"definition": definition, "records": records})

        if not client:
            self._summary.setText(
                "No GST-enabled client yet. Add a GST username and password "
                "under Clients, then come back.")
        else:
            count_returns = len(returns())
            count_ledgers = len(ledgers())
            self._summary.setText(
                f"{count_returns} return(s), {count_ledgers} ledger(s) · "
                f"{client.get('name', '')} · FY {fy} · {period_label}. "
                f"Tick rows and press Download Selected, or double-click a row.")
        self._download_btn.setEnabled(bool(client) and not self._running())
        self._refresh_summary()

    def _set_row(self, row: int, definition, badge: str, token: str,
                 files: int, fetched: str, period_label: str, latest) -> None:
        check = QTableWidgetItem(definition.display)
        check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        check.setCheckState(Qt.CheckState.Unchecked)
        check.setData(Qt.ItemDataRole.UserRole, definition.code)
        self._table.setItem(row, 0, check)
        self._table.setItem(row, 1, QTableWidgetItem(
            "Return" if definition.group == "return" else "Ledger"))
        self._table.setItem(row, 2, QTableWidgetItem(period_label))
        status = QTableWidgetItem(badge)
        status.setForeground(self._status_colour(token))
        status.setTextAlignment(Qt.AlignmentFlag.AlignLeft |
                                Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, 3, status)
        files_item = QTableWidgetItem(str(files) if files else "—")
        files_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._table.setItem(row, 4, files_item)
        self._table.setItem(row, 5, QTableWidgetItem(fetched or "—"))
        hint = "Double-click to download"
        if latest and files:
            hint = "Double-click to refresh · View Selected to open"
        actions = QTableWidgetItem(hint)
        actions.setTextAlignment(Qt.AlignmentFlag.AlignLeft |
                                 Qt.AlignmentFlag.AlignVCenter)
        actions.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self._table.setItem(row, 6, actions)

    def _status_colour(self, token: str):
        from PyQt6.QtGui import QColor
        t = _t()
        return QColor({
            "success": t.success, "warning": t.warning,
            "error": t.error, "muted": t.text_muted,
        }.get(token, t.text_primary))

    # ------------------------------------------------------------------
    # Selection helpers
    # ------------------------------------------------------------------
    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(state)
        self._refresh_summary()

    def _select_filed_only(self) -> None:
        """Tick returns the portal reports as filed, and every ledger."""
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                continue
            entry = next((candidate for candidate in self._rows
                          if candidate["definition"].code ==
                          item.data(Qt.ItemDataRole.UserRole)), None)
            definition = entry["definition"] if entry else None
            state = Qt.CheckState.Checked
            if definition is not None and not definition.is_ledger:
                records = entry["records"]
                filed = any(str((record.portal_status or "")).upper() == "FIL"
                            for record in records)
                state = Qt.CheckState.Checked if filed else Qt.CheckState.Unchecked
            item.setCheckState(state)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        """Keep the 'x of y selected' count and destination note current."""
        total = self._table.rowCount()
        chosen = len(self._selected_codes())
        client = self._client()
        if not client:
            self._summary.setText(
                "No GST-enabled client yet. Add a GST username and password "
                "under Clients, then come back.")
            self._destination.setText("")
            return
        fy = self._fy_combo.currentText()
        period_label = self._period_combo.currentText()
        self._summary.setText(
            f"{chosen} of {total} selected · {client.get('name', '')} · "
            f"FY {fy} · {period_label}. Tick rows and press Download Selected, "
            f"or double-click a row.")
        folder = self._client_dir()
        self._destination.setText(
            f"Files are saved under {folder}/GST-Returns and .../GST-Ledgers"
            if folder else "")

    # ------------------------------------------------------------------
    # Download
    # ------------------------------------------------------------------
    def _running(self) -> bool:
        return bool(self._worker and self._worker.isRunning())

    def shutdown(self, timeout_ms: int = 15000) -> None:
        """Stop the download thread and wait for it before Qt destroys us.

        A ``QThread`` still running while the widget that parents it is
        deleted makes Qt abort the whole process ("QThread: Destroyed while
        thread is still running") with no Python traceback. The application
        calls this on close and whenever this page is torn down.
        """
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            worker.stop()
            if not worker.wait(timeout_ms):
                # Last resort: do not leave a live thread parented to a
                # widget that is about to die.
                worker.terminate()
                worker.wait(2000)
        self._worker = None

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    def _selected_codes(self) -> list[str]:
        codes = []
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                codes.append(item.data(Qt.ItemDataRole.UserRole))
        return codes

    def _selected_code(self) -> str:
        """The report code of the highlighted row, or ''."""
        row = self._table.currentRow()
        if row < 0:
            return ""
        item = self._table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _row_record(self, code: str):
        if not code:
            return None
        for entry in self._rows:
            if entry["definition"].code == code:
                records = entry["records"]
                return records[-1] if records else None
        return None

    def _view_selected(self) -> None:
        code = self._selected_code()
        record = self._row_record(code)
        if record is None:
            QMessageBox.information(
                self, "Nothing to View",
                "Download this report first, then open it here.")
            return
        self._preview(record)

    def _on_row_double_clicked(self, row: int, _column: int) -> None:
        item = self._table.item(row, 0)
        if item:
            self._download_codes([str(item.data(Qt.ItemDataRole.UserRole) or "")])

    def _download_selected(self) -> None:
        codes = self._selected_codes()
        if not codes:
            QMessageBox.information(
                self, "Select Reports",
                "Tick at least one report, or double-click a row to download it.")
            return
        self._download_codes(codes)

    def _download_codes(self, codes: list[str]) -> None:
        if self._running() or not codes:
            return
        client = self._client()
        if not client:
            return
        client_dir = self._client_dir()
        if not client_dir:
            QMessageBox.information(self, "No Download Folder",
                                    "Choose a download folder in Settings first.")
            return
        fy = self._fy_combo.currentText()
        period = self._period_combo.currentData()
        if period == "full":
            from core.gst_returns.model import iter_periods
            period_keys = [item.key for item in iter_periods([fy], kind="month")]
        else:
            period_keys = [period]
        if not period_keys:
            return
        self._worker = _DownloadWorker(
            client, client_dir, codes, period_keys,
            full_year=(period == "full"), fy=fy, parent=self)
        self._worker.progress.connect(self._on_progress)
        self._worker.completed.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._set_busy(True)
        self._worker.start()

    def _set_busy(self, busy: bool) -> None:
        self._progress.setVisible(busy)
        self._download_btn.setEnabled(not busy and bool(self._client()))
        self._stop_btn.setEnabled(busy)
        self._client_combo.setEnabled(not busy)
        self._fy_combo.setEnabled(not busy)
        self._period_combo.setEnabled(not busy)

    def _on_progress(self, message: str) -> None:
        self._status.setText(message)
        self._log(message)

    def _on_finished(self, results: list) -> None:
        self._set_busy(False)
        by_status: dict[str, int] = {}
        for item in results:
            status = str(item.get("status") or "failed")
            by_status[status] = by_status.get(status, 0) + 1
        labels = {
            "ok": "saved", "pending": "generating", "timeout": "timed out",
            "not_filed": "not filed", "not_applicable": "no records",
            "partial": "partial", "failed": "failed",
        }
        parts = [f"{count} {labels.get(status, status)}"
                 for status, count in by_status.items()]
        summary_dir = self._client_dir()
        self._status.setText(
            "Finished — " + (", ".join(parts) if parts else "nothing requested")
            + (f". Saved under {summary_dir}" if summary_dir and by_status.get("ok")
               else ""))
        for item in results:
            if item.get("status") not in ("ok", "pending"):
                self._log(f"[GST] {item.get('report')} {item.get('period')}: "
                          f"{item.get('status')} {item.get('message') or ''}")
        self._refresh_table()

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self._status.setText(f"Download failed: {message}")
        self._log(f"[GST] Returns download failed: {message}")
        QMessageBox.warning(self, "GST Returns", message)

    def _stop(self) -> None:
        if self._worker:
            self._worker.stop()
        self._status.setText("Stopping after the current report…")

    # ------------------------------------------------------------------
    # View / open
    # ------------------------------------------------------------------
    def _preview(self, record) -> None:
        if not record:
            return
        dialog = GstReportViewer(self._client_dir(), record, self)
        dialog.exec()

    def _open_client_folder(self) -> None:
        folder = self._client_dir()
        if folder:
            os.makedirs(folder, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
