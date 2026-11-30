"""ui/calendar_sync_dialog.py — CalDAV settings and manual sync (F-45)."""

from __future__ import annotations

import threading

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
    QVBoxLayout,
)

from core.litigation.caldav_client import CalDAVError
from core.litigation.caldav_service import (
    DEFAULT_CALENDAR_NAME, create_app_calendar, status_text, sync_calendar,
    test_connection,
)
from ui._theme import _t
from ui.helpers import _btn, _lbl

_PRESETS = [
    {
        "key": "icloud",
        "name": "iCloud",
        "server": "https://caldav.icloud.com",
        "help": "Use an App-Specific Password from appleid.apple.com → "
                "Sign-In and Security → App-Specific Passwords.",
    },
    {
        "key": "fastmail",
        "name": "Fastmail",
        "server": "https://caldav.fastmail.com/dav/",
        "help": "Use an app password from Fastmail → Settings → Privacy & "
                "Security → App Passwords. Your username is your full email.",
    },
    {
        "key": "yandex",
        "name": "Yandex",
        "server": "https://caldav.yandex.ru",
        "help": "Create an app password at id.yandex.ru → Security → "
                "App passwords, then use your full Yandex email as username.",
    },
    {
        "key": "nextcloud",
        "name": "Nextcloud",
        "server": "",
        "placeholder": "https://cloud.example.com/remote.php/dav/",
        "help": "Enter your Nextcloud address followed by /remote.php/dav/. "
                "Use your normal login or an app password.",
    },
    {
        "key": "custom",
        "name": "Custom CalDAV",
        "server": "",
        "help": "Any CalDAV server: Radicale, Baikal, Synology, a firm server. "
                "Enter its CalDAV address, username and app password.",
    },
]


