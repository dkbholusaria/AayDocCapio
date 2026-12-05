"""ui/litigation/page.py — F-26 Litigation hub page shell.

Composes six views over a tab row (Dashboard · Calendar · Matters · ITAT ·
GSTAT · CESTAT) and owns the shared data pipeline: adapter scan -> store
overrides -> views. Every
action performed in a sub-view calls back here to persist through the store and
re-scan, then emits ``dataChanged`` so the host window can refresh the source
module view (Income Tax e-Proceedings) too.
"""

from __future__ import annotations

import threading
from datetime import date

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QStackedWidget,
)
from PyQt6.QtCore import pyqtSignal, Qt, QObject

from ui._theme import _t

from core.litigation.store import LitigationStore
from core.litigation.adapters import collect_all

from ui.litigation.dashboard import LitigationDashboard
from ui.litigation.calendar_view import LitigationCalendar
from ui.litigation.matters import LitigationMatters
from ui.litigation.itat_view import ITATCasesView
from ui.litigation.gstat_view import GSTATCasesView
from ui.litigation.cestat_view import CESTATCasesView

_TABS = ("Dashboard", "Calendar", "Matters", "ITAT", "GSTAT", "CESTAT")


class LitigationPage(QWidget):
    """Top-level Litigation hub widget."""

    dataChanged = pyqtSignal()
    openCaseRequested = pyqtSignal(str, str)   # (module, native_id)

    def __init__(self, vault, assessees_provider, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._assessees_provider = assessees_provider
        self._store = LitigationStore(vault)

        self._cases = []
        self._events = []
        self._tab_btns = []
        self._loaded = False
        self._sync_bridge = None
        self._syncing = False
        self._ntfy_bridge = None
        self._ntfy_sending = False
        self._g_syncing = False
        self._g_bridge = None

        self._build_shell()
        self.refresh()

    # -- data -----------------------------------------------------------

    def _scan(self):
        root = self._vault.get_setting("download_root_dir", "") or ""
        try:
            assessees = self._assessees_provider() or []
        except Exception:
            assessees = []
        self._cases, self._events = collect_all(
            root, assessees, self._store, today=date.today())

    def refresh(self):
        """Rescan sources, reapply store overrides, rebuild every view."""
        self._scan()
        matters = {m.id: m.title for m in self._store.matters()}
        self._dashboard.set_matter_names(matters)
        self._dashboard.set_history(self._store.all_history())
        self._dashboard.set_data(self._cases, self._events)
        self._calendar.set_data(self._cases, self._events)
        self._matters.set_data(self._cases)
        self._itat.reload()
        self._gstat.reload()
        self._cestat.reload()
        self.refresh_calendar_status()
        self._maybe_auto_sync()
        # Keep the dashboard's link dialog options in sync with the store.
        self._h.matter_options = lambda: [
            (m.id, m.client_name or m.client_pan, m.title)
            for m in self._store.matters()]
        self._loaded = True

    def matter_options(self):
        return [(m.id, m.client_name or m.client_pan, m.title)
                for m in self._store.matters()]

    def calendar_data(self):
        """Return ``(cases, events, matters)`` for the calendar sync dialog."""
        matters = {m.id: m.title for m in self._store.matters()}
        return list(self._cases), list(self._events), matters

    def refresh_calendar_status(self):
        from core.litigation.caldav_service import status_text
        self._calendar.set_sync_status(status_text(
            self._vault.get_calendar_settings(),
            self._vault.get_ntfy_settings(),
            self._vault.get_google_calendar_settings()))

    def _open_calendar_sync(self):
        from ui.calendar_sync_dialog import CalendarSyncDialog
        dialog = CalendarSyncDialog(self, self._vault, self.calendar_data)
        dialog.synced.connect(self.refresh_calendar_status)
        dialog.exec()
        self.refresh_calendar_status()

    # -- background auto-sync -------------------------------------------

    def _maybe_auto_sync(self):
        cfg = self._vault.get_calendar_settings()
        gcfg = self._vault.get_google_calendar_settings()
        caldav_ready = bool(
            cfg.get("calendar_url") and cfg.get("calendar_password"))
        google_ready = bool(
            gcfg.get("google_client_id") and gcfg.get("google_refresh_token"))
        started = False
        if caldav_ready and cfg.get("calendar_auto_sync"):
            self._start_caldav_auto_sync(cfg)
            started = True
        if google_ready and gcfg.get("google_auto_sync"):
            self._start_google_auto_sync(gcfg)
            started = True
        if not started and not caldav_ready and not google_ready:
            # No calendar channel at all: let ntfy carry the reminders.
            self._send_ntfy_fallback("No calendar is connected")

    def _start_caldav_auto_sync(self, cfg):
        if self._syncing:
            return
        cases, events, matters = self.calendar_data()
        self._syncing = True
        bridge = _SyncBridge(self)
        self._sync_bridge = bridge
        bridge.done.connect(self._on_auto_sync_done)
        bridge.failed.connect(self._on_auto_sync_failed)

        def work():
            try:
                from core.litigation.caldav_service import sync_calendar
                result = sync_calendar(cfg, cases, events, matters)
            except Exception as exc:  # noqa: BLE001 — shown in the footer
                try:
                    bridge.failed.emit(str(exc))
                except RuntimeError:
                    pass
                return
            try:
                bridge.done.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _start_google_auto_sync(self, cfg):
        if self._g_syncing:
            return
        from core.litigation import gcal_auth, gcal_service
        provider = gcal_auth.GoogleTokenProvider(
            cfg.get("google_client_id") or "",
            cfg.get("google_client_secret") or "",
            cfg.get("google_refresh_token") or "",
            cfg.get("google_access_token") or "",
            int(cfg.get("google_token_expires") or 0))
        sync_cfg = dict(cfg, access_token_provider=provider)
        cases, events, matters = self.calendar_data()
        self._g_syncing = True
        bridge = _SyncBridge(self)
        self._g_bridge = bridge
        bridge.done.connect(self._on_google_auto_sync_done)
        bridge.failed.connect(self._on_google_auto_sync_failed)

        def work():
            try:
                result = gcal_service.sync_calendar(
                    sync_cfg, cases, events, matters)
                result["_token_state"] = provider.state()
            except Exception as exc:  # noqa: BLE001 — shown in the footer
                try:
                    bridge.failed.emit(str(exc))
                except RuntimeError:
                    pass
                return
            try:
                bridge.done.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_google_auto_sync_done(self, result):
        self._g_syncing = False
        self._g_bridge = None
        cfg = self._vault.get_google_calendar_settings()
        cfg["google_event_map"] = result["map"]
        cfg["google_calendar_id"] = (
            result.get("calendar_id") or cfg.get("google_calendar_id"))
        cfg["google_last_sync"] = result["timestamp"]
        cfg["google_last_status"] = result["status"]
        state = result.get("_token_state") or {}
        cfg["google_access_token"] = state.get(
            "google_access_token", cfg.get("google_access_token", ""))
        cfg["google_token_expires"] = state.get(
            "google_token_expires", cfg.get("google_token_expires", 0))
        self._vault.save_google_calendar_settings(cfg)
        self.refresh_calendar_status()

    def _on_google_auto_sync_failed(self, message):
        self._g_syncing = False
        self._g_bridge = None
        self._calendar.set_sync_status(f"Google auto-sync failed: {message}")
        self._send_ntfy_fallback(f"Google sync failed: {message}")

    def _on_auto_sync_done(self, result):
        self._syncing = False
        self._sync_bridge = None
        cfg = self._vault.get_calendar_settings()
        cfg["calendar_event_map"] = result["map"]
        cfg["calendar_last_sync"] = result["timestamp"]
        cfg["calendar_last_status"] = result["status"]
        self._vault.save_calendar_settings(cfg)
        self.refresh_calendar_status()

    def _on_auto_sync_failed(self, message):
        self._syncing = False
        self._sync_bridge = None
        self._calendar.set_sync_status(f"Auto-sync failed: {message}")
        self._send_ntfy_fallback(f"Calendar sync failed: {message}")

    def _send_ntfy_fallback(self, reason: str = "", digest: bool = True):
        if self._ntfy_sending:
            return
        ncfg = self._vault.get_ntfy_settings()
        if not (ncfg.get("ntfy_enabled") and ncfg.get("ntfy_topic")):
            return
        cases, events, matters = self.calendar_data()
        self._ntfy_sending = True
        bridge = _SyncBridge(self)
        self._ntfy_bridge = bridge
        bridge.done.connect(self._on_ntfy_fallback_done)
        bridge.failed.connect(self._on_ntfy_fallback_failed)

        def work():
            from core.litigation import ntfy
            try:
                reminders = ntfy.send_reminders(ncfg, cases, events, matters)
                state = reminders.get("state")
                statuses = [reminders.get("status", "")]
                if digest and not reminders.get("sent"):
                    next_cfg = dict(ncfg, ntfy_last_sent=state or {})
                    sent = ntfy.send_digest(
                        next_cfg, cases, events, matters, force=False)
                    if sent.get("state") is not None:
                        state = sent["state"]
                    statuses.append(sent.get("status", ""))
                result = {
                    "state": state,
                    "status": " ".join(s for s in statuses if s),
                    "reason": reason,
                }
            except Exception as exc:  # noqa: BLE001 — shown in the footer
                try:
                    bridge.failed.emit(str(exc))
                except RuntimeError:
                    pass
                return
            try:
                bridge.done.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_ntfy_fallback_done(self, result):
        self._ntfy_sending = False
        self._ntfy_bridge = None
        cfg = self._vault.get_ntfy_settings()
        if result.get("state") is not None:
            cfg["ntfy_last_sent"] = result["state"]
        cfg["ntfy_last_status"] = result.get("status", "")
        self._vault.save_ntfy_settings(cfg)
        if result.get("status"):
            self._calendar.set_sync_status(f"ntfy: {result['status']}")

    def _on_ntfy_fallback_failed(self, message):
        self._ntfy_sending = False
        self._ntfy_bridge = None
        self._calendar.set_sync_status(f"ntfy fallback failed: {message}")

    # -- shell ----------------------------------------------------------

    def _build_shell(self):
        t = _t()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        tab_row = QWidget()
        tab_row.setFixedHeight(46)
        tr = QHBoxLayout(tab_row)
        tr.setContentsMargins(24, 8, 24, 8)
        tr.setSpacing(4)
        for idx, label in enumerate(_TABS):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(30)
            btn.setStyleSheet(self._tab_qss(t))
            btn.clicked.connect(lambda _=False, i=idx: self._switch(i))
            self._tab_btns.append(btn)
            tr.addWidget(btn)
        tr.addStretch(1)
        self._refresh_btn = QPushButton("Refresh")
        self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_btn.setFixedHeight(30)
        self._refresh_btn.setStyleSheet(self._refresh_qss(t))
        self._refresh_btn.clicked.connect(self.refresh)
        tr.addWidget(self._refresh_btn)
        outer.addWidget(tab_row)

        self._stack = QStackedWidget()
        outer.addWidget(self._stack, 1)

        handlers = _Callbacks(
            mark_replied=self._mark_replied,
            close_case=self._close_case,
            reopen_case=self._reopen_case,
            set_case_ignored=self._set_case_ignored,
            ignore_event=self._ignore_event,
            link_matter=self._link_matter,
            add_hearing=self._add_hearing,
            on_changed=self._after_change,
            matter_options=lambda: [],
            goto_calendar=self.goto_calendar,
        )
        self._h = handlers
        self._dashboard = LitigationDashboard(handlers)
        self._dashboard.openCaseRequested.connect(self.openCaseRequested)
        self._calendar = LitigationCalendar(handlers)
        self._calendar.openCaseRequested.connect(self.openCaseRequested)
        self._calendar.syncRequested.connect(self._open_calendar_sync)
        self._matters = LitigationMatters(self._store, handlers)
        self._itat = ITATCasesView(self._store, handlers)
        self._gstat = GSTATCasesView(self._store, handlers)
        self._cestat = CESTATCasesView(self._store, handlers)

        self._stack.addWidget(self._dashboard)
        self._stack.addWidget(self._calendar)
        self._stack.addWidget(self._matters)
        self._stack.addWidget(self._itat)
        self._stack.addWidget(self._gstat)
        self._stack.addWidget(self._cestat)
        self._switch(0)

    @staticmethod
    def _tab_qss(t):
        return (
            "QPushButton { border:none; padding:4px 14px; border-radius:8px;"
            f" color:{t.text_muted}; font-size:12px; font-weight:bold; }}"
            "QPushButton:hover {"
            f" color:{t.text_primary}; background:{t.bg_table_alt}; }}"
            "QPushButton:checked {"
            f" color:{t.accent_text}; background:{t.accent_litigation}; }}"
        )

    @staticmethod
    def _refresh_qss(t):
        return (
            "QPushButton { border:1px solid " + t.border + "; padding:4px 14px;"
            " border-radius:8px; font-size:12px; font-weight:bold;"
            f" background:{t.bg_panel}; color:{t.text_primary}; }}"
            "QPushButton:hover {"
            f" background:{t.bg_table_alt}; }}"
        )

    def _switch(self, idx):
        self._stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._tab_btns):
            btn.setChecked(i == idx)
        if idx == 1:
            self._calendar.build_month()

    # -- action plumbing ------------------------------------------------

    def _after_change(self):
        self.refresh()
        self.dataChanged.emit()

    def _mark_replied(self, case_uid, doc_uid):
        self._store.set_doc_replied(doc_uid, True)

    def _close_case(self, case_uid):
        self._store.set_case_closed(case_uid, True)

    def _reopen_case(self, case_uid):
        self._store.set_case_closed(case_uid, False)

    def _set_case_ignored(self, case_uid, ignored):
        self._store.set_case_ignored(case_uid, ignored)

    def _ignore_event(self, eid, ignored):
        # The eid is "<case_uid>|<kind>|<native>". Reply events map to the
        # module-agnostic doc override ("<module>:<native>"), so the hub hides
        # a GST reply exactly as it hides an Income Tax one; every other kind
        # is stored under its own eid so only that deadline is hidden.
        case_uid, _, rest = eid.partition("|")
        kind, _, native_key = rest.partition("|")
        prefix = f"{case_uid.split(':', 1)[0]}:" if ":" in case_uid else ""
        if kind == "reply_due":
            self._store.set_doc_ignored(f"{prefix}{native_key}", ignored)
        else:
            self._store.set_doc_ignored(eid, ignored)

    def _link_matter(self, case_uid, matter_id):
        self._store.link_case(case_uid, matter_id)

    def _add_hearing(self, case_uid, date_label):
        self._store.add_hearing(case_uid, date_label)

    def goto_calendar(self, case_uid=""):
        """Switch to the Calendar tab (the dashboard's "Show all" link)."""
        self._switch(1)

    # -- theme ----------------------------------------------------------

    def repaint_theme(self, t):
        for btn in self._tab_btns:
            btn.setStyleSheet(self._tab_qss(t))
        self._refresh_btn.setStyleSheet(self._refresh_qss(t))
        self._dashboard.repaint_theme(t)
        self._calendar.repaint_theme(t)
        self._matters.repaint_theme(t)
        self._itat.repaint_theme(t)
        self._gstat.repaint_theme(t)
        self._cestat.repaint_theme(t)


class _SyncBridge(QObject):
    """Signal bridge for the daemon auto-sync thread."""

    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class _Callbacks:
    """Small bundle of action callbacks handed to the sub-views."""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