class _Bridge(QObject):
    """Signal bridge for a daemon worker thread (safe on app exit)."""

    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class CalendarSyncDialog(QDialog):
    """Connect a CalDAV account and push litigation deadlines to it."""

    synced = pyqtSignal()

    def __init__(self, parent, vault, data_provider):
        super().__init__(parent)
        self._vault = vault
        self._data_provider = data_provider
        self._bridge: _Bridge | None = None
        self._busy = False
        self._help = ""
        self._last_preset_server = ""
        self.setWindowTitle("Calendar Sync")
        self.setMinimumWidth(640)
        self.setModal(True)
        self._build_ui()
        self._load()

    # -- build ----------------------------------------------------------

    def _build_ui(self):
        t = _t()
        field_ss = (
            f"QLineEdit{{border:1px solid {t.border};border-radius:6px;"
            f"padding:6px 10px;font-size:12px;background:{t.bg_input};"
            f"color:{t.text_primary};}}"
            f"QLineEdit:focus{{border-color:{t.border_focus};}}"
            f"QComboBox{{border:1px solid {t.border};border-radius:6px;"
            f"padding:5px 10px;font-size:12px;background:{t.bg_input};"
            f"color:{t.text_primary};}}"
            f"QComboBox QAbstractItemView{{background:{t.bg_input};"
            f"color:{t.text_primary};selection-background-color:{t.accent};}}"
        )
        self.setStyleSheet(
            f"QDialog{{background:{t.bg_window};}}"
            f"QLabel{{color:{t.text_primary};background:transparent;}}"
            + field_ss
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(10)

        outer.addWidget(_lbl("Calendar Sync", 15, bold=True))
        outer.addWidget(_lbl(
            "Show litigation deadlines on your phone or another computer "
            "through your own CalDAV calendar.", 10, color=t.text_muted))

        form = QVBoxLayout()
        form.setSpacing(4)

        form.addWidget(_lbl("Provider", 10, bold=True, color=t.text_muted))
        self._provider = QComboBox()
        for preset in _PRESETS:
            self._provider.addItem(preset["name"], preset["key"])
        self._provider.currentIndexChanged.connect(self._on_provider)
        form.addWidget(self._provider)

        form.addWidget(_lbl("Server address", 10, bold=True, color=t.text_muted))
        self._server = QLineEdit()
        self._server.setFixedHeight(34)
        form.addWidget(self._server)

        form.addWidget(_lbl("Username / email", 10, bold=True, color=t.text_muted))
        self._username = QLineEdit()
        self._username.setFixedHeight(34)
        form.addWidget(self._username)

        form.addWidget(_lbl("App password", 10, bold=True, color=t.text_muted))
        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(8)
        self._password = QLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setFixedHeight(34)
        pwd_row.addWidget(self._password, 1)
        self._show_pwd = QCheckBox("Show password")
        self._show_pwd.toggled.connect(
            lambda on: self._password.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        pwd_row.addWidget(self._show_pwd)
        form.addLayout(pwd_row)

        self._help_lbl = QLabel("")
        self._help_lbl.setWordWrap(True)
        self._help_lbl.setStyleSheet(
            f"background:{t.accent_light};color:{t.accent};"
            f"border-left:3px solid {t.accent};border-radius:0 6px 6px 0;"
            f"padding:8px 10px;font-size:11px;")
        self._help_lbl.hide()
        form.addWidget(self._help_lbl)

        form.addWidget(_lbl("Calendar", 10, bold=True, color=t.text_muted))
        cal_row = QHBoxLayout()
        cal_row.setSpacing(8)
        self._calendar = QComboBox()
        self._calendar.setMinimumWidth(300)
        cal_row.addWidget(self._calendar, 1)
        self._test_btn = _btn("Test & Load", "outline", height=34)
        self._test_btn.clicked.connect(self._test)
        cal_row.addWidget(self._test_btn)
        self._create_btn = _btn("Create", "outline", height=34)
        self._create_btn.setToolTip(
            f"Create a new calendar named {DEFAULT_CALENDAR_NAME}")
        self._create_btn.clicked.connect(self._create)
        cal_row.addWidget(self._create_btn)
        form.addLayout(cal_row)

        form.addSpacing(4)
        self._hide_details = QCheckBox("Hide client name and case details")
        self._hide_details.setToolTip(
            "Off by default: events show the client, court, case type and AY. "
            "Turn on if you share this calendar with other people.")
        form.addWidget(self._hide_details)
        self._include_pan = QCheckBox("Include PAN in the event description")
        form.addWidget(self._include_pan)
        self._auto_sync = QCheckBox("Sync automatically after a refresh")
        form.addWidget(self._auto_sync)

        outer.addLayout(form)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setMinimumHeight(38)
        self._status.setStyleSheet(
            f"background:{t.bg_panel};border:1px solid {t.border};"
            f"border-radius:6px;padding:8px 10px;font-size:11px;"
            f"color:{t.text_muted};")
        outer.addWidget(self._status)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._disconnect_btn = _btn("Disconnect", "outline", height=34)
        self._disconnect_btn.clicked.connect(self._disconnect)
        footer.addWidget(self._disconnect_btn)
        footer.addStretch(1)
        self._save_btn = _btn("Save", "secondary", height=34)
        self._save_btn.clicked.connect(lambda: self._save(notify=True))
        footer.addWidget(self._save_btn)
        self._sync_btn = _btn("Sync Now", "primary", height=34)
        self._sync_btn.clicked.connect(self._sync)
        footer.addWidget(self._sync_btn)
        self._close_btn = _btn("Close", "outline", height=34)
        self._close_btn.clicked.connect(self.reject)
        footer.addWidget(self._close_btn)
        outer.addLayout(footer)

    # -- load / collect -------------------------------------------------

    def _load(self):
        cfg = self._vault.get_calendar_settings()
        self._cfg = cfg
        key = (cfg.get("calendar_provider") or "custom").lower()
        idx = self._provider.findData(key)
        self._provider.setCurrentIndex(idx if idx >= 0 else self._provider.count() - 1)
        self._on_provider()
        self._server.setText(cfg.get("calendar_server_url") or "")
        self._last_preset_server = self._server.text()
        self._username.setText(cfg.get("calendar_username") or "")
        self._password.setText(cfg.get("calendar_password") or "")
        self._hide_details.setChecked(bool(cfg.get("calendar_hide_details")))
        self._include_pan.setChecked(bool(cfg.get("calendar_include_pan")))
        self._auto_sync.setChecked(bool(cfg.get("calendar_auto_sync")))
        if cfg.get("calendar_url"):
            self._calendar.addItem(
                cfg.get("calendar_name") or "Saved calendar",
                cfg["calendar_url"])
        self._status.setText(status_text(cfg))

    def _collect(self, require_calendar: bool = True) -> dict:
        calendar_url = self._calendar.currentData() or ""
        if require_calendar and not calendar_url:
            raise CalDAVError("Choose or create a calendar first.")
        return {
            "calendar_sync_enabled": bool(calendar_url),
            "calendar_provider": self._provider.currentData() or "custom",
            "calendar_server_url": self._server.text().strip(),
            "calendar_username": self._username.text().strip(),
            "calendar_password": self._password.text(),
            "calendar_url": calendar_url,
            "calendar_name": (self._calendar.currentText()
                              if calendar_url else ""),
            "calendar_hide_details": self._hide_details.isChecked(),
            "calendar_include_pan": self._include_pan.isChecked(),
            "calendar_auto_sync": self._auto_sync.isChecked(),
        }

    def _save(self, notify: bool = False) -> dict | None:
        try:
            cfg = self._collect(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return None
        old = self._vault.get_calendar_settings()
        cfg["calendar_event_map"] = old.get("calendar_event_map") or {}
        cfg["calendar_last_sync"] = old.get("calendar_last_sync") or ""
        cfg["calendar_last_status"] = old.get("calendar_last_status") or ""
        # A different target calendar must never inherit the old ownership map.
        if old.get("calendar_url") and old.get("calendar_url") != cfg["calendar_url"]:
            cfg["calendar_event_map"] = {}
            cfg["calendar_last_sync"] = ""
            cfg["calendar_last_status"] = ""
        self._vault.save_calendar_settings(cfg)
        self._cfg = self._vault.get_calendar_settings()
        if notify:
            self._status.setText("Saved. " + status_text(self._cfg))
        return cfg

    # -- provider -------------------------------------------------------

    def _on_provider(self):
        preset = _PRESETS[self._provider.currentIndex()]
        server = preset.get("server", "")
        current = self._server.text().strip()
        if not current or current == self._last_preset_server:
            self._server.setText(server)
            self._last_preset_server = server
        self._server.setPlaceholderText(preset.get("placeholder", server))
        self._help = preset.get("help", "")
        self._help_lbl.setText(self._help)
        self._help_lbl.setVisible(bool(self._help))

    # -- worker ---------------------------------------------------------

    def _run(self, fn, on_done):
        if self._busy:
            return
        self._busy = True
        self._set_busy(True, "Working…")
        bridge = _Bridge(self)
        self._bridge = bridge

        def work():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 — surfaced to the dialog
                try:
                    bridge.failed.emit(str(exc))
                except RuntimeError:
                    pass
                return
            try:
                bridge.done.emit(result)
            except RuntimeError:
                pass

        bridge.done.connect(lambda result: self._finish(on_done, result))
        bridge.failed.connect(self._on_failed)
        threading.Thread(target=work, daemon=True).start()

    def _finish(self, on_done, result):
        self._busy = False
        self._bridge = None
        self._set_busy(False)
        on_done(result)

    def _on_failed(self, message: str):
        self._busy = False
        self._bridge = None
        self._set_busy(False)
        self._status.setText(f"Could not connect: {message}")

    def _set_busy(self, busy: bool, message: str = ""):
        for button in (self._test_btn, self._create_btn, self._save_btn,
                       self._sync_btn, self._disconnect_btn, self._close_btn):
            button.setEnabled(not busy)
        if busy and message:
            self._status.setText(message)

    # -- actions --------------------------------------------------------

    def _test(self):
        try:
            cfg = self._collect(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return
        self._run(lambda: test_connection(cfg), self._on_calendars)

    def _on_calendars(self, calendars):
        saved = self._calendar.currentData()
        self._calendar.clear()
        for calendar in calendars:
            self._calendar.addItem(calendar["name"], calendar["url"])
        if saved:
            idx = self._calendar.findData(saved)
            if idx >= 0:
                self._calendar.setCurrentIndex(idx)
        if self._calendar.findData(saved) < 0:
            idx = self._calendar.findText(DEFAULT_CALENDAR_NAME)
            if idx >= 0:
                self._calendar.setCurrentIndex(idx)
        self._status.setText(
            f"Connected. {len(calendars)} calendar(s) found. "
            "Choose one, then Save or Sync Now.")

    def _create(self):
        try:
            cfg = self._collect(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return
        self._run(lambda: create_app_calendar(cfg), self._on_created)

    def _on_created(self, calendar):
        idx = self._calendar.findData(calendar["url"])
        if idx < 0:
            self._calendar.addItem(calendar["name"], calendar["url"])
            idx = self._calendar.count() - 1
        self._calendar.setCurrentIndex(idx)
        self._status.setText(
            f"Calendar '{calendar['name']}' is ready. Click Save, then Sync Now.")

    def _sync(self):
        cfg = self._save(notify=False)
        if not cfg:
            return
        if not cfg.get("calendar_url"):
            self._status.setText("Choose or create a calendar first.")
            return
        try:
            data = self._data_provider() or ([], [], {})
            cases, events, matters = data
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"Could not read litigation data: {exc}")
            return
        self._run(lambda: sync_calendar(cfg, cases, events, matters),
                  self._on_synced)

    def _on_synced(self, result):
        cfg = self._vault.get_calendar_settings()
        cfg["calendar_event_map"] = result["map"]
        cfg["calendar_last_sync"] = result["timestamp"]
        cfg["calendar_last_status"] = result["status"]
        self._vault.save_calendar_settings(cfg)
        self._status.setText(f"{result['status']} ({result['timestamp']}).")
        if result["errors"]:
            first = result["errors"][:2]
            self._status.setToolTip("\n".join(result["errors"]))
            self._status.setText(
                self._status.text() + " First problem: " + first[0])
        self.synced.emit()

    def _disconnect(self):
        cfg = self._vault.get_calendar_settings()
        cfg.update({
            "calendar_sync_enabled": False,
            "calendar_url": "",
            "calendar_name": "",
            "calendar_event_map": {},
            "calendar_last_sync": "",
            "calendar_last_status": "",
        })
        self._vault.save_calendar_settings(cfg)
        self._calendar.clear()
        self._status.setText("Disconnected. Existing external events were left untouched.")
        self.synced.emit()

    # -- close ----------------------------------------------------------

    def closeEvent(self, event):
        if self._busy:
            self._status.setText("Please wait for the current calendar request to finish.")
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        if self._busy:
            self._status.setText("Please wait for the current calendar request to finish.")
            return
        super().reject()
